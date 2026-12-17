from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

from ansysem_agent_bridge import aedt_context_tool, runtime_adapter
from ansysem_agent_bridge.runtime_adapter import (
    CANONICAL_OPS,
    FAST_OPS,
    DurableAnsysService,
    RequestV2,
)


def _req(operation: str, payload: dict | None = None, target: dict | None = None, **extra):
    return RequestV2(
        operation=operation,
        target=target or {},
        payload=payload or {},
        **extra,
    )


def test_protocol_v2_handshake_and_fast_ops_over_stdio(tmp_path: Path) -> None:
    frames = (
        json.dumps({"protocol": "eda-runtime.handshake/v2", "version": 2})
        + "\n"
        + json.dumps(_req("bridge.info").to_dict())
        + "\n"
        + json.dumps(_req("context.list", {"limit": 10}).to_dict())
        + "\n"
    )
    source = io.StringIO(frames)
    destination = io.StringIO()
    runtime_adapter.serve(
        tmp_path / "jobs.sqlite3",
        tmp_path / "ledger.sqlite3",
        source,
        destination,
    )
    lines = [json.loads(line) for line in destination.getvalue().splitlines()]
    assert lines[0] == {
        "protocol": "eda-runtime.handshake/v2",
        "version": 2,
        "bridge": "ansysem",
        "bridge_version": "0.6.0a8",
        "fast_ops": list(FAST_OPS),
    }
    assert lines[1]["protocol"] == "eda-runtime.response/v2"
    assert lines[1]["ok"] is True
    assert lines[1]["status"] == "completed"
    assert "bridge" in lines[1]["data"]
    assert lines[1]["data"]["bridge"] == "ansysem"
    assert lines[1]["data"]["bridge_version"] == "0.6.0a8"
    probe = lines[1]["data"]["pyaedt"]
    assert probe["python"]
    assert probe["available"] or "--remote-python" in probe["hint"]
    assert set(lines[1]["data"]["capabilities"]["operations"]) == CANONICAL_OPS
    assert lines[2]["ok"] is True
    assert lines[2]["data"] == {"contexts": [], "latest_id": None}


