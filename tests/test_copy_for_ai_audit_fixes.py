"""Regression tests covering all 10 verified Copy-for-AI audit findings (P0-1 .. P1-10)."""

from __future__ import annotations

import builtins
import json
import os
import subprocess
import sys
import types
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest
from eda_bridge_runtime.context_store import validate_context_ref
from eda_bridge_runtime.errors import ExecutionError

from ansysem_agent_bridge import (
    aedt_context_tool,
    context_addin,
    context_menu,
    runtime_adapter,
)
from ansysem_agent_bridge.aedt_addin_assets.native_selection import capture
from ansysem_agent_bridge.native_backends import backend_for
from ansysem_agent_bridge.runtime_adapter import AnsysBridgeAdapter, RequestV2

SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "docs" / "schemas" / "eda-context-ref-v1.schema.json"
)


def _schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


class _TreeNode:
    def __init__(self, children=None):
        self.children = children or {}

    def GetChildNames(self):
        return list(self.children)

    def GetChildObject(self, name):
        return self.children.get(name)


def _make_fake_desktop(
    *,
    project_name="PatchAnt",
    project_path="/lab/projects",
    design_name="HFSSDesign1",
    design_type="HFSS",
    editor=None,
    children=None,
    port=50051,
    has_grpc_port=True,
    extra_projects=None,
    extra_designs=None,
):
    design = _TreeNode(
        children or {"Excitations": _TreeNode({"Port1": _TreeNode(), "Port2": _TreeNode()})}
    )
    design.GetName = lambda: f"0;{design_name}"
    design.GetDesignType = lambda: design_type
    design.GetActiveEditor = lambda: editor

    def _forbid_set_active_editor(name):
        raise AssertionError(f"SetActiveEditor({name!r}) must never be called during Copy for AI")

    design.SetActiveEditor = _forbid_set_active_editor

    all_designs = [design, *(extra_designs or [])]
    project = SimpleNamespace(
        GetName=lambda: project_name,
        GetPath=lambda: project_path,
        GetActiveDesign=lambda: design,
        GetDesigns=lambda: list(all_designs),
    )
    all_projects = [project, *(extra_projects or [])]
    desk_kwargs = {
        "GetActiveProject": lambda: project,
        "GetProjects": lambda: list(all_projects),
        "GetVersion": lambda: "2026.1.0",
        "GetProcessID": lambda: 4242,
    }
    if has_grpc_port:
        desk_kwargs["GetGrpcServerPort"] = lambda: port
    return SimpleNamespace(**desk_kwargs), project, design


# --- P0-1: Project Manager tree /Item clicked-item resolution & honest unresolved metadata ---


def test_p0_1_tree_item_resolves_clicked_item_via_uia_and_marks_unresolved_when_unavailable() -> (
    None
):
    desk, _, _ = _make_fake_desktop()

    uia_resolved = {
        "focused_name": "Port2 (WavePort)",
        "focused_type": "ControlType.TreeItem",
        "tree_chain": ["PatchAnt*", "HFSSDesign1 (DrivenModal)", "Excitations", "Port2 (WavePort)"],
        "ancestors": [],
    }
    snap_ok = capture(desk, "tree:Excitations/Item", _uia_probe=lambda _pid: uia_resolved)
    assert snap_ok["scope"] == "branch"
    assert snap_ok["branch_item_unresolved"] is False
    assert snap_ok["resolved_item"] == "Port2"
    assert snap_ok["selection"]["path"] == ["PatchAnt", "HFSSDesign1", "Excitations", "Port2"]
    assert snap_ok["selection"]["items"] == [
        {
            "name": "Port2",
            "kind": "tree-item",
            "hierarchy": "PatchAnt/HFSSDesign1/Excitations/Port2",
        }
    ]
    ref_ok = aedt_context_tool.build_context_ref(snap_ok, ref_id="1a2b3c", host_tag="")
    jsonschema.validate(ref_ok, _schema())
    validate_context_ref(ref_ok)
    assert ref_ok["branch_item_unresolved"] is False
    assert ref_ok["label"] == "HFSS · HFSSDesign1 · Excitations/Port2"
    assert ref_ok["selection"][0]["name"] == "Port2"
    assert ref_ok["selection"][0]["kind"] == "tree-item"

    snap_unres = capture(desk, "tree:Excitations/Item", _uia_probe=lambda _pid: None)
    assert snap_unres["scope"] == "branch"
    assert snap_unres["branch_item_unresolved"] is True
    assert snap_unres["branch_items"] == ["Port1", "Port2"]
    ref_unres = aedt_context_tool.build_context_ref(snap_unres, ref_id="4d5e6f", host_tag="")
    jsonschema.validate(ref_unres, _schema())
    validate_context_ref(ref_unres)
    assert ref_unres["branch_item_unresolved"] is True
    assert ref_unres["selection"] == []


# --- P0-2: Never call SetActiveEditor; detect Report/Tree focus and Circuit SchematicEditor ---


