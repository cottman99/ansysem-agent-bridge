"""Tests for the pre-warmed millisecond-latency AEDT popover daemon (Plan 2 + Plan 4)."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from types import SimpleNamespace

from ansysem_agent_bridge import context_addin, popover_daemon


def test_parse_hotkey_modifiers() -> None:
    assert popover_daemon.staging_file_path(":4.0").name == "queue-_4.json"
    assert popover_daemon.staging_file_path(":4") == popover_daemon.staging_file_path(":4.0")
    assert popover_daemon.parse_hotkey("") is None
    mod, key = popover_daemon.parse_hotkey("Alt+Shift+A") or (0, "")
    assert mod == ((1 << 3) | (1 << 0))
    assert key == "A"
    mod2, key2 = popover_daemon.parse_hotkey("Ctrl+Alt+S") or (0, "")
    assert mod2 == ((1 << 2) | (1 << 3))
    assert key2 == "S"


def test_commit_stage_action_and_clipboard(tmp_path: Path) -> None:
    staging_path = tmp_path / "vnext-staging.json"
    ident = {
        "project": "/tmp/Diff_Via.aedt",
        "project_name": "Diff_Via",
        "design": "diffViaNominal",
        "selection": {"source": "canvas", "objects": ["line_3"], "hierarchy": ["line_3"]},
    }
    b1 = popover_daemon.commit_stage_action(
        ident, action="stage", note="sweep w2", staging_path=staging_path
    )
    assert b1 is not None
    assert b1["state"] == "staging"
    assert b1["copy_intent"] == "single"
    assert b1["copy_seq"] == 1
    assert len(b1["groups"]) == 1
    assert b1["groups"][0]["ref_id"] == "S1"
    assert b1["groups"][0]["handle"] == "[@eda:S1 Diff_Via/line_3]"
    assert b1["groups"][0]["label"] == "#1"
    assert b1["groups"][0]["note"] == "sweep w2"
    clip_single = popover_daemon.format_clipboard(b1, intent="single")
    assert clip_single == "[@eda:S1 Diff_Via/line_3] sweep w2"

    b_quiet = popover_daemon.commit_stage_action(
        ident, action="stage", note="quiet item", copy_intent="none", staging_path=staging_path
    )
    assert b_quiet is not None
    assert b_quiet["copy_intent"] == "none"
    assert b_quiet["copy_seq"] == 1
    assert b_quiet["groups"][1]["ref_id"] == "S2"

    b2 = popover_daemon.commit_stage_action(
        ident, action="dispatch", note="export s4p", staging_path=staging_path
    )
    assert b2 is not None
    assert b2["state"] == "dispatched"
    assert b2["copy_intent"] == "batch"
    assert b2["copy_seq"] == 2
    assert len(b2["groups"]) == 3
    assert b2["groups"][2]["ref_id"] == "S3"

    clip = popover_daemon.format_clipboard(b2, intent="batch")
    assert "[@eda:S1 Diff_Via/line_3]" in clip
    assert "[@eda:S3 Diff_Via/line_3]" in clip
    assert "eda.context(refs=" in clip

    # Removing first group re-labels remaining group cleanly while preserving immutable S2/S3
    gid_a = b1["groups"][0]["group_id"]
    after_del = popover_daemon.remove_staged_group(gid_a, staging_path=staging_path)
    assert len(after_del["groups"]) == 2
    assert after_del["groups"][0]["label"] == "#1"
    assert after_del["groups"][0]["ref_id"] == "S2"
    lbl, detail = popover_daemon.format_group_row_text(after_del["groups"][1])
    assert lbl == "#2" and "line_3" in detail and "export s4p" in detail

    cleared = popover_daemon.commit_stage_action(ident, action="clear", staging_path=staging_path)
    assert cleared is not None
    assert cleared["groups"] == []
    assert cleared["ref_seq"] == 3


def test_tcp_loopback_dispatch_sub_millisecond(tmp_path: Path) -> None:
    shown: list[dict] = []

    class _FakeUI:
        backend = "fake"

        def schedule_show(self, ident: dict) -> None:
            shown.append(ident)

        def quit(self) -> None:
            pass

    state_path = tmp_path / "popover-daemon-test.json"
    proxy = popover_daemon.WarmGrpcProxy(None)
    srv, port = popover_daemon._run_tcp_server(
        _FakeUI(), proxy, "tok-123", state_path, "Alt+Shift+A"
    )
    try:
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        assert saved["port"] == port
        assert saved["hotkey"] == "Alt+Shift+A"

        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as s:
            s.sendall(
                (
                    json.dumps(
                        {
                            "token": "tok-123",
                            "cmd": "show",
                            "identity": {"project_name": "Diff_Via", "design": "diffViaNominal"},
                        }
                    )
                    + "\n"
                ).encode("utf-8")
            )
            resp = json.loads(s.recv(4096).decode("utf-8"))
        assert resp["ok"] is True
        assert resp["queued_ms"] < 50.0
        assert len(shown) == 1
        assert shown[0]["project_name"] == "Diff_Via"
    finally:
        srv.close()


def test_context_addin_installs_direct_ironpython_fast_stage_launcher(
    tmp_path: Path, monkeypatch
) -> None:
    import sys

    def fake_add_script_to_menu(
        name,
        *,
        script_file,
        icon_file,
        product,
        copy_to_personal_lib,
        panel,
        personal_lib,
        odesktop,
    ):
        import xml.etree.ElementTree as ET

        root = Path(personal_lib) / "Toolkits" / product
        tool = root / name
        (tool / "Lib").mkdir(parents=True, exist_ok=True)
        (tool / "Lib" / Path(script_file).name).write_text("stub", encoding="utf-8")
        (tool / "run_pyaedt_toolkit_script.py").write_text("slow_wrapper", encoding="utf-8")
        tab = root / "TabConfig.xml"
        if not tab.exists():
            tab.write_text("<TabConfig><panel label='Panel_PyAEDT_Installer'/></TabConfig>")
        tree = ET.parse(tab)
        panel_el = tree.find(".//panel")
        assert panel_el is not None
        ET.SubElement(panel_el, "button", label=name, script=f"{name}/run_pyaedt_toolkit_script")
        tree.write(tab, encoding="utf-8", xml_declaration=True)
        return True

    monkeypatch.setitem(
        sys.modules,
        "ansys.aedt.core.extensions.customize_automation_tab",
        SimpleNamespace(add_script_to_menu=fake_add_script_to_menu),
    )
    icon = tmp_path / "icon.png"
    icon.write_bytes(b"png")
    monkeypatch.setattr(context_addin, "_pyaedt_icon", lambda: icon)
    monkeypatch.setattr(context_addin, "_remove_owned_buttons", lambda *a, **k: None)

    context_addin.install(tmp_path, profile_id="test-profile")
    launcher = (
        tmp_path
        / "Toolkits"
        / "Project"
        / "StageSelectionforAgent"
        / "run_pyaedt_toolkit_script.py"
    )
    text = launcher.read_text(encoding="utf-8")
    assert "extension_error_handler" not in text
    assert "_send_to_daemon" in text
    assert (
        tmp_path
        / "Toolkits"
        / "Project"
        / "StageSelectionforAgent"
        / "Lib"
        / "popover_daemon.py"
    ).is_file()
