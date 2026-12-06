"""Tests for dual-format clipboard (text/plain + Codex-mention CF_HTML) in AEDT Copy for AI."""

from __future__ import annotations

from ansysem_agent_bridge import aedt_context_tool


def test_build_copy_html_and_cf_html_utf8_offsets(monkeypatch) -> None:
    monkeypatch.delenv("EDA_COPY_HTML", raising=False)
    monkeypatch.delenv("EDA_MCP_SERVER_NAME", raising=False)

    link = (
        "[HFSS 3D@eda-server · 功放匹配 · poly__13]"
        "(mcp-resource://eda-bridge-runtime/eda%3A%2F%2Fc%2Fd05d2c)"
    )
    html = aedt_context_tool.build_copy_html(link)
    assert html is not None
    assert 'resource-mention-resource-uri="eda://c/d05d2c"' in html
    assert 'resource-mention-server="eda-bridge-runtime"' in html
    assert 'resource-mention-title="HFSS 3D@eda-server · 功放匹配 · poly__13"' in html
    assert f">{link}</span>" in html

    raw = aedt_context_tool._build_windows_cf_html(html)
    assert raw.endswith(b"\x00")
    payload = raw[:-1]
    offsets: dict[str, int] = {}
    for line in payload.split(b"\r\n"):
        if line.startswith((b"Start", b"End")):
            k, v = line.decode("ascii").split(":", 1)
            offsets[k] = int(v)
    assert payload[offsets["StartFragment"] : offsets["EndFragment"]].decode("utf-8") == html

    assert aedt_context_tool.build_copy_html("@eda-bridge-runtime:eda://c/d05d2c") is None

    monkeypatch.setenv("EDA_COPY_HTML", "0")
    assert aedt_context_tool.build_copy_html(link) is None


def test_copy_text_passes_companion_html_on_windows(monkeypatch) -> None:
    seen: list[tuple[str, str | None]] = []

    def fake_win_copy(text: str, *, html: str | None = None) -> bool:
        seen.append((text, html))
        return True

    monkeypatch.setattr(aedt_context_tool.os, "name", "nt")
    monkeypatch.setattr(aedt_context_tool, "_copy_windows_clipboard", fake_win_copy)
    monkeypatch.delenv("EDA_COPY_HTML", raising=False)

    link = "[HFSS@lab · PatchAnt · Port1](mcp-resource://eda-bridge-runtime/eda%3A%2F%2Fc%2F9b4e10)"
    aedt_context_tool._copy_text(link)
    assert len(seen) == 1
    assert seen[0][0] == link
    assert seen[0][1] is not None
    assert 'resource-mention-resource-uri="eda://c/9b4e10"' in seen[0][1]
