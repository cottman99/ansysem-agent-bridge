from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from ansysem_agent_bridge import aedt_context_tool, context_addin, context_menu
from ansysem_agent_bridge.aedt_addin_assets import native_selection

NS = {"m": context_menu.NS}


def _api(tmp_path, current):
    return SimpleNamespace(
        GetExeDir=lambda: str(tmp_path / "vendor"),
        GetCustomMenuSet=lambda: current[0],
        SetCustomMenuSet=lambda name: current.__setitem__(0, name),
        GetMessages=lambda *args: [],
    )


def _our_items(path):
    root = ET.parse(path).getroot()
    return [
        m
        for m in root.iterfind(".//m:CustomMenu", NS)
        if "/CopyAgentContext/Lib/menus/" in (m.findtext("m:ScriptPath", "", NS))
    ]


def test_3d_modeler_top_menu_is_added_once_and_removed_cleanly(tmp_path):
    current = ["UserMenu"]
    base = tmp_path / "vendor/config/UI/ElectronicsDesktop/UserMenu"
    base.mkdir(parents=True)
    user_top = (
        '<DesignerMenu xmlns="http://www.ansys.com/uiConfigMenu" action="useDefault">'
        '<Context name="3d modeler"><TopMenu><MenuName>My Tools</MenuName><CustomMenu>'
        "<MenuName>Mine</MenuName><ScriptPath>$PERSONALLIB/mine.py</ScriptPath>"
        "</CustomMenu></TopMenu></Context></DesignerMenu>"
    )
    (base / "HFSS.xml").write_text(user_top, encoding="utf-8")
    root = tmp_path / "PersonalLib"
    backup = tmp_path / "backup"

    first = context_menu.install(
        root, desktop=SimpleNamespace(odesktop=_api(tmp_path, current)), backup=backup
    )
    top_xml = base.parent / first["name"] / "HFSS.xml"
    again = context_menu.install(root, registration=first, backup=backup)
    assert context_menu.status(again)["status"] == "ready"

    ours = _our_items(top_xml)
    assert len(ours) == 1
    assert ours[0].findtext("m:MenuName", "", NS) == "Copy for AI"
    assert ours[0].findtext("m:Accelerator", "", NS) == "Ctrl+Shift+C"
    assert ours[0].findtext("m:ShowBitMap", "", NS) == "No"
    own_top = next(
        node
        for node in ET.parse(top_xml).iterfind(".//m:TopMenu", NS)
        if node.findtext("m:MenuName", "", NS) == "EDA Agent"
    )
    assert own_top.get("action") == "add"
    text = top_xml.read_text(encoding="utf-8")
    assert '<Context name="3d modeler">' in text and "Mine" in text
    assert (base / "HFSS.xml").read_text(encoding="utf-8") == user_top
    launcher = root / "Toolkits/Project/CopyAgentContext/Lib/menus"
    assert (launcher / again["top_menu"]["script"].rsplit("/", 1)[-1]).is_file()

    context_menu.uninstall(again, backup=backup)
    assert _our_items(top_xml) == []
    assert "Mine" in top_xml.read_text(encoding="utf-8")
    assert "EDA Agent" not in top_xml.read_text(encoding="utf-8")


def test_aedt_launcher_does_not_wait_for_the_copy_process():
    source = context_addin._fast_copy_launcher_source(bridge_python="/py/bin/python")
    compile(source, "launcher", "exec")
    assert ".wait(" not in source
    assert "ANSYSEM_COPY_T0" in source
    menu_source = context_menu._launcher("auto")
    compile(menu_source, "menu", "exec")
    assert "ANSYSEM_COPY_CAPTURE_MS" in menu_source


def test_each_click_logs_where_the_time_went(tmp_path, monkeypatch):
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("ANSYSEM_COPY_T0", repr(aedt_context_tool._PROCESS_STARTED_AT - 0.2))
    monkeypatch.setenv("ANSYSEM_COPY_CAPTURE_MS", "21.5")
    monkeypatch.setattr(aedt_context_tool, "_COPY_STAGES", {"store_ms": 3.0, "clipboard_ms": 40.0})
    aedt_context_tool._log_copy_outcome()
    aedt_context_tool._log_copy_outcome(RuntimeError("Select an AEDT design first."))
    lines = (tmp_path / "logs/copy-for-ai.jsonl").read_text(encoding="utf-8").splitlines()
    ok, failed = (json.loads(line) for line in lines)
    assert ok["ok"] is True and ok["aedt_capture_ms"] == 21.5
    assert ok["process_start_ms"] >= 199
    assert {"store_ms", "clipboard_ms", "total_ms"} <= ok.keys()
    assert failed["ok"] is False and "Select an AEDT design" in failed["error"]


@pytest.mark.parametrize("phase", ["capture", "size", "spawn"])
@pytest.mark.parametrize("callback", ["ribbon", "menu"])
def test_native_failures_log_even_before_a_worker_starts(tmp_path, monkeypatch, phase, callback):
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "agent"))
    assets = tmp_path / "Toolkits/Project/CopyAgentContext/Lib"
    assets.mkdir(parents=True)
    if phase != "capture":
        size = 30000 if phase == "size" else 1
        (assets / "native_selection.py").write_text(
            f"def capture(desktop, scope):\n    return {{'name': 'x' * {size}}}\n",
            encoding="utf-8",
        )

    def fail_to_spawn(*args, **kwargs):
        assert kwargs["env"]["ANSYSEM_CONTEXT_CAPTURE"] == '{"name": "x"}'
        raise OSError("worker executable unavailable")

    if os.name == "posix":
        monkeypatch.setitem(sys.modules, "subprocessdotnet", SimpleNamespace(Popen=fail_to_spawn))
    else:
        monkeypatch.setattr(subprocess, "Popen", fail_to_spawn)
    messages = []
    desktop = SimpleNamespace(
        GetPersonalLibDirectory=lambda: str(tmp_path),
        AddMessage=lambda *args: messages.append(args),
    )
    source = (
        context_addin._fast_copy_launcher_source(bridge_python="/py/bin/python")
        if callback == "ribbon"
        else context_menu._launcher("canvas")
    )
    exec(compile(source, callback, "exec"), {"oDesktop": desktop})
    log = tmp_path / "agent/logs/copy-for-ai.jsonl"
    (entry,) = map(json.loads, log.read_text(encoding="utf-8").splitlines())
    assert entry["ok"] is False
    assert entry["phase"] == ("spawn" if phase == "spawn" else "capture")
    assert entry["error"] in messages[0][-1]
    assert entry["total_ms"] >= entry["aedt_capture_ms"] >= 0


def test_capture_falls_back_to_3d_modeler_without_get_active_editor():
    editor = SimpleNamespace(GetSelections=lambda: ["GateAir"])
    requested = []
    design = SimpleNamespace(
        GetName=lambda: "Design",
        GetDesignType=lambda: "HFSS",
        SetActiveEditor=lambda name: requested.append(name) or editor,
    )
    project = SimpleNamespace(
        GetName=lambda: "Project",
        GetPath=lambda: "scratch",
        GetActiveDesign=lambda: design,
    )
    desktop = SimpleNamespace(
        GetActiveProject=lambda: project,
        GetProcessID=lambda: 123,
        GetGrpcServerPort=lambda: 50051,
        GetVersion=lambda: "2026.1",
    )
    assert native_selection.capture(desktop, "canvas")["selection"]["objects"] == ["GateAir"]
    assert requested == ["3D Modeler"]