def test_x11_modeler_checks_active_window_class_and_pid(monkeypatch):
    from ansysem_agent_bridge.aedt_addin_assets import native_selection as ns

    title = "Ansys Electronics Desktop 2026 R1 - P - D - 3D Modeler"
    root = "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x80004f, 0x0"
    props = (
        f'WM_CLASS(STRING) = "ansysedt", "Electronics Desktop"\nWM_NAME(COMPOUND_TEXT) = "{title}"'
    )
    monkeypatch.setattr(ns, "_xprop", lambda args: root if args.startswith("-root") else props)
    assert ns._x11_aedt_title(4242) == title
    props += "\n_NET_WM_PID(CARDINAL) = 4243"
    assert not ns._x11_aedt_title(4242)
    props = props.replace("ansysedt", "other")
    assert not ns._x11_aedt_title(4243)
    root = "_NET_ACTIVE_WINDOW: not found"
    assert not ns._x11_aedt_title(4243)


def test_clipboard_owner_gets_bundled_tcl_without_changing_parent(monkeypatch):
    import io
    import select

    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/extra")
    monkeypatch.setattr(aedt_context_tool.shutil, "which", lambda name: None)
    proc = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO("ready\n"))
    kwargs = {}

    def start(cmd, **options):
        kwargs.update(options)
        return proc

    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(select, "select", lambda *args: ([proc.stdout], [], []))
    aedt_context_tool._copy_posix_clipboard("HFSS · 微带线")
    library = str(Path(sys.base_prefix) / "lib")
    assert kwargs["env"]["LD_LIBRARY_PATH"] == library + os.pathsep + "/extra"
    assert os.environ["LD_LIBRARY_PATH"] == "/extra"


def test_hfss_without_get_active_editor_only_reuses_verified_modeler(monkeypatch):
    desk, _, design = _make_fake_desktop()
    del design.GetActiveEditor
    calls = []

    def child(name):
        calls.append(name)
        return SimpleNamespace(GetSelections=lambda: ["L3"])

    design.GetChildObject = child
    process = SimpleNamespace(MainWindowTitle="")
    diagnostics = types.ModuleType("System.Diagnostics")
    diagnostics.Process = SimpleNamespace(
        GetProcessById=lambda pid: process if pid == 4242 else None
    )
    monkeypatch.setitem(sys.modules, "System.Diagnostics", diagnostics)
    prefix = "Ansys Electronics Desktop 2026 R1 - PatchAnt - HFSSDesign1 - "
    assert capture(desk, "auto", _uia_probe=lambda pid: None)["scope"] == "design"
    process.MainWindowTitle = prefix + "XY Plot 1"
    assert capture(desk, "auto", _uia_probe=lambda pid: None)["scope"] == "design"
    process.MainWindowTitle = prefix + "3D Modeler - [PatchAnt - Other - Modeler]"
    assert capture(desk, "auto", _uia_probe=lambda pid: None)["scope"] == "design"
    process.MainWindowTitle = prefix + "3D Modeler - [PatchAnt - HFSSDesign1 - Modeler]"
    report = {"focused_name": "XY Plot 1", "focused_type": "ControlType.Pane"}
    assert capture(desk, "auto", _uia_probe=lambda pid: report)["scope"] == "design"
    assert "3D Modeler" not in calls
    calls.clear()
    snap = capture(desk, "auto", _uia_probe=lambda pid: None)
    assert calls == ["3D Modeler"]
    assert snap["scope"] == "selection"
    assert snap["selection"]["objects"] == ["L3"]


def test_p0_2_never_mutates_active_editor_and_blocks_stale_3d_selection_on_report_or_tree() -> None:
    # 1. Active editor is a Report without GetSelections -> never calls SetActiveEditor
    report_ed = SimpleNamespace(GetEditorName=lambda: "XY Plot 1")
    desk_rep, _, _ = _make_fake_desktop(editor=report_ed)
    snap_rep = capture(desk_rep, "auto", _uia_probe=lambda _pid: None)
    assert snap_rep["scope"] == "design"
    assert snap_rep["editor"] == "XY Plot 1"

    # 2. Active editor is 3D Modeler with stale selection, but UIA shows Report or Tree focus
    stale_3d = SimpleNamespace(
        GetEditorName=lambda: "3D Modeler",
        GetSelections=lambda: ["StaleBox1"],
        GetSelectionsInHierarchy=lambda: ["StaleBox1"],
    )
    desk_stale, _, _ = _make_fake_desktop(
        editor=stale_3d,
        children={"Results": _TreeNode({"S Parameter Plot 1": _TreeNode()})},
    )
    uia_report = {
        "focused_name": "S Parameter Plot 1",
        "focused_type": "ControlType.Pane",
        "tree_chain": [],
        "ancestors": [{"name": "S Parameter Plot 1", "type": "ControlType.Document"}],
    }
    snap_plot = capture(desk_stale, "auto", _uia_probe=lambda _pid: uia_report)
    assert snap_plot["scope"] == "design"
    assert snap_plot["focus_source"] == "report"
    assert snap_plot["editor"] == "S Parameter Plot 1"

    uia_tree = {
        "focused_name": "Excitations",
        "focused_type": "ControlType.TreeItem",
        "tree_chain": ["PatchAnt", "HFSSDesign1", "Excitations"],
        "ancestors": [],
    }
    snap_tree = capture(desk_stale, "auto", _uia_probe=lambda _pid: uia_tree)
    assert snap_tree["scope"] == "design"
    assert snap_tree["focus_source"] == "project-tree"

    # 3. Circuit Design with SchematicEditor
    sch_ed = SimpleNamespace(
        GetEditorName=lambda: "SchematicEditor",
        GetSelections=lambda: ["CompInst@R1"],
    )
    desk_cir, _, _ = _make_fake_desktop(
        design_name="Circuit1",
        design_type="Circuit Design",
        editor=sch_ed,
    )
    snap_cir = capture(desk_cir, "auto", _uia_probe=lambda _pid: None)
    assert snap_cir["scope"] == "selection"
    assert snap_cir["editor"] == "SchematicEditor"
    assert snap_cir["selection"]["objects"] == ["CompInst@R1"]


