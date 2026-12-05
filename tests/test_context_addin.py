import os
import shutil
import sys
import types
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

from ansysem_agent_bridge import aedt_context_tool, context_addin


def fake_registration(name, **kwargs):
    project = Path(kwargs["personal_lib"]) / "Toolkits" / "Project"
    folder = project / name
    (folder / "Lib").mkdir(parents=True, exist_ok=True)
    source = Path(kwargs["script_file"])
    shutil.copy2(source, folder / "Lib" / source.name)
    (folder / "run_pyaedt_toolkit_script.py").write_text("launcher", encoding="utf-8")
    tab = project / "TabConfig.xml"
    root = ET.parse(tab).getroot() if tab.exists() else ET.Element("TabConfig")
    for item in list(root):
        if item.get("label") == name or item.get("script") == f"{name}/run_pyaedt_toolkit_script":
            root.remove(item)
    ET.SubElement(root, "button", label=name, script=f"{name}/run_pyaedt_toolkit_script")
    ET.ElementTree(root).write(tab)
    return True


def test_context_addin_install_registers_single_copy_for_ai_button(tmp_path, monkeypatch):
    calls = []

    def add_script_to_menu(name, **kwargs):
        calls.append((name, kwargs))
        return fake_registration(name, **kwargs)

    monkeypatch.setitem(
        sys.modules,
        "ansys.aedt.core.extensions.customize_automation_tab",
        SimpleNamespace(add_script_to_menu=add_script_to_menu),
    )
    icon = tmp_path / "pyansys.png"
    icon.write_bytes(b"png")
    monkeypatch.setattr(context_addin, "_pyaedt_icon", lambda: icon)
    result = context_addin.install(tmp_path)
    assert result["status"] == "attention_required"
    assert result["right_click"]["status"] == "requires_live_session"
    assert result["verification"]["automation_status"] == "ready"
    assert context_addin.status(tmp_path)["files_intact"]
    assert [call[0] for call in calls] == ["CopyAgentContext"]
    assert result["installed"] == ["Copy for AI"]
    assert result["verification"]["ui_visibility"] == "not_checked"
    assert all(call[1]["panel"] == context_addin.PANEL for call in calls)
    assert all(call[1]["icon_file"] == str(icon) for call in calls)

    tab = tmp_path / "Toolkits" / "Project" / "TabConfig.xml"
    buttons = list(ET.parse(tab).iter("button"))
    assert len(buttons) == 1
    assert buttons[0].get("label") == "Copy for AI"
    assert buttons[0].get("script") == "CopyAgentContext/run_pyaedt_toolkit_script"
    launcher = (
        tmp_path / "Toolkits" / "Project" / "CopyAgentContext" / "run_pyaedt_toolkit_script.py"
    ).read_text(encoding="utf-8")
    assert "ansysem_agent_bridge.aedt_context_tool" in launcher
    assert "extension_error_handler" not in launcher


def test_context_addin_status_is_bounded_to_owned_actions(tmp_path):
    project = tmp_path / "Toolkits" / "Project"
    project.mkdir(parents=True)
    (project / "CopyAgentContext").mkdir()
    (project / "TabConfig.xml").write_text("<TabConfig />", encoding="utf-8")
    result = context_addin.status(tmp_path)
    assert result["status"] == "not_installed"
    assert not result["actions"]["Copy for AI"]["script_present"]


def test_context_addin_refresh_uses_existing_owned_desktop(monkeypatch):
    calls = []
    desktop = SimpleNamespace(
        odesktop=SimpleNamespace(RefreshToolkitUI=lambda: calls.append("refresh")),
        personallib="/live/PersonalLib",
    )
    ansys = types.ModuleType("ansys")
    aedt = types.ModuleType("ansys.aedt")
    core = types.ModuleType("ansys.aedt.core")
    core.Desktop = lambda **kwargs: desktop
    ansys.aedt = aedt
    aedt.core = core
    monkeypatch.setitem(sys.modules, "ansys", ansys)
    monkeypatch.setitem(sys.modules, "ansys.aedt", aedt)
    monkeypatch.setitem(sys.modules, "ansys.aedt.core", core)
    result = context_addin.refresh(version="2026.1", port=50051, process_id=123)
    assert result["refreshed"] is True
    assert result["personal_lib"].replace("\\", "/").endswith("live/PersonalLib")
    assert calls == ["refresh"]


