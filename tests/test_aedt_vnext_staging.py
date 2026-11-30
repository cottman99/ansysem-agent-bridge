"""Tests for AEDT native selection -> vnext-staging.json multi-group staging & clipboard."""

from __future__ import annotations

from pathlib import Path

from ansysem_agent_bridge.aedt_context_tool import (
    format_vnext_batch_clipboard,
    stage_selection_to_vnext,
)


def test_aedt_multigroup_staging_and_clipboard_summary(tmp_path: Path) -> None:
    staging_file = tmp_path / "vnext-staging.json"
    id_a = {
        "project": str(tmp_path / "Diff_Via.aedt"),
        "project_name": "Diff_Via",
        "design": "HFSS3DLayout1",
        "target_kind": "selection",
        "selection": {
            "source": "canvas",
            "objects": ["Via_P", "Via_N"],
            "hierarchy": ["Via_P", "Via_N"],
            "path": ["Diff_Via", "HFSS3DLayout1"],
        },
    }
    id_b = {
        "project": str(tmp_path / "Diff_Via.aedt"),
        "project_name": "Diff_Via",
        "design": "HFSS3DLayout1",
        "target_kind": "selection",
        "selection": {
            "source": "canvas",
            "objects": ["GND_Stitch_1"],
            "hierarchy": ["GND_Stitch_1"],
            "path": ["Diff_Via", "HFSS3DLayout1"],
        },
    }

    b1 = stage_selection_to_vnext(
        id_a, note="优化反焊盘尺寸与stub长度", dispatch=False, staging_path=staging_file
    )
    assert b1["state"] == "staging"
    assert len(b1["groups"]) == 1
    assert b1["groups"][0]["label"] == "#1"
    assert b1["groups"][0]["eda"] == "ansysem"

    b2 = stage_selection_to_vnext(
        id_b, note="保持回流地孔位置不变", dispatch=True, staging_path=staging_file
    )
    assert b2["state"] == "dispatched"
    assert len(b2["groups"]) == 2
    assert b2["groups"][1]["label"] == "#2"

    clip = format_vnext_batch_clipboard(b2)
    assert "#1 (Diff_Via:HFSS3DLayout1 [Via_P, Via_N])" in clip
    assert "#2 (Diff_Via:HFSS3DLayout1 [GND_Stitch_1])" in clip
    assert "eda.context" in clip

    cleared = stage_selection_to_vnext(id_a, clear=True, staging_path=staging_file)
    assert cleared["groups"] == []
