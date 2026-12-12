import json
from types import SimpleNamespace

import pytest

from ansysem_agent_bridge import aedt_context_tool, context_menu, runtime_adapter
from ansysem_agent_bridge.aedt_addin_assets.native_selection import capture


class Node:
    def __init__(self, children=None):
        self.children = children or {}

    def GetChildNames(self):
        return list(self.children)

    def GetChildObject(self, name):
        return self.children[name]


@pytest.fixture
def desktop():
    editor = SimpleNamespace(
        GetSelections=lambda: ["Patch_A", "Face3"],
        GetSelectionsInHierarchy=lambda: ["sub/Patch_A", "Face3"],
        GetEditorName=lambda: "Layout",
    )
    design = Node({"Analysis": Node({"Setup_A": Node(), "Setup_B": Node()})})
    design.GetName = lambda: "0;设计"
    design.GetDesignType = lambda: "HFSS 3D Layout Design"
    design.GetActiveEditor = lambda: editor
    project = SimpleNamespace(
        GetName=lambda: "工程",
        GetPath=lambda: "/private/task",
        GetActiveDesign=lambda: design,
        GetDesigns=lambda: [design],
    )
    return SimpleNamespace(
        GetActiveProject=lambda: project,
        GetVersion=lambda: "2026.1.0",
        GetProcessID=lambda: 99,
        GetGrpcServerPort=lambda: 50051,
    )


def test_native_capture_distinguishes_canvas_project_and_branch_scopes(desktop):
    selection = capture(desktop, "canvas")
    assert selection["scope"] == "selection"
    assert selection["hostname"]
    assert selection["session"]["pid"] == 99
    assert selection["session"]["port"] == 50051
    assert selection["selection"]["objects"] == ["Patch_A", "Face3"]
    assert selection["selection"]["hierarchy"] == ["sub/Patch_A", "Face3"]

    project = capture(desktop, "project")
    assert project["scope"] == "project"
    assert project["design"] is None
    assert project["designs"] == ["设计"]
    assert project["selection"] == {"source": "project-tree", "path": ["工程"]}

    folder = capture(desktop, "tree:Analysis")
    assert folder["scope"] == "branch"
    assert folder["branch"] == "Analysis"
    assert folder["branch_items"] == ["Setup_A", "Setup_B"]
    assert folder["selection"]["path"] == ["工程", "设计", "Analysis"]


def test_tree_item_returns_branch_scope_directly_without_modal_picker(desktop):
    item = capture(desktop, "tree:Analysis/Item")
    assert item["scope"] == "branch"
    assert item["branch_items"] == ["Setup_A", "Setup_B"]
    assert "pending_tree_choices" not in item


def test_empty_canvas_selection_never_falls_back_to_whole_design(desktop):
    editor = desktop.GetActiveProject().GetActiveDesign().GetActiveEditor()
    editor.GetSelections = lambda: []
    editor.GetSelectionsInHierarchy = lambda: []
    with pytest.raises(RuntimeError, match="Select objects"):
        capture(desktop, "canvas")
    assert capture(desktop)["scope"] == "design"


def test_authorize_captured_session_uses_context_ref_v1(desktop, monkeypatch):
    saved = aedt_context_tool.store_context(capture(desktop, "canvas"))
    monkeypatch.setattr(runtime_adapter, "_pid_is_alive", lambda pid: pid == 99)
    auth = runtime_adapter.authorize_captured_aedt_session(
        saved["id"],
        project=saved["workspace_or_project"],
        version="2026.1",
        design="设计",
    )
    assert auth["pid"] == 99
    assert auth["port"] == 50051
    with pytest.raises(PermissionError, match="design identity"):
        runtime_adapter.authorize_captured_aedt_session(
            saved["id"],
            project=saved["workspace_or_project"],
            version="2026.1",
            design="not-captured",
        )


def test_additive_menus_preserve_customization_and_use_copy_for_ai_label(tmp_path):
    current = ["UserMenu"]
    api = SimpleNamespace(
        GetExeDir=lambda: str(tmp_path / "vendor"),
        GetCustomMenuSet=lambda: current[0],
        SetCustomMenuSet=lambda name: current.__setitem__(0, name),
        GetMessages=lambda *args: [],
    )
    base = tmp_path / "vendor/config/UI/ElectronicsDesktop/UserMenu"
    base.mkdir(parents=True)
    custom = (
        '<DesignerMenu xmlns="http://www.ansys.com/uiConfigMenu" action="useDefault">'
        '<Context name="Project"><CustomMenu action="add"><MenuName>My Tool</MenuName>'
        "<ScriptPath>$PERSONALLIB/my.py</ScriptPath></CustomMenu></Context></DesignerMenu>"
    )
    (base / "RightClickMenu.xml").write_text(custom, encoding="utf-8")
    root = tmp_path / "PersonalLib"
    backup = tmp_path / "backup"
    first = context_menu.install(root, desktop=SimpleNamespace(odesktop=api), backup=backup)
    assert context_menu.status(first)["status"] == "ready"
    second = context_menu.install(root, registration=first, backup=backup)
    assert context_menu.status(second)["status"] == "ready"
    assert len(second["entries"]) < 100
    assert all(entry["label"] == "Copy for AI" for entry in second["entries"])
    assert (base / "RightClickMenu.xml").read_text(encoding="utf-8") == custom
    menu_xml = base.parent / first["name"] / "RightClickMenu.xml"
    assert "My Tool" in menu_xml.read_text(encoding="utf-8")
    menu_xml.write_text(
        menu_xml.read_text(encoding="utf-8").replace("Copy for AI", "Wrong action"),
        encoding="utf-8",
    )
    assert context_menu.status(second)["status"] == "repair_required"
    repaired = context_menu.install(root, registration=second, backup=backup)
    context_menu.uninstall(repaired, backup=backup)
    assert "My Tool" in menu_xml.read_text(encoding="utf-8")
    assert "Copy for AI" not in menu_xml.read_text(encoding="utf-8")
    reinstalled = context_menu.install(root, registration=repaired, backup=backup)
    assert context_menu.status(reinstalled)["status"] == "ready"
    marker = json.loads((menu_xml.parent / context_menu.MARKER).read_text(encoding="utf-8"))
    assert marker["previous"] == "UserMenu"


@pytest.mark.parametrize("parent", ["Report_B", "Deleted"])
def test_report_leaf_does_not_override_conflicting_parent(desktop, parent):
    design = desktop.GetActiveProject().GetActiveDesign()
    design.children["Results"] = Node(
        {"Report_A": Node({"S11": Node()}), "Report_B": Node({"S21": Node()})}
    )

    def choose(*tail):
        return capture(
            desktop,
            "tree:Results/Item/Item",
            _uia_probe=lambda pid: {
                "focused_type": "ControlType.TreeItem",
                "tree_chain": ["工程", "设计", "Results", *tail],
            },
        )

    assert choose(parent, "S11")["branch_item_unresolved"]
    assert choose("Report_A", "S11")["selection"]["path"][-2:] == ["Report_A", "S11"]
    assert choose("S11")["selection"]["path"][-2:] == ["Report_A", "S11"]