def test_context_addin_install_prefers_live_personal_lib(tmp_path, monkeypatch):
    calls = []
    refreshed = []
    menu_set = ["Default"]
    desktop = SimpleNamespace(
        personallib=str(tmp_path / "live" / "PersonalLib"),
        odesktop=SimpleNamespace(
            RefreshToolkitUI=lambda: refreshed.append(True),
            GetExeDir=lambda: str(tmp_path / "vendor"),
            GetCustomMenuSet=lambda: menu_set[0],
            GetMessages=lambda *args: [],
            SetCustomMenuSet=lambda name: menu_set.__setitem__(0, name),
        ),
    )

    def add_script_to_menu(name, **kwargs):
        calls.append((name, kwargs))
        return fake_registration(name, **kwargs)

    monkeypatch.setattr(context_addin, "_connect_desktop", lambda **kwargs: desktop)
    icon = tmp_path / "pyansys.png"
    icon.write_bytes(b"png")
    monkeypatch.setattr(context_addin, "_pyaedt_icon", lambda: icon)
    monkeypatch.setitem(
        sys.modules,
        "ansys.aedt.core.extensions.customize_automation_tab",
        SimpleNamespace(add_script_to_menu=add_script_to_menu),
    )
    result = context_addin.install(version="2026.1", port=50051, process_id=123)
    assert result["live_session"] is True
    assert result["refresh_required"] is False
    assert result["status"] == "ready"
    assert result["right_click"]["status"] == "ready"
    assert all(call[1]["personal_lib"] == desktop.personallib for call in calls)
    assert all(call[1]["odesktop"] is desktop.odesktop for call in calls)
    assert refreshed == [True]


def test_context_addin_install_rejects_partial_live_identity(tmp_path):
    with pytest.raises(ValueError, match="provided together"):
        context_addin.install(tmp_path, version="2026.1")


def test_install_upgrade_repair_preserves_unrelated_buttons_and_tracks_python(
    tmp_path, monkeypatch
):
    monkeypatch.setitem(
        sys.modules,
        "ansys.aedt.core.extensions.customize_automation_tab",
        SimpleNamespace(add_script_to_menu=fake_registration),
    )
    monkeypatch.setattr(context_addin, "_pyaedt_icon", lambda: tmp_path / "icon.png")
    context_addin.install(tmp_path, profile_id="test-profile")
    tab = tmp_path / "Toolkits" / "Project" / "TabConfig.xml"
    tree = ET.parse(tab)
    ET.SubElement(tree.getroot(), "button", label="User Tool")
    tree.write(tab)
    script = (
        tmp_path / "Toolkits" / "Project" / "CopyAgentContext" / "Lib" / "copy_agent_context.py"
    )
    script.write_text("stale copied file", encoding="utf-8")
    assert context_addin.status(tmp_path)["status"] == "repair_required"
    context_addin.reconcile_configured("test-profile")
    assert context_addin.status(tmp_path)["automation_status"] == "ready"
    assert context_addin.status(tmp_path)["right_click"]["status"] == "requires_live_session"
    assert "User Tool" in tab.read_text(encoding="utf-8")
    assert len(list(ET.parse(tab).iter("button"))) == 2
    context_addin.reconcile_configured("test-profile")
    assert len(list(ET.parse(tab).iter("button"))) == 2
    old = context_addin._signature()
    monkeypatch.setattr(context_addin, "_signature", lambda: {**old, "python": "/new/python"})
    assert context_addin.status(tmp_path)["status"] == "repair_required"


def test_status_does_not_create_missing_personal_lib(tmp_path):
    absent = tmp_path / "not-created"
    assert context_addin.status(absent)["status"] == "not_installed"
    assert not absent.exists()


