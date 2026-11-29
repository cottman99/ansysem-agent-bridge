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