def test_context_list_and_get_read_contexts_dir_directly(tmp_path: Path) -> None:
    aedt = tmp_path / "Demo.aedt"
    aedt.write_text("$begin 'AnsoftProject'\n", encoding="utf-8")
    saved = aedt_context_tool.store_context(
        {
            "project": str(aedt),
            "project_name": "Demo",
            "design": "HFSSDesign1",
            "design_type": "HFSS",
            "version": "2026.1",
            "scope": "selection",
            "selection": {"objects": ["Box1", "Port1"]},
            "session": {"pid": 1234, "port": 50051, "display": ":0"},
        }
    )

    service = DurableAnsysService(tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3")
    listed = service.handle(_req("context.list", {"limit": 5}))
    assert listed.ok is True
    assert listed.data["latest_id"] == saved["id"]
    assert len(listed.data["contexts"]) == 1
    assert listed.data["contexts"][0]["uri"] == f"eda://c/{saved['id']}"

    got = service.handle(_req("context.get", {"ids": [saved["id"], "dead00", "../escape"]}))
    assert got.ok is True
    assert set(got.data["contexts"]) == {saved["id"]}
    assert got.data["contexts"][saved["id"]]["markdown"] == saved["markdown"]
    assert set(got.data["missing"]) == {"dead00", "../escape"}


def test_docs_ops_return_flat_v2_data(tmp_path: Path, monkeypatch) -> None:
    docs_root = tmp_path / "docs"
    md_dir = docs_root / "markdown" / "hfss"
    md_dir.mkdir(parents=True)
    (md_dir / "Ports.md").write_text(
        "# Ports\n\ncreate_wave_port assigns an excitation.\n", encoding="utf-8"
    )

    service = DurableAnsysService(tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3")

    st = service.handle(_req("docs.status", {"docs_root": str(docs_root), "eda_version": "2026.1"}))
    assert st.ok is True
    assert st.data["ready"] is True
    assert st.data["doc_count"] == 1
    assert st.data["eda_version"] == "2026.1"
    assert st.data["building"] is False

    qr = service.handle(
        _req("docs.query", {"docs_root": str(docs_root), "query": "create_wave_port"})
    )
    assert qr.ok is True
    assert len(qr.data["hits"]) == 1
    hit_path = qr.data["hits"][0]["path"]

    gt = service.handle(
        _req("docs.get", {"docs_root": str(docs_root), "path": hit_path, "focus": "wave_port"})
    )
    assert gt.ok is True
    assert gt.data["path"] == hit_path
    assert "assigns an excitation" in gt.data["content"]
    assert gt.data["truncated"] is False

    sym = service.handle(
        _req("docs.symbol", {"query": "solve_and_extract_sparams", "sdk": "pyaedt"})
    )
    assert sym.ok is True
    assert any(item["name"] == "solve_and_extract_sparams" for item in sym.data["symbols"])


def test_copy_solve_submits_detached_job_with_idempotency_and_cancel(
    tmp_path: Path, monkeypatch
) -> None:
    aedt = tmp_path / "PatchAnt.aedt"
    aedt.write_text("$begin 'HFSSModel'\nName='HFSSDesign1'\n", encoding="utf-8")
    spawned: list[list[str]] = []
    service = DurableAnsysService(
        tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3", profile_id="sim-profile"
    )

    def fake_spawn(command, **kwargs):
        spawned.append(command)
        kwargs["store"].record_event(kwargs["job_id"], {"event": "worker.spawned", "pid": 99999999})
        return 99999999

    monkeypatch.setattr(service, "spawn", fake_spawn)
    req = _req(
        "eda.copy_solve",
        payload={"code": "def run(api, ctx):\n    return {'ok': True}\n"},
        target={"workspace_or_project": str(aedt), "design_or_cellview": "HFSSDesign1"},
        idempotency_key="idem_cs_1",
    )
    first = service.handle(req)
    retry = service.handle(req)
    assert first.ok is True
    assert first.status == "accepted"
    assert first.job_id == retry.job_id
    assert first.data["job_id"] == first.job_id
    assert first.data["patch_id"] == retry.data["patch_id"]
    assert first.data["stage_dir"]
    assert len(spawned) == 1
    assert "--profile" in spawned[0] and "sim-profile" in spawned[0]

    # Cancel queued job -> immediate cancelled status
    cancelled = service.handle(_req("job.cancel", {"job_id": first.job_id, "reason": "stop"}))
    assert cancelled.ok is True
    assert cancelled.data["cancelled"] is True
    assert cancelled.data["status"] == "cancelled"

    status = service.handle(_req("job.status", {"job_id": first.job_id}))
    assert status.ok is True
    assert status.data["status"] == "cancelled"


def test_worker_runs_copy_solve_to_completion_and_job_status_reports_result(
    tmp_path: Path, monkeypatch
) -> None:
    aedt = tmp_path / "PatchAnt.aedt"
    aedt.write_text("$begin 'HFSSModel'\nName='HFSSDesign1'\n", encoding="utf-8")
    jobs_path = tmp_path / "jobs.sqlite3"
    ledger_path = tmp_path / "ledger.sqlite3"
    service = DurableAnsysService(jobs_path, ledger_path)
    monkeypatch.setattr(service, "spawn", lambda *a, **kw: 123)
    accepted = service.handle(
        _req(
            "eda.copy_solve",
            payload={"code": "def run(api, ctx):\n    return {'s11_db': -18.2}\n"},
            target={"workspace_or_project": str(aedt), "design_or_cellview": "HFSSDesign1"},
            idempotency_key="idem_worker_1",
        )
    )
    monkeypatch.setattr(
        runtime_adapter.AnsysBridgeAdapter,
        "execute_copy_solve_sync",
        lambda self, req, admission=None: {
            "patch_id": req.payload["patch_id"],
            "runtime": "ansys.pyaedt.hfss",
            "metrics": {"s11_db": -18.2},
            "artifacts": [str(tmp_path / "out.aedt")],
        },
    )
    worker_res = runtime_adapter.run_worker(jobs_path, ledger_path, accepted.job_id)
    assert worker_res.ok is True
    assert worker_res.status == "completed"
    status = service.handle(_req("job.status", {"job_id": accepted.job_id}))
    assert status.data["status"] == "completed"
    assert status.data["result"]["metrics"] == {"s11_db": -18.2}
    assert status.data["artifacts"] == [str(tmp_path / "out.aedt")]


def test_job_status_recovers_dead_worker_as_failed(tmp_path: Path, monkeypatch) -> None:
    service = DurableAnsysService(tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3")
    job = service.store.submit(
        _req("eda.copy_solve", {"code": "def run(a, c): return {}"}),
        patch_id="patch_dead",
        stage_dir=str(tmp_path / "stage"),
    )
    service.store.transition(
        job["job_id"], "running", detail={"event": "worker.started", "pid": 99999999}
    )
    monkeypatch.setattr(runtime_adapter, "_pid_is_alive", lambda _pid: False)
    status = service.handle(_req("job.status", {"job_id": job["job_id"]}))
    assert status.ok is True
    assert status.data["status"] == "failed"
    assert status.data["error"]["code"] == "worker_orphaned"


def test_cli_serve_keeps_protocol_v2_on_real_stdout(tmp_path: Path) -> None:
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "ansysem_agent_bridge.cli",
            "runtime",
            "serve",
            "--jobs",
            str(tmp_path / "jobs.sqlite3"),
            "--ledger",
            str(tmp_path / "ledger.sqlite3"),
        ],
        input=json.dumps({"protocol": "eda-runtime.handshake/v2", "version": 2}) + "\n",
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    lines = process.stdout.splitlines()
    handshake = json.loads(lines[0])
    assert handshake["protocol"] == "eda-runtime.handshake/v2"
    assert handshake["version"] == 2
    assert handshake["bridge"] == "ansysem"
    assert handshake["bridge_version"] == "0.6.0a8"
