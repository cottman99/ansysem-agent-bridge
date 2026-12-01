from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from eda_bridge_runtime import ExecutionLedger, RequestEnvelope

from ansysem_agent_bridge.native_program import _parse_ansys_progress
from ansysem_agent_bridge.runtime_adapter import DurableAnsysService, _AnsysAdapterBase


def test_ansys_copy_solve_resource_keys_do_not_lock_original_project(tmp_path: Path) -> None:
    aedt = tmp_path / "SampleProject.aedt"
    aedt.write_text("", encoding="utf-8")

    req_solve = RequestEnvelope(
        purpose="Long EM copy_solve",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={
            "mode": "copy_solve",
            "workspace": str(aedt),
            "patch_id": "patch_abc123",
            "max_runtime_seconds": 3600,
        },
        idempotency_key="ans-cs-1",
    )
    keys = _AnsysAdapterBase.resource_keys(req_solve)
    assert len(keys) == 1
    assert ":copy_solve:" in keys[0]
    assert keys[0].endswith(":patch_abc123")
    canonical_orig = f"ansys-electronics-desktop:path:{os.path.normcase(str(aedt.resolve()))}"
    assert canonical_orig not in keys

    # Meanwhile, a normal live_patch still targets the canonical project path
    req_live = RequestEnvelope(
        purpose="Live edit",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={"mode": "live_patch", "workspace": str(aedt), "patch_id": "patch_live"},
        idempotency_key="ans-lp-1",
    )
    assert canonical_orig in _AnsysAdapterBase.resource_keys(req_live)


def test_ansys_copy_solve_uses_max_runtime_not_wait_seconds(tmp_path: Path, monkeypatch) -> None:
    aedt = tmp_path / "SampleProject.aedt"
    aedt.write_text("project", encoding="utf-8")
    captured_plans: list[dict] = []

    monkeypatch.setenv("EDA_RUNTIME_HOME", str(tmp_path / "rt_home"))
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026 R1"),
    )
    monkeypatch.setattr(
        "ansysem_agent_bridge.project_bundle.bundle_content_sha256",
        lambda _p: "a" * 64,
    )
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.execute_native_program",
        lambda plan, **_kw: captured_plans.append(plan) or {"program_result": {"ok": True}, "validation_result": {"status": "passed"}},
    )

    from ansysem_agent_bridge.runtime_adapter import build_runtime

    rt = build_runtime(tmp_path / "ledger.sqlite3")
    req = RequestEnvelope(
        purpose="Isolated sweep",
        target={"eda": "ansys-electronics-desktop", "version": "2026 R1"},
        operation="vnext.run",
        payload={
            "mode": "copy_solve",
            "workspace": str(aedt),
            "cellview": "SampleProject:Design1",
            "patch_id": "patch_budget",
            "code": "def run(api, context):\n    return {'ok': True}\n",
            "summary": "Budget test",
            "wait_seconds": 15,
            "max_runtime_seconds": 7200,
            "stall_timeout_seconds": 1200,
        },
        idempotency_key="ans-budget-1",
    )
    res = rt.execute(req)
    assert res.status == "passed"
    assert len(captured_plans) == 1
    assert captured_plans[0]["limits"]["timeout_seconds"] == 7200
    assert captured_plans[0]["limits"]["stall_timeout_seconds"] == 1200


def test_parse_ansys_progress_extracts_adaptive_pass_and_deltas() -> None:
    p1 = _parse_ansys_progress(
        "PyAEDT INFO: Solving design setup HFSS Setup 1\nAdaptive Pass 4, DeltaS = 0.0241\n",
        "",
    )
    assert p1["phase"] == "solving"
    assert "Adaptive Pass 4" in p1["detail"]
    assert "0.0241" in p1["detail"]

    p2 = _parse_ansys_progress("PyAEDT INFO: Design setup HFSS Setup 1 solved correctly in 42s\n", "")
    assert p2["phase"] == "postprocess"


def test_durable_ansys_service_exposes_default_budgets_and_detach(tmp_path: Path) -> None:
    svc = DurableAnsysService(tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3")
    req_cs = RequestEnvelope(
        purpose="check copy_solve detach",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={"mode": "copy_solve"},
        idempotency_key="d-1",
    )
    req_lp = RequestEnvelope(
        purpose="check live_patch sync",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={"mode": "live_patch"},
        idempotency_key="d-2",
    )
    assert svc.should_detach(req_cs) is True
    assert svc.should_detach(req_lp) is False


def test_infer_aedt_design_name_used_when_cellview_omitted(tmp_path: Path, monkeypatch) -> None:
    from ansysem_agent_bridge.runtime_adapter import _infer_aedt_design_name, build_runtime

    aedt = tmp_path / "SampleBoard.aedt"
    aedt.write_text(
        "$begin 'AnsoftProject'\n"
        "\t$begin 'PlanarEMCircuit'\n"
        "\t\tRepRewriteV2=true\n"
        "\t\tName='CustomViaDesign'\n"
        "\t\tDesignID=0\n"
        "\t$end 'PlanarEMCircuit'\n"
        "$end 'AnsoftProject'\n",
        encoding="utf-8",
    )
    assert _infer_aedt_design_name(aedt) == "CustomViaDesign"

    captured_plans: list[dict] = []
    monkeypatch.setenv("EDA_RUNTIME_HOME", str(tmp_path / "rt_home"))
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026 R1"),
    )
    monkeypatch.setattr(
        "ansysem_agent_bridge.project_bundle.bundle_content_sha256",
        lambda _p: "a" * 64,
    )
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.execute_native_program",
        lambda plan, **_kw: captured_plans.append(plan)
        or {"program_result": {"ok": True}, "validation_result": {"status": "passed"}},
    )

    rt = build_runtime(tmp_path / "ledger.sqlite3")
    req = RequestEnvelope(
        purpose="Infer design when cellview omitted",
        target={"eda": "ansys-electronics-desktop", "version": "2026 R1"},
        operation="vnext.run",
        payload={
            "mode": "copy_solve",
            "workspace": str(aedt),
            "patch_id": "patch_infer",
            "code": "def run(api, context):\n    return {'ok': True}\n",
            "summary": "Infer design name",
        },
        idempotency_key="ans-infer-1",
    )
    res = rt.execute(req)
    assert res.status == "passed"
    assert captured_plans[0]["scope"]["selectors"]["design"] == "CustomViaDesign"

