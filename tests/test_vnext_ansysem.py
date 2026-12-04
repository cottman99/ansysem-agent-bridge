"""Unit tests for AnsysEM vNext adapter operations and honest rollback contract."""

from __future__ import annotations

from eda_bridge_runtime.protocol import RequestEnvelope

from ansysem_agent_bridge.runtime_adapter import (
    _OPERATIONS,
    DurableAnsysService,
    _AnsysAdapterBase,
)


def test_ansysem_vnext_operations_registered_and_detach_policy() -> None:
    for op in ("vnext.context", "vnext.run", "vnext.rollback", "vnext.job_status"):
        assert op in _OPERATIONS

    svc = object.__new__(DurableAnsysService)
    ctx_req = RequestEnvelope(
        purpose="Check vnext context",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.context",
        payload={"mutating": False},
    )
    run_req = RequestEnvelope(
        purpose="Run copy_solve",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={"mutating": True, "mode": "copy_solve"},
        idempotency_key="k1",
    )
    assert svc.should_detach(ctx_req) is False
    assert svc.should_detach(run_req) is True


def test_ansysem_vnext_live_patch_rollback_and_invalid_mode(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "ansys_home"))
    adapter = _AnsysAdapterBase()
    calls: list[dict] = []

    def fake_subprocess(*, request, req_payload, wait_sec):
        calls.append(req_payload)
        return {
            "project": "DemoProj",
            "design": req_payload.get("branch_name") or "Design1",
            "source_design": "Design1",
            "branch_name": req_payload.get("branch_name"),
            "cellview": f"DemoProj:{req_payload.get('branch_name') or 'Design1'}",
            "program_result": {"status": "passed", "result": {"ok": True}},
            "validation_result": {"status": "passed"},
            "elapsed_ms": 12.0,
        }

    monkeypatch.setattr(adapter, "_aedt_live_subprocess", fake_subprocess)

    in_place_req = RequestEnvelope(
        purpose="Live patch variable",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={
            "mutating": True,
            "mode": "live_patch",
            "code": "def run(api, context): return {}",
        },
        idempotency_key="k2",
    )
    res_undo = adapter._execute_vnext_run(in_place_req)
    assert res_undo["status"] == "passed"
    assert res_undo["rollback_mode"] == "aedt_undo"
    assert res_undo["rollback_scope"] == "single_undo_step"
    assert res_undo["rollback_ready"] is True
    assert "rollback_warning" in res_undo

    branch_req = RequestEnvelope(
        purpose="Live patch branched design",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={
            "mutating": True,
            "mode": "live_patch",
            "branch_name": "Design1_branch",
            "code": "def run(api, context): return {}",
        },
        idempotency_key="k3",
    )
    res_branch = adapter._execute_vnext_run(branch_req)
    assert res_branch["status"] == "passed"
    assert res_branch["rollback_mode"] == "delete_branch"
    assert res_branch["rollback_scope"] == "atomic_branch"
    assert "rollback_warning" not in res_branch
    assert len(calls) == 2

    bad_req = RequestEnvelope(
        purpose="Unsupported mode",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={"mutating": True, "mode": "unknown_mode", "code": "def run(api, ctx): pass"},
        idempotency_key="k4",
    )
    try:
        adapter._execute_vnext_run(bad_req)
    except ValueError as exc:
        assert "mode" in str(exc).lower() or "unsupported" in str(exc).lower()
    else:
        raise AssertionError("Expected ValueError for unsupported mode")


def test_ansysem_discovery_filters_bare_awp_root_and_honors_agent_root(
    tmp_path, monkeypatch
) -> None:
    from ansysem_agent_bridge.discovery import discover_installations, select_installation

    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "fresh_ansys_home"))
    v261 = tmp_path / "v261"
    aedt261 = v261 / "AnsysEM"
    aedt261.mkdir(parents=True)
    (aedt261 / "ansysedt.exe").write_text("", encoding="utf-8")

    v252 = tmp_path / "v252" / "AnsysEM"
    v252.mkdir(parents=True)
    (v252 / "ansysedt.exe").write_text("", encoding="utf-8")

    # Official Windows installer sets both AWP_ROOT261=v261 and ANSYSEM_ROOT261=v261/AnsysEM
    found = discover_installations({"AWP_ROOT261": str(v261), "ANSYSEM_ROOT261": str(aedt261)})
    assert len(found) == 1
    assert found[0].version == "2026.1"

    # Explicit ANSYSEM_AGENT_ROOT picks v252 deterministically even when v261 is also in env
    monkeypatch.setenv("ANSYSEM_ROOT261", str(aedt261))
    monkeypatch.setenv("ANSYSEM_ROOT252", str(v252))
    monkeypatch.setenv("ANSYSEM_AGENT_ROOT", str(v252))
    selected = select_installation()
    assert selected.version == "2025.2"
    assert selected.root == str(v252.resolve())
