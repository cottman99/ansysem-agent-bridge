"""Anti-regression tests for add-in upgrade pruning and 100-menu limit guard."""

from __future__ import annotations

import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

from ansysem_agent_bridge import context_addin, context_menu


def _fake_add_script(name: str, **kwargs) -> bool:
    project = Path(kwargs["personal_lib"]) / "Toolkits" / "Project"
    folder = project / name
    (folder / "Lib").mkdir(parents=True, exist_ok=True)
    source = Path(kwargs["script_file"])
    shutil.copy2(source, folder / "Lib" / source.name)
    (folder / "run_pyaedt_toolkit_script.py").write_text("pyaedt default", encoding="utf-8")
    tab = project / "TabConfig.xml"
    root = ET.parse(tab).getroot() if tab.exists() else ET.Element("TabConfig")
    ET.SubElement(root, "button", label=name, script=f"{name}/run_pyaedt_toolkit_script")
    ET.ElementTree(root).write(tab)
    return True


def test_upgrade_prunes_legacy_buttons_dirs_and_removed_helpers(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "Toolkits" / "Project"
    project.mkdir(parents=True)

    # Simulate pre-v0.5 installation with all 4 old buttons + removed helper files
    stale_dirs = [
        "StageSelectionforAgent",
        "StageAgentSelection",
        "UseCurrentDesignwithAgent",
        "UseCurrentDesign",
        "AgentConnectionStatus",
        "EDA Agent Menus",
    ]
    for dirname in stale_dirs:
        lib = project / dirname / "Lib"
        lib.mkdir(parents=True)
        (lib / "old.py").write_text("# legacy\n", encoding="utf-8")
    (project / "StageSelectionforAgent" / "Lib" / "popover_daemon.py").write_text(
        "# legacy daemon\n", encoding="utf-8"
    )
    copy_lib = project / "CopyAgentContext" / "Lib"
    copy_lib.mkdir(parents=True)
    (copy_lib / "popover_daemon.py").write_text("# stray daemon\n", encoding="utf-8")
    (copy_lib / "grpc_selection_helper.py").write_text("# stray grpc helper\n", encoding="utf-8")

    tab = project / "TabConfig.xml"
    root = ET.Element("TabConfig")
    for label, script in (
        ("Stage Selection for Agent", "StageSelectionforAgent/run_pyaedt_toolkit_script"),
        ("Use Current Design with Agent", "UseCurrentDesignwithAgent/run_pyaedt_toolkit_script"),
        ("Agent Connection Status", "AgentConnectionStatus/run_pyaedt_toolkit_script"),
        ("Copy Agent Context", "CopyAgentContext/run_pyaedt_toolkit_script"),
        ("User Custom Script", "UserTool/run_pyaedt_toolkit_script"),
    ):
        ET.SubElement(root, "button", label=label, script=script)
    ET.ElementTree(root).write(tab, encoding="utf-8", xml_declaration=True)

    monkeypatch.setitem(
        sys.modules,
        "ansys.aedt.core.extensions.customize_automation_tab",
        SimpleNamespace(add_script_to_menu=_fake_add_script),
    )
    icon = tmp_path / "pyansys.png"
    icon.write_bytes(b"png")
    monkeypatch.setattr(context_addin, "_pyaedt_icon", lambda: icon)

    res = context_addin.install(tmp_path)
    assert res["verification"]["automation_status"] == "ready"
    for dirname in stale_dirs:
        assert not (project / dirname).exists()
    assert not (copy_lib / "popover_daemon.py").exists()
    assert not (copy_lib / "grpc_selection_helper.py").exists()
    assert (copy_lib / "copy_agent_context.py").is_file()
    assert (copy_lib / "native_selection.py").is_file()

    buttons = list(ET.parse(tab).iter("button"))
    labels = [b.get("label") for b in buttons]
    assert labels == ["User Custom Script", "Copy for AI"]


def test_right_click_menu_100_entry_limit_guard_enforced(tmp_path: Path) -> None:
    current = ["HugeMenu"]
    api = SimpleNamespace(
        GetExeDir=lambda: str(tmp_path / "vendor"),
        GetCustomMenuSet=lambda: current[0],
        SetCustomMenuSet=lambda name: current.__setitem__(0, name),
        GetMessages=lambda *args: [],
    )
    base = tmp_path / "vendor/config/UI/ElectronicsDesktop/HugeMenu"
    base.mkdir(parents=True)
    # Pre-populate 45 existing custom menus; adding our ~61 entries exceeds AEDT's 100-entry limit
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