# --- P0-3: UseProjectWindowSelectionContext + inactive Project/Design right-click guard ---


def test_p0_3_right_click_xml_selection_context_and_inactive_tree_mismatch(tmp_path: Path) -> None:
    current = ["Default"]
    api = SimpleNamespace(
        GetExeDir=lambda: str(tmp_path / "vendor"),
        GetCustomMenuSet=lambda: current[0],
        SetCustomMenuSet=lambda name: current.__setitem__(0, name),
        GetMessages=lambda *args: [],
    )
    rec = context_menu.install(
        tmp_path / "PersonalLib",
        desktop=SimpleNamespace(odesktop=api),
        backup=tmp_path / "backup",
    )
    xml_path = Path(rec["directory"]) / "RightClickMenu.xml"
    root = ET.parse(xml_path).getroot()
    children = list(root)
    assert children[0].tag == f"{{{context_menu.NS}}}UseProjectWindowSelectionContext"
    assert children[0].text == "true"
    assert context_menu.status(rec)["status"] == "ready"

    # Removing UseProjectWindowSelectionContext flags repair_required
    root.remove(children[0])
    ET.ElementTree(root).write(xml_path, encoding="utf-8", xml_declaration=True)
    assert context_menu.status(rec)["status"] == "repair_required"

    # Right-clicking inactive design that exists in GetDesigns binds read-only to it
    inactive_design = _TreeNode({"Excitations": _TreeNode({"PortB": _TreeNode()})})
    inactive_design.GetName = lambda: "0;DesignB"
    inactive_design.GetDesignType = lambda: "HFSS"
    inactive_design.GetActiveEditor = lambda: None
    desk, _, _ = _make_fake_desktop(design_name="DesignA", extra_designs=[inactive_design])
    uia_inactive = {
        "focused_name": "PortB",
        "focused_type": "ControlType.TreeItem",
        "tree_chain": ["PatchAnt", "DesignB (DrivenModal)", "Excitations", "PortB"],
        "ancestors": [],
    }
    snap = capture(desk, "tree:Excitations/Item", _uia_probe=lambda _pid: uia_inactive)
    assert snap["design"] == "DesignB"
    assert snap["resolved_item"] == "PortB"

    # Right-clicking an unknown/unmatched inactive project refuses instead of copying wrong project
    uia_wrong_proj = {
        "focused_name": "OtherProject",
        "focused_type": "ControlType.TreeItem",
        "tree_chain": ["OtherProject"],
        "ancestors": [],
    }
    with pytest.raises(RuntimeError, match="does not match active project"):
        capture(desk, "project", _uia_probe=lambda _pid: uia_wrong_proj)


# --- P0-4: Windows COM port=0/AttributeError & ambiguous multi-session refusal ---


