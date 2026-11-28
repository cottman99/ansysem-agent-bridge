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


def test_ansysem_vnext_honestly_refuses_arbitrary_live_patch() -> None:
    adapter = _AnsysAdapterBase()
    req = RequestEnvelope(
        purpose="Attempt live patch",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={
            "mutating": True,
            "mode": "live_patch",
            "code": "def run(api, context): return {}",
        },
        idempotency_key="k2",
    )
    try:
        adapter._execute_vnext_run(req)
    except ValueError as exc:
        assert "copy_solve" in str(exc)
    else:
        raise AssertionError("Expected ValueError refusing arbitrary live_patch")