def test_uninstall_forgets_registration_so_startup_does_not_reinstall(tmp_path, monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "ansys.aedt.core.extensions.customize_automation_tab",
        SimpleNamespace(add_script_to_menu=fake_registration),
    )
    monkeypatch.setattr(context_addin, "_pyaedt_icon", lambda: tmp_path / "icon.png")
    context_addin.install(tmp_path, profile_id="demo")
    context_addin.uninstall(tmp_path)
    assert context_addin.reconcile_configured("demo")["status"] == "not_configured"
    assert not (tmp_path / "Toolkits" / "Project" / context_addin.MANIFEST).exists()


def test_install_requires_actual_personal_lib_and_reuses_registered_root(tmp_path, monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "ansys.aedt.core.extensions.customize_automation_tab",
        SimpleNamespace(add_script_to_menu=fake_registration),
    )
    monkeypatch.setattr(context_addin, "_pyaedt_icon", lambda: tmp_path / "icon.png")
    with pytest.raises(ValueError, match="actual AEDT PersonalLib"):
        context_addin.install(profile_id="demo")
    context_addin.install(tmp_path, profile_id="demo")
    assert context_addin.install(profile_id="demo")["personal_lib"] == str(tmp_path.resolve())


def test_status_detects_button_retargeting(tmp_path, monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "ansys.aedt.core.extensions.customize_automation_tab",
        SimpleNamespace(add_script_to_menu=fake_registration),
    )
    monkeypatch.setattr(context_addin, "_pyaedt_icon", lambda: tmp_path / "icon.png")
    context_addin.install(tmp_path)
    tab = tmp_path / "Toolkits" / "Project" / "TabConfig.xml"
    tree = ET.parse(tab)
    list(tree.iter("button"))[0].set("script", "wrong/launcher")
    tree.write(tab)
    assert context_addin.status(tmp_path)["status"] == "repair_required"


def test_button_bootstrap_routes_registered_profile_and_preserves_live_identity(
    tmp_path, monkeypatch
):
    from ansysem_agent_bridge import profiles

    monkeypatch.delenv("ANSYSEM_CONTEXT_BOOTSTRAPPED", raising=False)
    monkeypatch.setenv("PYAEDT_PERSONAL_LIB", str(tmp_path))
    monkeypatch.setenv("PYAEDT_PROCESS_ID", "123")
    monkeypatch.setenv("PYAEDT_DESKTOP_PORT", "456")
    monkeypatch.setattr(
        aedt_context_tool,
        "load_config",
        lambda: {
            "default_profile": "other",
            "context_addins": [{"personal_lib": str(tmp_path), "profile": "selected"}],
        },
    )
    calls = []
    monkeypatch.setattr(
        profiles, "ensure_profile_process", lambda *args, **kwargs: calls.append((args, kwargs))
    )
    aedt_context_tool._prepare_button_process("copy")
    assert calls == [(("selected", ["copy"]), {"module": "ansysem_agent_bridge.aedt_context_tool"})]
    assert os.environ["PYAEDT_PROCESS_ID"] == "123"
    assert os.environ["PYAEDT_DESKTOP_PORT"] == "456"


def test_button_child_keeps_captured_display_over_profile_default(monkeypatch):
    monkeypatch.setenv("ANSYSEM_CONTEXT_BOOTSTRAPPED", "1")
    monkeypatch.setenv("ANSYSEM_CONTEXT_DISPLAY", ":4.0")
    monkeypatch.setenv("DISPLAY", ":3.0")
    aedt_context_tool._prepare_button_process("copy")
    assert os.environ["DISPLAY"] == ":4.0"


def test_button_requires_session_identity_when_no_snapshot_provided(monkeypatch):
    monkeypatch.delenv("ANSYSEM_CONTEXT_CAPTURE", raising=False)
    monkeypatch.delenv("PYAEDT_PROCESS_ID", raising=False)
    with pytest.raises(RuntimeError, match="exact AEDT session"):
        aedt_context_tool._desktop_identity()