def test_p0_4_windows_com_capture_and_ambiguous_multi_session_refusal(
    tmp_path: Path, monkeypatch
) -> None:
    desk_no_attr, _, _ = _make_fake_desktop(has_grpc_port=False)
    snap_no_attr = capture(desk_no_attr, "design", _uia_probe=lambda _pid: None)
    assert snap_no_attr["port"] is None
    assert snap_no_attr["transport"] == "com"
    assert snap_no_attr["session"]["transport"] == "com"
    assert snap_no_attr["session"]["session_id"] == "aedt-4242-com"

    desk_zero, _, _ = _make_fake_desktop(port=0)
    snap_zero = capture(desk_zero, "design", _uia_probe=lambda _pid: None)
    assert snap_zero["session"]["port"] is None
    assert snap_zero["session"]["transport"] == "com"

    saved = aedt_context_tool.store_context(snap_zero)
    jsonschema.validate(saved, _schema())
    validate_context_ref(saved)
    monkeypatch.setattr(runtime_adapter, "_pid_is_alive", lambda pid: pid == 4242)
    with monkeypatch.context() as mp:
        mp.setattr(runtime_adapter, "_is_windows", lambda: True)
        auth = runtime_adapter.authorize_captured_aedt_session(saved["id"])
        assert auth["pid"] == 4242
        assert auth["port"] is None
        assert auth["transport"] == "com"

    with monkeypatch.context() as mp:
        mp.setattr(runtime_adapter, "_is_windows", lambda: False)
        with pytest.raises(RuntimeError, match="-grpcsrv"):
            runtime_adapter.authorize_captured_aedt_session(saved["id"])

    # Build a fake pyaedt site with 2 active sessions and verify ambiguous_session refusal
    fake_site = tmp_path / "fake_site"
    pkg_dir = fake_site / "ansys" / "aedt" / "core" / "generic"
    pkg_dir.mkdir(parents=True)
    for d in (
        fake_site / "ansys",
        fake_site / "ansys" / "aedt",
        fake_site / "ansys" / "aedt" / "core",
        pkg_dir,
    ):
        (d / "__init__.py").write_text("", encoding="utf-8")
    (fake_site / "ansys" / "aedt" / "core" / "__init__.py").write_text(
        "class _OD:\n"
        "    def __init__(self, pid): self._pid = pid\n"
        "    def GetProcessID(self): return self._pid\n"
        "class Desktop:\n"
        "    def __init__(self, **kw):\n"
        "        self.kw = kw\n"
        "        self.odesktop = _OD(kw.get('aedt_process_id') or 2222)\n"
        "    def project_list(self): return ['Demo']\n"
        "    def design_list(self, p): return ['D1']\n"
        "    def release_desktop(self, close_projects=True, close_on_exit=True): return True\n"
        "def get_pyaedt_app(p, d):\n"
        "    return type('App', (), {'project_name': p, 'design_name': d})()\n",
        encoding="utf-8",
    )
    (pkg_dir / "general_methods.py").write_text(
        "import os\n"
        "def active_sessions(version=None):\n"
        "    mode = os.environ.get('FAKE_SESS_MODE', 'multi_grpc')\n"
        "    if mode == 'multi_com': return {1111: -1, 2222: -1}\n"
        "    if mode == 'single_com': return {2222: -1}\n"
        "    return {1111: 50001, 2222: 50002}\n",
        encoding="utf-8",
    )
    prev_pp = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", str(fake_site) + (os.pathsep + prev_pp if prev_pp else ""))
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026.1", root=str(tmp_path)),
    )
    adapter = AnsysBridgeAdapter()

    # Multiple live sessions with no pid/port -> refuses arbitrary next(iter(...))
    monkeypatch.setenv("FAKE_SESS_MODE", "multi_grpc")
    with pytest.raises(ExecutionError) as err_multi:
        adapter.op_eda_inspect(
            RequestV2(
                operation="eda.inspect",
                target={"workspace_or_project": str(tmp_path / "Demo.aedt")},
                payload={"code": "result = {'ok': True}"},
            )
        )
    assert err_multi.value.code == "ambiguous_session"

    # Multiple Windows COM sessions -> refuses with -grpcsrv guidance
    monkeypatch.setenv("FAKE_SESS_MODE", "multi_com")
    with pytest.raises(ExecutionError) as err_com:
        adapter.op_eda_inspect(
            RequestV2(
                operation="eda.inspect",
                target={
                    "workspace_or_project": str(tmp_path / "Demo.aedt"),
                    "session": {"pid": 2222, "port": None, "transport": "com"},
                },
                payload={"code": "result = {'ok': True}"},
            )
        )
    assert err_com.value.code == "ambiguous_session"
    assert "-grpcsrv" in str(err_com.value)

    # Single Windows COM session attaches cleanly
    if os.name == "nt":
        monkeypatch.setenv("FAKE_SESS_MODE", "single_com")
        res_com = adapter.op_eda_inspect(
            RequestV2(
                operation="eda.inspect",
                target={
                    "workspace_or_project": str(tmp_path / "Demo.aedt"),
                    "design_or_cellview": "D1",
                    "session": {"pid": 2222, "port": None, "transport": "com"},
                },
                payload={
                    "code": (
                        "result = {'pid': api.odesktop.GetProcessID(), "
                        "'port': api.desktop.kw['port']}"
                    )
                },
            )
        )
        assert res_com["result"] == {"pid": 2222, "port": 0}


# --- P0-5: Staging safety, offline --aedt-root, permission degrade, rollback, clean uninstall ---


