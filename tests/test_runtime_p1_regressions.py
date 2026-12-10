import pytest

from ansysem_agent_bridge import runtime_adapter
from ansysem_agent_bridge.runtime_adapter import DurableAnsysService, RequestV2


def live_request(**changes):
    return RequestV2(
        operation="eda.live_patch",
        target={"design": "Demo"},
        payload={"code": "change_design()", **changes},
        idempotency_key="live-key",
    )


@pytest.mark.parametrize("fails", [False, True])
def test_live_patch_replays_persisted_response_once(tmp_path, monkeypatch, fails):
    calls = []

    def patch(self, request):
        calls.append(request)
        if fails:
            raise RuntimeError("mutation failed")
        return {"changed": True}

    monkeypatch.setattr(runtime_adapter.AnsysBridgeAdapter, "op_eda_live_patch", patch)
    paths = (tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3")
    service = DurableAnsysService(*paths)
    first = service.handle(live_request())
    assert first.status == ("failed" if fails else "completed")
    service.close()
    service = DurableAnsysService(*paths)
    try:
        assert service.handle(live_request()).to_dict() == first.to_dict()
        conflict = service.handle(live_request(code="different_change()"))
        assert conflict.error["code"] == "idempotency_conflict"
        assert service.handle(live_request()).to_dict() == first.to_dict()
        assert len(calls) == 1
    finally:
        service.close()


def test_live_patch_blocks_concurrent_and_interrupted_execution(tmp_path, monkeypatch):
    paths = (tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3")
    owner = DurableAnsysService(*paths)
    contender = DurableAnsysService(*paths)
    calls = []

    def interrupted(request):
        calls.append(request)
        retry = contender.handle(live_request())
        assert retry.error["code"] == "execution_uncertain"
        conflict = contender.handle(live_request(code="different_change()"))
        assert conflict.error["code"] == "idempotency_conflict"
        raise KeyboardInterrupt("simulate process interruption")

    monkeypatch.setattr(owner.adapter, "op_eda_live_patch", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            owner.handle(live_request())
    finally:
        owner.close()
        contender.close()
    restarted = DurableAnsysService(*paths)
    monkeypatch.setattr(restarted.adapter, "op_eda_live_patch", interrupted)
    try:
        assert restarted.handle(live_request()).error["code"] == "execution_uncertain"
        assert len(calls) == 1
    finally:
        restarted.close()


def test_duplicate_queued_workers_keep_all_candidate_pids(tmp_path, monkeypatch):
    paths = (tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3")
    service = DurableAnsysService(*paths)
    other = DurableAnsysService(*paths)
    job_id = service.store.submit(
        RequestV2(operation="eda.copy_solve", target={}, payload={}),
        patch_id="patch",
        stage_dir=str(tmp_path / "stage"),
    )["job_id"]
    monkeypatch.setattr(runtime_adapter, "_pid_is_alive", lambda pid: pid == 101)
    try:
        service.store.record_event(job_id, {"event": "worker.spawned", "pid": 101})
        other.store.record_event(job_id, {"event": "worker.spawned", "pid": 202})
        for pid in (None, 202, 303):
            if pid is not None:
                other.store.record_event(job_id, {"event": "worker.spawned", "pid": pid})
            row = service.store.connection.execute(
                "SELECT worker_pid FROM v2_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            assert row["worker_pid"] is None
            assert service.store.recover_orphans(job_id) == []
            assert service.store.get(job_id)["status"] == "queued"
        # Once a worker owns the running job, only its PID is authoritative.
        service.store.transition(job_id, "running", detail={"event": "worker.started", "pid": 202})
        assert service.store.recover_orphans(job_id)[0]["error"]["code"] == "worker_orphaned"
    finally:
        service.close()
        other.close()
