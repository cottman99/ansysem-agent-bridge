from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from types import SimpleNamespace

from ansysem_agent_bridge import aedt_context_tool, context_addin, context_menu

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
    aedt_context_tool._COPY_STAGES.update(store_ms=3.0, clipboard_ms=40.0)
    aedt_context_tool._log_copy_outcome()
    aedt_context_tool._log_copy_outcome(RuntimeError("Select an AEDT design first."))
    lines = (tmp_path / "logs/copy-for-ai.jsonl").read_text(encoding="utf-8").splitlines()
    ok, failed = (json.loads(line) for line in lines)
    assert ok["ok"] is True and ok["aedt_capture_ms"] == 21.5
    assert ok["process_start_ms"] >= 199
    assert {"store_ms", "clipboard_ms", "total_ms"} <= ok.keys()
    assert failed["ok"] is False and "Select an AEDT design" in failed["error"]