def test_p0_5_menu_installer_staging_offline_permission_rollback_and_clean_uninstall(
    tmp_path: Path, monkeypatch
) -> None:
    # 1. Validation failure (>100 limit) must NOT leave unowned destination dir behind
    current = ["HugeMenu"]
    api = SimpleNamespace(
        GetExeDir=lambda: str(tmp_path / "vendor"),
        GetCustomMenuSet=lambda: current[0],
        SetCustomMenuSet=lambda name: current.__setitem__(0, name),
        GetMessages=lambda *args: [],
    )
    base = tmp_path / "vendor/config/UI/ElectronicsDesktop/HugeMenu"
    base.mkdir(parents=True)
    entries = "".join(
        f'<CustomMenu action="add"><MenuName>Tool {i}</MenuName>'
        f"<ScriptPath>$PERSONALLIB/tool{i}.py</ScriptPath></CustomMenu>"
        for i in range(45)
    )
    (base / "RightClickMenu.xml").write_text(
        f'<DesignerMenu xmlns="{context_menu.NS}" action="useDefault">'
        f'<Context name="Project">{entries}</Context></DesignerMenu>',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="100 custom-menu limit"):
        context_menu.install(
            tmp_path / "PersonalLib",
            desktop=SimpleNamespace(odesktop=api),
            backup=tmp_path / "backup",
        )
    # Subsequent install after fixing HugeMenu must NOT fail with "without an ownership record"
    (base / "RightClickMenu.xml").write_text(
        f'<DesignerMenu xmlns="{context_menu.NS}" action="useDefault">'
        f'<Context name="Project"><CustomMenu action="add"><MenuName>My Tool</MenuName>'
        f"<ScriptPath>$PERSONALLIB/my.py</ScriptPath></CustomMenu></Context></DesignerMenu>",
        encoding="utf-8",
    )
    rec = context_menu.install(
        tmp_path / "PersonalLib",
        desktop=SimpleNamespace(odesktop=api),
        backup=tmp_path / "backup",
    )
    assert rec["status"] == "ready"
    ctx_names = {entry["context"] for entry in rec["entries"]}
    assert "HFSS/Circuit Elements" not in ctx_names
    assert "HFSS/Sources" not in ctx_names
    assert "HFSS/Design Verification" not in ctx_names
    assert {"Circuit Design", "Maxwell 3D", "Maxwell 2D", "Q3D Extractor", "Icepak"} <= ctx_names
    assert len(rec["entries"]) < 100

    # 2. Live activation failure restores previous menu set instead of stranding user on Default
    history: list[str] = []

    def flaky_set_menu(name: str) -> None:
        history.append(name)
        if name.startswith("EDA Agent-"):
            return  # simulate AEDT refusing to switch
        current[0] = name

    current[0] = "HugeMenu"
    api_fail = SimpleNamespace(
        GetExeDir=lambda: str(tmp_path / "vendor"),
        GetCustomMenuSet=lambda: current[0],
        SetCustomMenuSet=flaky_set_menu,
        GetMessages=lambda *args: [],
    )
    with pytest.raises(RuntimeError, match="did not activate"):
        context_menu.install(
            tmp_path / "PersonalLib",
            desktop=SimpleNamespace(odesktop=api_fail),
            backup=tmp_path / "backup",
        )
    assert current[0] == "HugeMenu"
    assert history[-1] == "HugeMenu"

    # 3. Uninstall restores previous menu set AND prunes empty <Context> shells
    current[0] = rec["name"]
    context_menu.uninstall(rec, backup=tmp_path / "backup", desktop=SimpleNamespace(odesktop=api))
    assert current[0] == "HugeMenu"
    xml_after = ET.parse(Path(rec["directory"]) / "RightClickMenu.xml").getroot()
    remaining_ctxs = [c.get("name") for c in xml_after if c.tag == f"{{{context_menu.NS}}}Context"]
    assert remaining_ctxs == ["Project"]

    # 4. Offline install with --aedt-root works with zero live session
    offline_root = tmp_path / "offline_aedt"
    (offline_root / "config" / "UI" / "ElectronicsDesktop").mkdir(parents=True)
    off = context_menu.install(
        tmp_path / "PersonalLibOff",
        aedt_root=offline_root,
        backup=tmp_path / "backup_off",
    )
    assert off["status"] == "ready"
    assert off["activation_required"] is True
    assert context_menu.status(off)["status"] == "ready"

    # 5. Read-only vendor directory degrades gracefully to permission_denied
    ro_root = tmp_path / "readonly_aedt"
    (ro_root / "config" / "UI" / "ElectronicsDesktop").mkdir(parents=True)

    def _deny_write(path: Path, data: bytes) -> None:
        del path, data
        raise PermissionError("Access is denied")

    monkeypatch.setattr(context_menu, "_write_atomic_bytes", _deny_write)
    denied = context_menu.install(
        tmp_path / "PersonalLibRO",
        aedt_root=ro_root,
        backup=tmp_path / "backup_ro",
    )
    assert denied["status"] == "permission_denied"
    assert "not writable" in denied["remediation"]
    assert context_menu.status(denied)["status"] == "permission_denied"
    assert not Path(denied["directory"]).exists()


# --- P0-6: Temp-file snapshot handoff (>60KB & non-ASCII, zero 24KB env limit, try/except) ---


def test_p0_6_snapshot_file_handles_large_non_ascii_payload_without_env_var(
    tmp_path: Path, monkeypatch
) -> None:
    menu_src = context_menu._launcher("tree:Excitations/Item")
    launcher_src = context_addin._fast_copy_launcher_source(bridge_python=sys.executable)
    assert "ANSYSEM_CONTEXT_CAPTURE" not in menu_src
    assert "24000" not in menu_src
    assert "try:" in menu_src and "AddMessage" in menu_src
    assert "ANSYSEM_CONTEXT_CAPTURE" not in launcher_src
    assert "--snapshot-file" in launcher_src
    assert "_run_child_dotnet" in launcher_src
    assert "sys.platform != 'cli'" in launcher_src

    big_objects = [f"微带线_{i:04d}" for i in range(2500)]
    snap = {
        "project": str(tmp_path / "天线工程.aedt"),
        "project_name": "天线工程",
        "design": "高频设计1",
        "design_type": "HFSS",
        "version": "2026.1",
        "hostname": "lab-host",
        "scope": "selection",
        "editor": "3D Modeler",
        "session": {"pid": 3003, "port": 50055, "transport": "grpc", "display": None},
        "selection": {"source": "canvas", "objects": big_objects},
        "branch_items": [],
    }
    snap_bytes = json.dumps(snap, ensure_ascii=False).encode("utf-8")
    assert len(snap_bytes) > 40000
    snap_file = tmp_path / "large_snapshot.json"
    snap_file.write_bytes(snap_bytes)

    copied: list[str] = []
    monkeypatch.setattr(aedt_context_tool, "_copy_text", copied.append)
    rec = aedt_context_tool.main(
        "copy", snapshot_file=snap_file, bootstrapped=True, delete_snapshot=True
    )
    assert not snap_file.exists()
    assert len(rec["selection"]) == 2500
    assert rec["selection"][0]["name"] == "微带线_0000"
    assert len(copied) == 1


