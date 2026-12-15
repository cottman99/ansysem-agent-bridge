"""Regression tests for Codex joint adversarial review findings & Linux $HOME PyAEDT hang."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import types
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest
from eda_bridge_runtime.context_store import validate_context_ref

from ansysem_agent_bridge import (
    aedt_context_tool,
    cli,
    config,
    context_addin,
    context_menu,
    profiles,
)
from ansysem_agent_bridge.aedt_addin_assets.native_selection import capture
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


def _make_design(name: str, *, design_type: str = "HFSS", editor=None, children=None):
    node = _TreeNode(children or {})
    node.GetName = lambda: f"0;{name}"
    node.GetDesignType = lambda: design_type
    node.GetActiveEditor = lambda: editor
    return node


def _make_project(name: str, *, path: str = "/lab/projects", designs=None, active_design=None):
    all_designs = list(designs or [])
    active = (
        active_design if active_design is not None else (all_designs[0] if all_designs else None)
    )
    return SimpleNamespace(
        GetName=lambda: name,
        GetPath=lambda: path,
        GetDesigns=lambda: list(all_designs),
        GetActiveDesign=lambda: active,
    )


def _install_fake_pyaedt(tmp_path: Path, monkeypatch, *, core_source: str, sessions_source: str):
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
        core_source, encoding="utf-8"
    )
    (pkg_dir / "general_methods.py").write_text(sessions_source, encoding="utf-8")
    prev_pp = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", str(fake_site) + (os.pathsep + prev_pp if prev_pp else ""))
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026.1", root=str(tmp_path)),
    )


# --- 1. Linux IronPython .NET Process path, UTF-8, Kill on timeout, snapshot cleanup ---


def test_fix1_ironpython_uses_dotnet_utf8_on_posix_and_cleans_up_on_timeout(
    tmp_path: Path, monkeypatch
) -> None:
    src = context_addin._fast_copy_launcher_source(bridge_python=sys.executable)
    assert "subprocessdotnet" not in src
    assert "if sys.platform == 'cli':" in src
    assert "proc.Kill()" in src
    assert "proc.kill()" in src
    assert "proc.wait()" not in src

    # Install fake System.Diagnostics and System.Text to exercise the IronPython .NET path
    events: dict[str, object] = {}

    class _FakeEnvDict(dict):
        def ContainsKey(self, key: str) -> bool:
            return key in self

        def Remove(self, key: str) -> None:
            self.pop(key, None)

    class _FakePSI:
        def __init__(self, filename: str, arguments: str):
            self.FileName = filename
            self.Arguments = arguments
            self.UseShellExecute = True
            self.CreateNoWindow = False
            self.RedirectStandardOutput = False
            self.RedirectStandardError = False
            self.StandardOutputEncoding = None
            self.StandardErrorEncoding = None
            self.WorkingDirectory = ""
            self.EnvironmentVariables = _FakeEnvDict(
                {
                    "LD_LIBRARY_PATH": "/opt/aedt/lib",
                    "TCL_LIBRARY": "/opt/aedt/tcl",
                    "TK_LIBRARY": "/opt/aedt/tk",
                    "TKPATH": "/opt/aedt/tk",
                    "DISPLAY": ":10",
                }
            )

    class _EventHook:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, fn):
            self.handlers.append(fn)
            return self

    class _FakeProcess:
        mode = "unicode_ok"

        def __init__(self):
            self.StartInfo = None
            self.OutputDataReceived = _EventHook()
            self.ErrorDataReceived = _EventHook()
            self.ExitCode = 0
            self.killed = False
            self.disposed = False
            events["proc"] = self

        def Start(self):
            events["psi"] = self.StartInfo
            if self.mode == "crash":
                raise RuntimeError("spawn exploded")

        def BeginOutputReadLine(self):
            if self.mode == "unicode_ok":
                for fn in self.OutputDataReceived.handlers:
                    fn(self, SimpleNamespace(Data="[HFSS · 微带线_001](eda://c/abc123)"))
                    fn(self, SimpleNamespace(Data=None))

        def BeginErrorReadLine(self):
            pass

        def WaitForExit(self, timeout_ms=None):
            return not (self.mode == "timeout" and timeout_ms == 5000)

        def Kill(self):
            self.killed = True

        def Dispose(self):
            self.disposed = True

    fake_system = types.ModuleType("System")
    fake_diag = types.ModuleType("System.Diagnostics")
    fake_diag.Process = _FakeProcess  # type: ignore[attr-defined]
    fake_diag.ProcessStartInfo = _FakePSI  # type: ignore[attr-defined]
    fake_text = types.ModuleType("System.Text")
    fake_text.Encoding = SimpleNamespace(UTF8="UTF8-SENTINEL")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "System", fake_system)
    monkeypatch.setitem(sys.modules, "System.Diagnostics", fake_diag)
    monkeypatch.setitem(sys.modules, "System.Text", fake_text)

    # Set up a PersonalLib with native_selection.py so the launcher creates its own snapshot
    plib = tmp_path / "PersonalLib"
    lib_dir = plib / "Toolkits" / "Project" / "CopyAgentContext" / "Lib"
    lib_dir.mkdir(parents=True)
    (lib_dir / "native_selection.py").write_text(
        "def capture(odesktop, scope):\n"
        "    return {'project': '', 'project_name': '测试工程', 'design': 'D1', "
        "'scope': 'design', 'session': {'pid': 1, 'port': 50051}}\n",
        encoding="utf-8",
    )

    created_snaps: list[str] = []
    real_mkstemp = tempfile.mkstemp

    def _track_mkstemp(*args, **kwargs):
        fd, path = real_mkstemp(*args, dir=str(tmp_path), **kwargs)
        created_snaps.append(path)
        return fd, path

    def _run_launcher_as_posix_cli(mode: str) -> list[tuple[int, str]]:
        _FakeProcess.mode = mode
        messages: list[tuple[int, str]] = []
        fake_desktop = SimpleNamespace(
            GetPersonalLibDirectory=lambda: str(plib),
            AddMessage=lambda _p, _d, sev, msg: messages.append((sev, msg)),
        )
        fake_os = SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})
        fake_os.name = "posix"
        fake_sys = SimpleNamespace(platform="cli")
        fake_tempfile = SimpleNamespace(
            mkstemp=_track_mkstemp,
            gettempdir=lambda: str(tmp_path),
        )
        # Exec the launcher in an isolated namespace with POSIX IronPython shims
        patched_src = (
            src.replace("import os\n", "")
            .replace("import sys\n", "")
            .replace("import tempfile\n", "")
        )
        ns = {
            "oDesktop": fake_desktop,
            "os": fake_os,
            "sys": fake_sys,
            "tempfile": fake_tempfile,
        }
        exec(compile(patched_src, "<fast-launcher>", "exec"), ns)
        return messages

    # 1a. POSIX IronPython Unicode output succeeds via .NET Process with UTF-8 + sanitized env
    msgs_ok = _run_launcher_as_posix_cli("unicode_ok")
    psi = events["psi"]
    assert psi.UseShellExecute is False
    assert psi.CreateNoWindow is True
    assert psi.StandardOutputEncoding == "UTF8-SENTINEL"
    assert psi.StandardErrorEncoding == "UTF8-SENTINEL"
    assert psi.EnvironmentVariables["ANSYSEM_CONTEXT_BOOTSTRAPPED"] == "1"
    for stripped in ("LD_LIBRARY_PATH", "TCL_LIBRARY", "TK_LIBRARY", "TKPATH"):
        assert stripped not in psi.EnvironmentVariables
    assert events["proc"].disposed is True
    # MainWin may abort on Unicode status messages even with UTF-8 stdout.
    assert any("Copied to clipboard." in m and m.isascii() for sev, m in msgs_ok if sev == 0)
    assert all(not Path(p).exists() for p in created_snaps)

    # 1b. POSIX IronPython timeout kills child, disposes handle, and cleans up snapshot file
    created_snaps.clear()
    msgs_to = _run_launcher_as_posix_cli("timeout")
    assert events["proc"].killed is True
    assert events["proc"].disposed is True
    assert any("timed out" in m for sev, m in msgs_to if sev == 2)
    assert created_snaps and all(not Path(p).exists() for p in created_snaps)

    # 1c. Child start crash still cleans up snapshot file
    created_snaps.clear()
    msgs_err = _run_launcher_as_posix_cli("crash")
    assert any("spawn exploded" in m for sev, m in msgs_err if sev == 2)
    assert created_snaps and all(not Path(p).exists() for p in created_snaps)

    # 1d. CPython fallback _run_child_subprocess kills timed-out child and leaves zero temp files
    sub_dir = tmp_path / "sub_temp"
    sub_dir.mkdir()
    ns_sub: dict = {}
    helper_only = src.split("def _run_copy_for_ai():", 1)[0]
    exec(compile(helper_only, "<fast-launcher-helpers>", "exec"), ns_sub)
    ns_sub["_WAIT_TIMEOUT_SEC"] = 0.15
    ns_sub["tempfile"] = SimpleNamespace(
        mkstemp=lambda **kw: real_mkstemp(dir=str(sub_dir), **kw),
        gettempdir=lambda: str(sub_dir),
    )
    rc, out_t, err_t = ns_sub["_run_child_subprocess"](
        [sys.executable, "-c", "import time; time.sleep(30)"]
    )
    assert rc is None and out_t == "" and err_t == ""
    assert list(sub_dir.iterdir()) == []

    # 1e. Pure-Python _quote_dotnet_args quotes spaces & embedded quotes cleanly
    quoted = ns_sub["_quote_dotnet_args"](["--snapshot-file", '/tmp/my dir/a "b".json'])
    assert quoted == '--snapshot-file "/tmp/my dir/a \\"b\\".json"'


# --- 2. Snapshot CLI re-exec preserves --snapshot-file and --delete-snapshot ---


def test_fix2_reexec_preserves_snapshot_file_and_delete_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    snap = tmp_path / "capture.json"
    snap.write_text(
        json.dumps(
            {
                "project": str(tmp_path / "Demo.aedt"),
                "project_name": "Demo",
                "design": "D1",
                "design_type": "HFSS",
                "version": "2026.1",
                "scope": "design",
                "session": {"pid": 111, "port": 50051},
            }
        ),
        encoding="utf-8",
    )

    # 2a. With registered profile: forwarded args preserve --snapshot-file & --delete-snapshot
    monkeypatch.delenv("ANSYSEM_CONTEXT_BOOTSTRAPPED", raising=False)
    monkeypatch.setenv("PYAEDT_PERSONAL_LIB", str(tmp_path))
    monkeypatch.setattr(
        aedt_context_tool,
        "load_config",
        lambda: {
            "default_profile": "lab",
            "context_addins": [{"personal_lib": str(tmp_path), "profile": "lab"}],
        },
    )
    forwarded_calls: list[tuple] = []

    def _fake_ensure(profile_id, argv, *, module):
        forwarded_calls.append((profile_id, list(argv), module))
        raise SystemExit(0)

    monkeypatch.setattr(profiles, "ensure_profile_process", _fake_ensure)
    with pytest.raises(SystemExit) as exc_info:
        aedt_context_tool.main("copy", snapshot_file=snap, delete_snapshot=True)
    assert exc_info.value.code == 0
    assert forwarded_calls == [
        (
            "lab",
            ["copy", "--snapshot-file", str(snap.resolve()), "--delete-snapshot"],
            "ansysem_agent_bridge.aedt_context_tool",
        )
    ]
    # Parent must NOT delete snapshot before re-exec'd child reads it
    assert snap.is_file()

    # 2b. Without profile: fallback re-exec forwards both flags and child consumes & deletes snap
    monkeypatch.delenv("ANSYSEM_CONTEXT_BOOTSTRAPPED", raising=False)
    if "LD_LIBRARY_PATH" in os.environ:
        monkeypatch.setenv("LD_LIBRARY_PATH", os.environ["LD_LIBRARY_PATH"])
    else:
        monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    monkeypatch.setattr(
        aedt_context_tool,
        "load_config",
        lambda: {"default_profile": None, "context_addins": []},
    )
    copied: list[str] = []
    monkeypatch.setattr(aedt_context_tool, "_copy_text", copied.append)
    reexec_argv: list[list[str]] = []

    def _simulate_child(cmd, *args, **kwargs):
        del args, kwargs
        reexec_argv.append(list(cmd))
        # Simulate the re-exec'd child running with ANSYSEM_CONTEXT_BOOTSTRAPPED=1
        child_args = cmd[cmd.index("ansysem_agent_bridge.aedt_context_tool") + 1 :]
        aedt_context_tool._cli_main(child_args)
        return 0

    def _fake_execve(_exe, args, _env):
        _simulate_child(args)
        raise SystemExit(0)

    if os.name == "nt":
        monkeypatch.setattr(aedt_context_tool.subprocess, "call", _simulate_child)
    else:
        monkeypatch.setattr(aedt_context_tool.os, "execve", _fake_execve)
    with pytest.raises(SystemExit) as exc_info2:
        aedt_context_tool._cli_main(["copy", "--snapshot-file", str(snap), "--delete-snapshot"])
    assert exc_info2.value.code == 0
    assert "--snapshot-file" in reexec_argv[0]
    assert "--delete-snapshot" in reexec_argv[0]
    assert not snap.exists()
    assert len(copied) == 1


# --- 3. Unsaved project reference resolves exact project and refuses missing ---


def test_fix3_unsaved_project_ref_preserves_project_name_and_never_picks_wrong_project(
    tmp_path: Path, monkeypatch
) -> None:
    snap_b = {
        "project": "",
        "project_name": "UnsavedProjectB",
        "design": "HFSSDesign1",
        "design_type": "HFSS",
        "version": "2026.1",
        "hostname": "lab-host",
        "scope": "design",
        "editor": "3D Modeler",
        "session": {"pid": 5555, "port": 50055, "transport": "grpc", "display": None},
    }
    saved = aedt_context_tool.store_context(snap_b, host_tag="")
    assert saved["workspace_or_project"] == ""
    assert saved["session"]["project_name"] == "UnsavedProjectB"
    jsonschema.validate(saved, _schema())
    validated = validate_context_ref(saved)
    assert validated["session"]["project_name"] == "UnsavedProjectB"

    _install_fake_pyaedt(
        tmp_path,
        monkeypatch,
        core_source=(
            "import os\n"
            "class _OD:\n"
            "    def GetProcessID(self): return 5555\n"
            "class Desktop:\n"
            "    def __init__(self, **kw): self.odesktop = _OD()\n"
            "    def project_list(self):\n"
            "        if os.environ.get('FAKE_DROP_B') == '1':\n"
            "            return ['ProjectA']\n"
            "        return ['ProjectA', 'UnsavedProjectB']\n"
            "    def design_list(self, p): return ['HFSSDesign1']\n"
            "    def release_desktop(self, close_projects=True, close_on_exit=True): return True\n"
            "def get_pyaedt_app(p, d):\n"
            "    return type('App', (), {'project_name': p, 'design_name': d})()\n"
        ),
        sessions_source="def active_sessions(version=None): return {5555: 50055}\n",
    )
    adapter = AnsysBridgeAdapter()

    # 3a. With ProjectA at index 0 and UnsavedProjectB at index 1, inspect MUST attach to B
    monkeypatch.delenv("FAKE_DROP_B", raising=False)
    res = adapter.op_eda_inspect(
        RequestV2(
            operation="eda.inspect",
            target={"context_id": saved["id"]},
            payload={"code": "result = {'proj': api.project_name, 'design': api.design_name}"},
        )
    )
    assert res["result"] == {"proj": "UnsavedProjectB", "design": "HFSSDesign1"}

    # 3b. When UnsavedProjectB is closed, refuse instead of falling back to open_projs[0]
    monkeypatch.setenv("FAKE_DROP_B", "1")
    with pytest.raises(RuntimeError, match="UnsavedProjectB.*is not open"):
        adapter.op_eda_inspect(
            RequestV2(
                operation="eda.inspect",
                target={"context_id": saved["id"]},
                payload={"code": "result = {'proj': api.project_name}"},
            )
        )


# --- 4. Two-pass tree label matching prefers exact match over decorated prefix ---


def test_fix4_two_pass_tree_matching_prefers_exact_project_design_and_branch_item() -> None:
    d_demo = _make_design("D1")
    p_demo = _make_project("Demo", designs=[d_demo])

    d1 = _make_design(
        "D1",
        children={"Excitations": _TreeNode({"Port1": _TreeNode(), "Port1 (2)": _TreeNode()})},
    )
    d1_copy = _make_design(
        "D1 (2)",
        children={"Excitations": _TreeNode({"Port1": _TreeNode(), "Port1 (2)": _TreeNode()})},
    )
    p_demo2 = _make_project("Demo (2)", designs=[d1, d1_copy], active_design=d1)

    desk = SimpleNamespace(
        GetActiveProject=lambda: p_demo,
        GetProjects=lambda: [p_demo, p_demo2],
        GetVersion=lambda: "2026.1.0",
        GetProcessID=lambda: 9001,
        GetGrpcServerPort=lambda: 50051,
    )

    uia_exact = {
        "focused_name": "Port1 (2)",
        "focused_type": "ControlType.TreeItem",
        "tree_chain": ["Demo (2)*", "D1 (2)", "Excitations", "Port1 (2)"],
        "ancestors": [],
    }
    snap = capture(desk, "tree:Excitations/Item", _uia_probe=lambda _pid: uia_exact)
    assert snap["project_name"] == "Demo (2)"
    assert snap["design"] == "D1 (2)"
    assert snap["resolved_item"] == "Port1 (2)"

    # Decorated label on "Demo (2)" / "D1 (2)" also picks the longest decorated candidate
    uia_decorated = {
        "focused_name": "Excitations",
        "focused_type": "ControlType.TreeItem",
        "tree_chain": ["Demo (2) [ReadOnly]*", "D1 (2) (DrivenModal)", "Excitations"],
        "ancestors": [],
    }
    snap_dec = capture(desk, "tree:Excitations", _uia_probe=lambda _pid: uia_decorated)
    assert snap_dec["project_name"] == "Demo (2)"
    assert snap_dec["design"] == "D1 (2)"


# --- 5. Automation "auto" honors explicitly focused inactive tree project/design ---


def test_fix5_automation_auto_resolves_focused_inactive_tree_project_and_design() -> None:
    stale_3d = SimpleNamespace(
        GetEditorName=lambda: "3D Modeler",
        GetSelections=lambda: ["StaleBox"],
        GetSelectionsInHierarchy=lambda: ["StaleBox"],
    )
    design_a = _make_design("DesignA", editor=stale_3d)
    design_b = _make_design("DesignB", editor=None)
    proj_a = _make_project("ProjA", designs=[design_a, design_b], active_design=design_a)

    design_b2 = _make_design("DesignB2", editor=None)
    proj_b = _make_project("ProjB", designs=[design_b2], active_design=design_b2)

    desk = SimpleNamespace(
        GetActiveProject=lambda: proj_a,
        GetProjects=lambda: [proj_a, proj_b],
        GetVersion=lambda: "2026.1.0",
        GetProcessID=lambda: 9002,
        GetGrpcServerPort=lambda: 50051,
    )

    # 5a. Inactive design B focused in Project Manager tree -> auto resolves DesignB
    uia_inactive_design = {
        "focused_name": "Excitations",
        "focused_type": "ControlType.TreeItem",
        "tree_chain": ["ProjA*", "DesignB (DrivenModal)", "Excitations"],
        "ancestors": [],
    }
    snap_b = capture(desk, "auto", _uia_probe=lambda _pid: uia_inactive_design)
    assert snap_b["project_name"] == "ProjA"
    assert snap_b["design"] == "DesignB"
    assert snap_b["scope"] == "design"
    assert snap_b["focus_source"] == "project-tree"

    # 5b. Inactive project B + its design focused -> auto resolves ProjB/DesignB2
    uia_inactive_proj = {
        "focused_name": "DesignB2 (DrivenModal)",
        "focused_type": "ControlType.TreeItem",
        "tree_chain": ["ProjB", "DesignB2 (DrivenModal)"],
        "ancestors": [],
    }
    snap_pb = capture(desk, "auto", _uia_probe=lambda _pid: uia_inactive_proj)
    assert snap_pb["project_name"] == "ProjB"
    assert snap_pb["design"] == "DesignB2"
    assert snap_pb["scope"] == "design"
    assert snap_pb["focus_source"] == "project-tree"

    # 5c. Non-project History Tree item does not crash and keeps active design
    uia_history_tree = {
        "focused_name": "Box1",
        "focused_type": "ControlType.TreeItem",
        "tree_chain": ["Model", "Solids", "Copper", "Box1"],
        "ancestors": [],
    }
    snap_hist = capture(desk, "auto", _uia_probe=lambda _pid: uia_history_tree)
    assert snap_hist["project_name"] == "ProjA"
    assert snap_hist["design"] == "DesignA"


# --- 6. Project-level Definitions/* branch refs expose oproj without hijacking designs[0] ---


def test_fix6_project_level_definitions_branch_exposes_oproj_without_hijacking_designs(
    tmp_path: Path, monkeypatch
) -> None:
    _install_fake_pyaedt(
        tmp_path,
        monkeypatch,
        core_source=(
            "class _Proj:\n"
            "    def __init__(self, name): self._name = name\n"
            "    def GetName(self): return self._name\n"
            "    def GetMaterials(self): return ['copper', 'FR4']\n"
            "class _OD:\n"
            "    def GetProcessID(self): return 6666\n"
            "    def GetProjects(self): return [_Proj('EmptyProj'), _Proj('MultiProj')]\n"
            "class Desktop:\n"
            "    def __init__(self, **kw): self.odesktop = _OD()\n"
            "    def project_list(self): return ['EmptyProj', 'MultiProj']\n"
            "    def design_list(self, p):\n"
            "        return [] if p == 'EmptyProj' else ['Design1', 'Design2']\n"
            "    def release_desktop(self, close_projects=True, close_on_exit=True): return True\n"
            "def get_pyaedt_app(p, d):\n"
            "    raise AssertionError(f'Project-level ref must never attach design ({p}:{d})')\n"
        ),
        sessions_source="def active_sessions(version=None): return {6666: 50066}\n",
    )
    adapter = AnsysBridgeAdapter()

    for proj_name, scope_val in (
        ("EmptyProj", "branch"),
        ("MultiProj", "branch"),
        ("EmptyProj", "project"),
    ):
        res = adapter.op_eda_inspect(
            RequestV2(
                operation="eda.inspect",
                target={
                    "workspace_or_project": str(tmp_path / f"{proj_name}.aedt"),
                    "design_or_cellview": "",
                    "scope": scope_val,
                    "branch_items": ["copper", "FR4"],
                    "session": {"pid": 6666, "port": 50066},
                },
                payload={
                    "code": (
                        "result = {"
                        "'app_is_none': api.app is None, "
                        "'oproj_name': api.oproj.GetName(), "
                        "'mats': api.oproj.GetMaterials(), "
                        "'ctx_design': ctx['design_or_cellview']"
                        "}"
                    )
                },
            )
        )
        assert res["result"] == {
            "app_is_none": True,
            "oproj_name": proj_name,
            "mats": ["copper", "FR4"],
            "ctx_design": "",
        }


# --- 7. Top-level window title containing "report" never suppresses 3D canvas selection ---


def test_fix7_project_named_report_or_reportlab_preserves_3d_canvas_selection() -> None:
    canvas_ed = SimpleNamespace(
        GetEditorName=lambda: "3D Modeler",
        GetSelections=lambda: ["Patch1"],
        GetSelectionsInHierarchy=lambda: ["Patch1"],
    )
    for proj_title in ("ReportLab", "Report"):
        design = _make_design(
            "HFSSDesign1",
            editor=canvas_ed,
            children={"Results": _TreeNode({"S Parameter Plot 1": _TreeNode()})},
        )
        proj = _make_project(proj_title, designs=[design])
        desk = SimpleNamespace(
            GetActiveProject=lambda p=proj: p,
            GetProjects=lambda p=proj: [p],
            GetVersion=lambda: "2026.1.0",
            GetProcessID=lambda: 9003,
            GetGrpcServerPort=lambda: 50051,
        )

        # Top-level window title + MDI child title include project name "ReportLab" / "Report"
        uia_canvas = {
            "focused_name": "3D Modeler",
            "focused_type": "ControlType.Pane",
            "tree_chain": [],
            "ancestors": [
                {
                    "name": f"{proj_title} - HFSSDesign1 - Ansys Electronics Desktop",
                    "type": "ControlType.Window",
                },
                {"name": "Workspace", "type": "ControlType.Pane"},
                {
                    "name": f"{proj_title} - HFSSDesign1 - Modeler",
                    "type": "ControlType.Document",
                },
                {"name": "3D Modeler", "type": "ControlType.Pane"},
            ],
        }
        snap = capture(desk, "auto", _uia_probe=lambda _pid, info=uia_canvas: info)
        assert snap["scope"] == "selection"
        assert snap["selection"]["objects"] == ["Patch1"]

        # Actual report MDI document under the same project still suppresses stale 3D selection
        uia_real_report = {
            "focused_name": "ChartArea",
            "focused_type": "ControlType.Pane",
            "tree_chain": [],
            "ancestors": [
                {
                    "name": f"{proj_title} - Ansys Electronics Desktop",
                    "type": "ControlType.Window",
                },
                {
                    "name": f"{proj_title} - HFSSDesign1 - XY Plot 1",
                    "type": "ControlType.Document",
                },
                {"name": "ChartArea", "type": "ControlType.Pane"},
            ],
        }
        snap_rep = capture(desk, "auto", _uia_probe=lambda _pid, info=uia_real_report: info)
        assert snap_rep["scope"] == "design"
        assert snap_rep["focus_source"] == "report"
        assert snap_rep["editor"] == "XY Plot 1"


# --- 8. Menu installer: explicit aedt_root, upgrade PermissionError rollback, empty uninstall ---


def test_fix8_menu_installer_aedt_root_precedence_upgrade_rollback_and_clean_uninstall(
    tmp_path: Path, monkeypatch
) -> None:
    plib = tmp_path / "PersonalLib"
    root_252 = tmp_path / "aedt252"
    root_261 = tmp_path / "aedt261"
    (root_252 / "config" / "UI" / "ElectronicsDesktop").mkdir(parents=True)
    (root_261 / "config" / "UI" / "ElectronicsDesktop").mkdir(parents=True)

    # 8a. Explicit aedt_root takes precedence over saved registration["directory"]
    first = context_menu.install(plib, aedt_root=root_252, backup=tmp_path / "b1")
    assert first["status"] == "ready"
    assert (
        Path(first["directory"]).parent
        == (root_252 / "config" / "UI" / "ElectronicsDesktop").resolve()
    )

    second = context_menu.install(
        plib, registration=first, aedt_root=root_261, backup=tmp_path / "b2"
    )
    assert second["status"] == "ready"
    assert (
        Path(second["directory"]).parent
        == (root_261 / "config" / "UI" / "ElectronicsDesktop").resolve()
    )

    # 8b. PermissionError during upgrade after XML write restores prior XML & preserves metadata
    menu_dir = Path(second["directory"])
    xml_path = menu_dir / "RightClickMenu.xml"
    orig_xml = xml_path.read_bytes()
    real_write = context_menu._write_atomic_bytes
    calls: list[str] = []

    def _fail_on_marker(path: Path, data: bytes) -> None:
        calls.append(path.name)
        if path.name == context_menu.MARKER:
            raise PermissionError("Read-only marker")
        # Write altered bytes on the first XML write to verify rollback restores orig_xml
        real_write(path, data + b"<!-- modified -->" if len(calls) == 1 else data)

    monkeypatch.setattr(context_menu, "_write_atomic_bytes", _fail_on_marker)
    denied = context_menu.install(
        plib, registration=second, aedt_root=root_261, backup=tmp_path / "b3"
    )
    assert denied["status"] == "permission_denied"
    assert denied["existing_installation_preserved"] is True
    assert denied["entries"] == second["entries"]
    assert xml_path.read_bytes() == orig_xml

    # 8c. Uninstall using denied registration cleans up and removes 0-<Context> XML & empty dir
    monkeypatch.setattr(context_menu, "_write_atomic_bytes", real_write)
    context_menu.uninstall(denied, backup=tmp_path / "b4")
    assert not xml_path.exists()
    assert not menu_dir.exists()

    # 8d. Uninstall with sibling MainMenu.xml removes empty RightClickMenu.xml but preserves sibling
    third = context_menu.install(plib, aedt_root=root_261, backup=tmp_path / "b5")
    third_dir = Path(third["directory"])
    sibling = third_dir / "MainMenu.xml"
    sibling.write_text("<MainMenu />", encoding="utf-8")
    context_menu.uninstall(third, backup=tmp_path / "b6")
    assert not (third_dir / "RightClickMenu.xml").exists()
    assert sibling.is_file()
    assert (third_dir / context_menu.MARKER).is_file()


# --- 9. Linux $HOME PyAEDT pkgutil.iter_modules hang guard ---


def test_ssh_login_cwd_with_isolated_home(tmp_path, monkeypatch):
    from ansysem_agent_bridge import config

    login, private = tmp_path / "login", tmp_path / "private"
    login.mkdir()
    private.mkdir()
    monkeypatch.setattr(config, "_is_windows", lambda: False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: private))
    monkeypatch.setattr(os, "getuid", lambda: 123, raising=False)
    record = types.SimpleNamespace(pw_dir=str(login))
    monkeypatch.setitem(sys.modules, "pwd", types.SimpleNamespace(getpwuid=lambda _: record))
    monkeypatch.chdir(login)
    monkeypatch.setattr(sys, "path", [str(login), str(private), str(tmp_path)])
    assert config.avoid_home_cwd_for_pyaedt()
    assert Path.cwd().resolve() == Path(tempfile.gettempdir()).resolve()
    assert sys.path == [str(tmp_path)]


def test_fix9_avoid_home_cwd_for_pyaedt_protects_context_addin_and_cli(
    tmp_path: Path, monkeypatch
) -> None:
    fake_home = (tmp_path / "fake_home").resolve()
    fake_home.mkdir()
    rel_plib = fake_home / "PersonalLib"
    rel_plib.mkdir()

    # 9a. Direct helper on POSIX moves off $HOME and prunes literal $HOME from sys.path
    monkeypatch.setattr(config, "_is_windows", lambda: False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.chdir(fake_home)
    monkeypatch.setattr(sys, "path", [str(fake_home), *sys.path])

    assert config.avoid_home_cwd_for_pyaedt() is True
    assert Path.cwd().resolve() == Path(tempfile.gettempdir()).resolve()
    assert str(fake_home) not in sys.path

    # 9b. On Windows, helper is a no-op
    monkeypatch.setattr(config, "_is_windows", lambda: True)
    monkeypatch.chdir(fake_home)
    assert config.avoid_home_cwd_for_pyaedt() is False
    assert Path.cwd().resolve() == fake_home

    # 9c. context_addin.install resolves relative PersonalLib BEFORE moving off $HOME for PyAEDT
    monkeypatch.setattr(config, "_is_windows", lambda: False)
    monkeypatch.chdir(fake_home)
    observed_cwd: list[Path] = []

    def _fake_add_script(name: str, **kwargs) -> bool:
        observed_cwd.append(Path.cwd().resolve())
        proj = Path(kwargs["personal_lib"]) / "Toolkits" / "Project"
        folder = proj / name
        (folder / "Lib").mkdir(parents=True, exist_ok=True)
        (folder / "Lib" / Path(kwargs["script_file"]).name).write_text("# ok", encoding="utf-8")
        (folder / "run_pyaedt_toolkit_script.py").write_text("# ok", encoding="utf-8")
        tab = proj / "TabConfig.xml"
        root = ET.Element("TabConfig")
        ET.SubElement(root, "button", label=name, script=f"{name}/run_pyaedt_toolkit_script")
        ET.ElementTree(root).write(tab)
        return True

    monkeypatch.setitem(
        sys.modules,
        "ansys.aedt.core.extensions.customize_automation_tab",
        SimpleNamespace(add_script_to_menu=_fake_add_script),
    )
    icon = tmp_path / "pyansys.png"
    icon.write_bytes(b"png")
    monkeypatch.setattr(context_addin, "_pyaedt_icon", lambda: icon)

    res = context_addin.install(Path("PersonalLib"))
    assert Path(res["personal_lib"]).resolve() == rel_plib
    assert observed_cwd == [Path(tempfile.gettempdir()).resolve()]

    # 9d. CLI runtime serve moves off $HOME before serving
    monkeypatch.chdir(fake_home)
    serve_cwds: list[Path] = []

    def _fake_serve(jobs, ledger, stdin, stdout, *, profile_id=None):
        del jobs, ledger, stdin, stdout, profile_id
        serve_cwds.append(Path.cwd().resolve())

    with monkeypatch.context() as mp:
        mp.setattr("ansysem_agent_bridge.runtime_adapter.serve", _fake_serve)
        parser = cli.build_parser()
        args = parser.parse_args(
            ["runtime", "serve", "--jobs", "jobs.sqlite3", "--ledger", "ledger.sqlite3"]
        )
        out = cli.dispatch(args)
    assert out["status"] == "ready"
    assert serve_cwds == [Path(tempfile.gettempdir()).resolve()]

    # 9e. CLI context-addin status resolves relative PersonalLib and moves off $HOME
    monkeypatch.chdir(fake_home)
    ca_args = parser.parse_args(["context-addin", "status", "--personal-lib", "PersonalLib"])
    ca_out = cli.dispatch(ca_args)
    assert Path(ca_out["personal_lib"]).resolve() == rel_plib
    assert Path.cwd().resolve() == Path(tempfile.gettempdir()).resolve()

    # 9f. runtime_adapter.serve itself also moves off $HOME when invoked directly
    monkeypatch.chdir(fake_home)
    from ansysem_agent_bridge import runtime_adapter

    monkeypatch.setattr(context_addin, "reconcile_configured", lambda _p=None: {"status": "ready"})
    runtime_adapter.serve(
        tmp_path / "j.sqlite3",
        tmp_path / "l.sqlite3",
        io.StringIO(""),
        io.StringIO(),
    )
    assert Path.cwd().resolve() == Path(tempfile.gettempdir()).resolve()
