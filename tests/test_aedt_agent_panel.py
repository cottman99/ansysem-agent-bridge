from __future__ import annotations

from pathlib import Path

from ansysem_agent_bridge.aedt_agent_panel import AedtPanelController
from ansysem_agent_bridge.aedt_context_tool import record_aedt_execution


def test_aedt_panel_controller_full_lifecycle(tmp_path: Path):
    staging_file = tmp_path / "vnext-staging.json"
    selections = iter(
        [
            {
                "project_name": "Diff_Via",
                "design": "diffViaNominal",
                "selection": {"hierarchy": ["line_3", "Via_P"]},
            },
            {
                "project_name": "Diff_Via",
                "design": "diffViaNominal",
                "selection": {"hierarchy": ["rect_6", "Port1", "Port2"]},
            },
        ]
    )
    ctrl = AedtPanelController(
        staging_path=staging_file,
        selection_provider=lambda: next(selections),
    )

    b1 = ctrl.capture_current_selection("优化反焊盘直径与 Via Stub")
    assert b1["state"] == "staging"
    assert len(b1["groups"]) == 1
    assert ctrl.last_capture_ms is not None

    b2 = ctrl.capture_current_selection("锁死参考面与 Port1/2")
    assert len(b2["groups"]) == 2
    assert b2["groups"][0]["label"] == "A组"
    assert b2["groups"][1]["label"] == "B组"

    # Delete and re-check or dispatch
    dispatched = ctrl.dispatch_all()
    assert dispatched["state"] == "dispatched"
    assert len(dispatched["groups"]) == 2

    # Record copy_solve execution statuses (succeeded + failed)
    record_aedt_execution(
        "cs-001",
        status="succeeded",
        summary="隔离 copy_solve 导出 diff_via_opt.s4p",
        cellview="Diff_Via:diffViaNominal",
        elapsed_ms=1420.5,
        groups=dispatched["groups"],
        staging_path=staging_file,
    )
    record_aedt_execution(
        "cs-002",
        status="failed",
        summary="扫参边界超限校验",
        cellview="Diff_Via:diffViaNominal",
        elapsed_ms=210.0,
        error="antipad_radius exceeds via pitch clearance",
        staging_path=staging_file,
    )

    snap = ctrl.snapshot()
    assert len(snap["history"]) == 2
    assert snap["history"][0]["status"] == "failed"
    assert snap["history"][1]["status"] == "succeeded"

    # Clearing active groups preserves execution history
    cleared = ctrl.clear_groups()
    assert cleared["groups"] == []
    assert len(cleared["history"]) == 2