# --- P1-7: Project / Definitions right-click never corrupts design_or_cellview ---


def test_p1_7_project_and_definitions_never_corrupt_design_or_cellview(
    tmp_path: Path, monkeypatch
) -> None:
    desk, _, _ = _make_fake_desktop(project_name="DemoProj", project_path=str(tmp_path))
    proj_snap = capture(desk, "project", _uia_probe=lambda _pid: None)
    proj_ref = aedt_context_tool.build_context_ref(proj_snap, ref_id="aa11bb", host_tag="")
    jsonschema.validate(proj_ref, _schema())
    validate_context_ref(proj_ref)
    assert proj_ref["scope"] == "project"
    assert proj_ref["design_or_cellview"] == ""
    assert proj_ref["label"] == "AEDT · DemoProj"

    defs_snap = capture(desk, "definitions:Materials", _uia_probe=lambda _pid: None)
    defs_ref = aedt_context_tool.build_context_ref(defs_snap, ref_id="cc22dd", host_tag="")
    jsonschema.validate(defs_ref, _schema())
    validate_context_ref(defs_ref)
    assert defs_ref["design_or_cellview"] == ""

    # Live inspect on project-scoped ref must NEVER call get_pyaedt_app("DemoProj", "DemoProj")
    fake_site = tmp_path / "fake_site_p17"
    pkg_dir = fake_site / "ansys" / "aedt" / "core" / "generic"
    pkg_dir.mkdir(parents=True)
    for d in (
        fake_site / "ansys",
        fake_site / "ansys" / "aedt",
        fake_site / "ansys" / "aedt" / "core",
        pkg_dir,
    ):
        (d / "__init__.py").write_text("", encoding="utf-8")
    (fake_site / "ansys" / "aedt" / "core" / "__init__.py").write_text(
        "class _OD:\n"
        "    def GetProcessID(self): return 7777\n"
        "class Desktop:\n"
        "    def __init__(self, **kw): self.odesktop = _OD()\n"
        "    def project_list(self): return ['DemoProj']\n"
        "    def design_list(self, p): return ['HFSSDesign1']\n"
        "    def release_desktop(self, close_projects=True, close_on_exit=True): return True\n"
        "def get_pyaedt_app(p, d):\n"
        "    if d == p: raise AssertionError('Never call get_pyaedt_app(proj, proj)!')\n"
        "    return type('App', (), {'project_name': p, 'design_name': d})()\n",
        encoding="utf-8",
    )
    (pkg_dir / "general_methods.py").write_text(
        "def active_sessions(version=None): return {7777: 50077}\n",
        encoding="utf-8",
    )
    prev_pp = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", str(fake_site) + (os.pathsep + prev_pp if prev_pp else ""))
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026.1", root=str(tmp_path)),
    )
    adapter = AnsysBridgeAdapter()
    # Both clean empty design_or_cellview and legacy corrupted design_or_cellview work
    for cv_val in ("", "DemoProj"):
        res = adapter.op_eda_inspect(
            RequestV2(
                operation="eda.inspect",
                target={
                    "workspace_or_project": str(tmp_path / "DemoProj.aedt"),
                    "design_or_cellview": cv_val,
                    "scope": "project",
                    "session": {"pid": 7777, "port": 50077},
                },
                payload={"code": "result = {'projects': api.desktop.project_list()}"},
            )
        )
        assert res["result"] == {"projects": ["DemoProj"]}


# --- P1-8: Clipboard retry, zero Windows tkinter fallback, Linux tools, bounded wait ---


