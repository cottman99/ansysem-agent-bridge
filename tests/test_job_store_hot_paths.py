import json
import os
import sqlite3

import pytest

from ansysem_agent_bridge import runtime_adapter
from ansysem_agent_bridge.runtime_adapter import DurableAnsysService, RequestV2, V2JobStore


def submit(store):
    return store.submit(
        RequestV2(operation="eda.copy_solve", target={}, payload={}),
        patch_id="patch",
        stage_dir="stage",
    )["job_id"]


def forbidden(*args, **kwargs):
    raise AssertionError("Must not replay event history")


def test_event_append_and_status_are_independent_of_history(tmp_path, monkeypatch):
    service = DurableAnsysService(tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3")
    store = service.store
    job = submit(store)
    other = submit(store)
    store.record_event(other, {"event": "worker.spawned", "pid": 99999999})
    store.transition(job, "running", detail={"event": "worker.started", "pid": os.getpid()})
    monkeypatch.setattr(store, "events", forbidden)
    for percent in range(100):
        event = store.record_event(job, {"event": "job.progress", "progress": {"percent": percent}})
    row = store.connection.execute("SELECT * FROM v2_jobs WHERE job_id = ?", (job,)).fetchone()
    assert row["last_cursor"] == event["cursor"]
    assert row["worker_pid"] == os.getpid()
    assert json.loads(row["latest_progress_json"]) == {"percent": 99}
    stored = store.connection.execute(
        "SELECT * FROM v2_job_events WHERE cursor = ?", (event["cursor"],)
    ).fetchone()
    assert event == {
        "cursor": stored["cursor"],
        "timestamp": stored["timestamp"],
        "status": stored["status"],
        "detail": json.loads(stored["detail_json"]),
    }
    statements = []
    store.connection.set_trace_callback(statements.append)
    response = service._op_job_status(
        RequestV2(operation="job.status", target={}, payload={"job_id": job})
    )
    assert response["progress"] == {"percent": 99}
    assert not any(
        "v2_job_events" in sql or "BEGIN" in sql or "UPDATE" in sql for sql in statements
    )
    assert all(job in sql for sql in statements)
    assert store.get(other)["status"] == "queued"
    monkeypatch.setattr(runtime_adapter, "_pid_is_alive", lambda pid: False)
    assert store.recover_orphans(job)[0]["status"] == "failed"
    assert store.get(other)["status"] == "queued"
    store.close()


def test_legacy_migration_backfills_summaries_once(tmp_path, monkeypatch):
    path = tmp_path / "jobs.sqlite3"
    store = V2JobStore(path)
    job = submit(store)
    store.transition(job, "running", detail={"event": "worker.started", "pid": os.getpid()})
    event = store.record_event(job, {"event": "job.progress", "progress": {"phase": "solve"}})
    store.close()
    with sqlite3.connect(path) as connection:
        for column in ("worker_pid", "latest_progress_json", "last_cursor"):
            connection.execute(f"ALTER TABLE v2_jobs DROP COLUMN {column}")
        connection.execute("DROP INDEX idx_v2_job_events_job_cursor")
    for _ in range(2):
        store = V2JobStore(path)
        monkeypatch.setattr(store, "events", forbidden)
        assert store.latest_progress(job) == {"phase": "solve"}
        assert store.recover_orphans(job) == []
        row = store.connection.execute("SELECT * FROM v2_jobs WHERE job_id = ?", (job,)).fetchone()
        assert row["last_cursor"] == event["cursor"]
        assert row["worker_pid"] == os.getpid()
        assert [
            r[2]
            for r in store.connection.execute("PRAGMA index_info(idx_v2_job_events_job_cursor)")
        ] == ["job_id", "cursor"]
        store.close()


def test_event_summary_rolls_back_with_failed_append(tmp_path, monkeypatch):
    store = V2JobStore(tmp_path / "jobs.sqlite3")
    job = submit(store)
    before = store.events(job)
    update = store._update_event_summary

    def fail(*args):
        update(*args)
        raise RuntimeError("rollback")

    monkeypatch.setattr(store, "_update_event_summary", fail)
    with pytest.raises(RuntimeError, match="rollback"):
        store.record_event(job, {"event": "job.progress", "progress": {"percent": 50}})
    assert store.events(job) == before
    assert store.latest_progress(job) is None
    store.close()