def test_p1_8_clipboard_retries_no_tkinter_fallback_linux_tools_and_bounded_wait(
    tmp_path: Path, monkeypatch
) -> None:
    # 1. Windows OpenClipboard retries transiently locked clipboard up to 8 times
    import ctypes

    open_calls = []
    sleeps = []

    class _FakeUser32:
        def __init__(self):
            def _open(_hwnd):
                open_calls.append(1)
                return 1 if len(open_calls) >= 4 else 0

            self.OpenClipboard = _open
            self.OpenClipboard.argtypes = None
            self.EmptyClipboard = lambda: 1
            self.CloseClipboard = lambda: 1
            self.SetClipboardData = lambda fmt, h: h
            self.SetClipboardData.argtypes = None
            self.SetClipboardData.restype = None
            self.RegisterClipboardFormatW = lambda name: 49161
            self.RegisterClipboardFormatW.argtypes = None
            self.RegisterClipboardFormatW.restype = None

    class _FakeKernel32:
        def __init__(self):
            self._buf = ctypes.create_string_buffer(4096)
            self._next = 1
            self.GlobalAlloc = lambda flags, size: self._alloc()
            self.GlobalAlloc.argtypes = None
            self.GlobalAlloc.restype = None
            self.GlobalLock = lambda h: ctypes.addressof(self._buf)
            self.GlobalLock.argtypes = None
            self.GlobalLock.restype = None
            self.GlobalUnlock = lambda h: 1
            self.GlobalUnlock.argtypes = None
            self.GlobalFree = lambda h: 0
            self.GlobalFree.argtypes = None

        def _alloc(self):
            val = self._next
            self._next += 1
            return val

    fake_u32 = _FakeUser32()
    fake_k32 = _FakeKernel32()
    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda name, use_last_error=False: fake_u32 if name == "user32" else fake_k32,
        raising=False,
    )
    monkeypatch.setattr(aedt_context_tool.time, "sleep", sleeps.append)
    assert aedt_context_tool._copy_windows_clipboard("retry-ok", html="<span>ok</span>") is True
    assert len(open_calls) == 4
    assert sleeps == [0.015, 0.015, 0.015]

    # 1b. Windows failure never imports tkinter and warns clearly about stale clipboard
    real_import = builtins.__import__

    def _forbid_tk(name, *args, **kwargs):
        if name.startswith("tkinter"):
            raise AssertionError("tkinter must never be imported on Windows clipboard failure")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _forbid_tk)
    monkeypatch.setattr(aedt_context_tool, "_is_windows", lambda: True)
    monkeypatch.setattr(aedt_context_tool, "_copy_windows_clipboard", lambda *a, **kw: False)

    snap_file = tmp_path / "snap.json"
    snap_file.write_text(
        json.dumps(
            {
                "project": str(tmp_path / "A.aedt"),
                "project_name": "A",
                "design": "D1",
                "design_type": "HFSS",
                "version": "2026.1",
                "scope": "design",
                "session": {"pid": 101, "port": 50051, "transport": "grpc"},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="previous content"):
        aedt_context_tool.capture_context(copy_to_clipboard=True, snapshot_file=snap_file)
    # Context was still persisted to disk before clipboard failure
    assert len(aedt_context_tool.list_context_refs()) == 1

    # 2. Linux wl-copy, xclip (UTF8_STRING), and xsel routing
    ran_cmds: list[list[str]] = []

    def _fake_run(cmd, **kwargs):
        del kwargs
        ran_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0)

    with monkeypatch.context() as mp:
        mp.setattr(aedt_context_tool, "_is_windows", lambda: False)
        mp.setattr(subprocess, "run", _fake_run)
        mp.setenv("WAYLAND_DISPLAY", "wayland-0")
        mp.delenv("DISPLAY", raising=False)
        mp.setattr(
            aedt_context_tool.shutil,
            "which",
            lambda name: f"/usr/bin/{name}" if name == "wl-copy" else None,
        )
        aedt_context_tool._copy_text("hello-wayland")
        assert ran_cmds[-1] == ["/usr/bin/wl-copy"]

        mp.delenv("WAYLAND_DISPLAY", raising=False)
        mp.setenv("DISPLAY", ":0")
        mp.setattr(
            aedt_context_tool.shutil,
            "which",
            lambda name: f"/usr/bin/{name}" if name == "xclip" else None,
        )
        aedt_context_tool._copy_text("hello-xclip")
        assert ran_cmds[-1] == ["/usr/bin/xclip", "-selection", "clipboard", "-t", "UTF8_STRING"]

        mp.setattr(
            aedt_context_tool.shutil,
            "which",
            lambda name: f"/usr/bin/{name}" if name == "xsel" else None,
        )
        aedt_context_tool._copy_text("hello-xsel")
        assert ran_cmds[-1] == ["/usr/bin/xsel", "--clipboard", "--input"]

    # 3. Fast launcher bounds wait time with proc.poll() and WaitForExit (no unbounded proc.wait())
    launcher_src = context_addin._fast_copy_launcher_source(bridge_python=sys.executable)
    assert "proc.wait()" not in launcher_src
    assert "proc.poll()" in launcher_src
    assert "WaitForExit(" in launcher_src
    assert "_WAIT_TIMEOUT_SEC" in launcher_src


# --- P1-9: Sub-object classification & objects vs hierarchy mismatch ---


def test_p1_9_subobject_classification_and_mismatched_hierarchy() -> None:
    items = aedt_context_tool._normalize_selection(
        {
            "objects": ["Patch_A", "Face3", "Edge12", "Vertex1", "RelativeCS1", "Global"],
            "hierarchy": [
                "Face3",
                "Sub/Patch_A",
                "Edge12",
                "Vertex1",
                "RelativeCS1",
                "Global",
                "Sub2/ExtraVia9",
            ],
        }
    )
    by_name = {item["name"]: item for item in items}
    assert by_name["Patch_A"] == {
        "name": "Patch_A",
        "kind": "object",
        "hierarchy": "Sub/Patch_A",
    }
    assert by_name["Face3"] == {"name": "Face3", "kind": "face"}
    assert by_name["Edge12"] == {"name": "Edge12", "kind": "edge"}
    assert by_name["Vertex1"] == {"name": "Vertex1", "kind": "vertex"}
    assert by_name["RelativeCS1"] == {"name": "RelativeCS1", "kind": "coordinate_system"}
    assert by_name["Global"] == {"name": "Global", "kind": "coordinate_system"}
    # Extra unmatched hierarchy item is preserved rather than truncated
    assert by_name["ExtraVia9"] == {
        "name": "ExtraVia9",
        "kind": "object",
        "hierarchy": "Sub2/ExtraVia9",
    }


# --- P1-10: Desktop.release_desktop kwargs, handle cleanup, _descendants guards, unsaved path ---


def test_p1_10_desktop_release_kwargs_leaks_descendants_and_unsaved_project(
    tmp_path: Path, monkeypatch
) -> None:
    # 1. context_addin.install and refresh always release Desktop with close_on_exit=False
    released: list[tuple[bool, bool]] = []

    class _StrictDesktop:
        def __init__(self, plib: Path):
            self.personallib = str(plib)
            self._menu = "Default"
            self.odesktop = SimpleNamespace(
                RefreshToolkitUI=lambda: None,
                GetExeDir=lambda: str(tmp_path / "vendor"),
                GetCustomMenuSet=lambda: self._menu,
                SetCustomMenuSet=lambda name: setattr(self, "_menu", name),
                GetMessages=lambda *args: [],
            )

        def release_desktop(self, close_projects: bool = True, close_on_exit: bool = True) -> bool:
            released.append((close_projects, close_on_exit))
            return True

    plib = tmp_path / "PersonalLib"
    monkeypatch.setattr(context_addin, "_connect_desktop", lambda **kw: _StrictDesktop(plib))
    icon = tmp_path / "icon.png"
    icon.write_bytes(b"png")
    monkeypatch.setattr(context_addin, "_pyaedt_icon", lambda: icon)

    def _fake_add(name, **kwargs):
        proj = Path(kwargs["personal_lib"]) / "Toolkits" / "Project"
        folder = proj / name
        (folder / "Lib").mkdir(parents=True, exist_ok=True)
        (folder / "Lib" / Path(kwargs["script_file"]).name).write_text("# ok", encoding="utf-8")
        (folder / "run_pyaedt_toolkit_script.py").write_text("# launcher", encoding="utf-8")
        tab = proj / "TabConfig.xml"
        root = ET.Element("TabConfig")
        ET.SubElement(root, "button", label=name, script=f"{name}/run_pyaedt_toolkit_script")
        ET.ElementTree(root).write(tab)
        return True

    monkeypatch.setitem(
        sys.modules,
        "ansys.aedt.core.extensions.customize_automation_tab",
        SimpleNamespace(add_script_to_menu=_fake_add),
    )
    context_addin.install(version="2026.1", port=50051, process_id=123)
    context_addin.refresh(version="2026.1", port=50051, process_id=123)
    assert released == [(False, False), (False, False)]

    # 2. native_backends.Backend.open releases Desktop with close_on_exit on error
    backend_released: list[tuple[bool, bool]] = []

    class _StrictBackendDesktop:
        def __init__(self, **kw):
            del kw
            self.odesktop = SimpleNamespace(GetProcessID=lambda: 555)

        def load_project(self, p):
            raise RuntimeError("boom")

        def release_desktop(self, close_projects: bool = True, close_on_exit: bool = True) -> bool:
            backend_released.append((close_projects, close_on_exit))
            return True

    fake_core = types.ModuleType("ansys.aedt.core")
    fake_core.Desktop = _StrictBackendDesktop  # type: ignore[attr-defined]
    fake_aedt = types.ModuleType("ansys.aedt")
    fake_aedt.core = fake_core  # type: ignore[attr-defined]
    fake_ansys = types.ModuleType("ansys")
    fake_ansys.aedt = fake_aedt  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ansys", fake_ansys)
    monkeypatch.setitem(sys.modules, "ansys.aedt", fake_aedt)
    monkeypatch.setitem(sys.modules, "ansys.aedt.core", fake_core)

    with pytest.raises(RuntimeError, match="boom"):
        backend_for("ansys.pyaedt.desktop", "background").open(
            tmp_path / "Broken.aedt", {"version": "2026.1"}, mode="background"
        )
    assert backend_released == [(True, True)]

    # 3. _descendants tolerates failing/missing GetChildNames & unsaved project path
    class _BrokenChild:
        def GetChildNames(self):
            raise RuntimeError("COM failure")

    analysis_node = _TreeNode(
        {"SetupGood": _TreeNode({"Sweep1": _TreeNode()}), "SetupBad": _BrokenChild()}
    )
    desk_unsaved, _, _ = _make_fake_desktop(
        project_name="UnsavedProj",
        project_path="",
        children={"Analysis": analysis_node},
    )
    snap_unsaved = capture(desk_unsaved, "tree:Analysis/Item/Item", _uia_probe=lambda _pid: None)
    assert snap_unsaved["project"] == ""
    assert snap_unsaved["branch_items"] == ["SetupGood / Sweep1"]
    ref_unsaved = aedt_context_tool.build_context_ref(snap_unsaved, ref_id="123456", host_tag="")
    assert ref_unsaved["workspace_or_project"] == ""
    assert ref_unsaved["revision"]["value"] == "unsaved"

    # 4. native_backends rejects empty unsaved app.project_path in live binding check
    closed_apps = []

    class _UnsavedHfss:
        def __init__(self, **kw):
            del kw
            self.project_path = ""
            self.project_name = "Demo"
            self.design_name = "D1"
            self.odesktop = SimpleNamespace(GetProcessID=lambda: 555)

        def release_desktop(self, **kw):
            closed_apps.append(kw)

    fake_core.Hfss = _UnsavedHfss  # type: ignore[attr-defined]
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ExecutionError) as err_unsaved:
        backend_for("ansys.pyaedt.hfss", "live").open(
            tmp_path / "Demo.aedt",
            {"version": "2026.1", "design": "D1"},
            mode="live",
            binding={"pid": 555, "port": 50051},
        )
    assert err_unsaved.value.code == "target_changed"
    assert closed_apps == [{"close_projects": False, "close_desktop": False}]
