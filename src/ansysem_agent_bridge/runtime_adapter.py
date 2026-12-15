"""Protocol v2 durable adapter between EDA Bridge Runtime and Ansys Electronics Desktop."""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import queue
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from eda_bridge_runtime.cancellation import cancellation_scope, progress_scope
from eda_bridge_runtime.errors import ExecutionError, error_facts
from eda_bridge_runtime.lease import LeaseStore
from eda_bridge_runtime.redaction import redact

from . import __version__
from .aedt_context_tool import (
    list_context_refs,
    load_context_ref,
    normalize_context_id,
)
from .config import agent_home
from .config import avoid_home_cwd_for_pyaedt as _avoid_home_cwd_for_pyaedt
from .discovery import discover_installations, select_installation
from .docs_backend import docs_status, get_doc, query_docs
from .docs_ingest import _pid_is_alive, discover_docs_root
from .native_backends import BACKENDS
from .native_program import execute_native_program

HANDSHAKE_PROTOCOL = "eda-runtime.handshake/v2"
REQUEST_PROTOCOL = "eda-runtime.request/v2"
RESPONSE_PROTOCOL = "eda-runtime.response/v2"
PROTOCOL_VERSION = 2
BRIDGE_NAME = "ansysem"

FAST_OPS: tuple[str, ...] = (
    "bridge.info",
    "context.list",
    "context.get",
    "docs.status",
    "docs.query",
    "docs.get",
    "docs.symbol",
    "job.status",
    "job.cancel",
)
EXEC_OPS: tuple[str, ...] = (
    "eda.inspect",
    "eda.live_patch",
    "eda.copy_solve",
    "eda.rollback",
)
CANONICAL_OPS: frozenset[str] = frozenset(FAST_OPS + EXEC_OPS)

_DESIGN_BLOCK_RE = re.compile(
    r"\$begin\s+'(HFSSModel|PlanarEMCircuit|HFSS3DLayout|Maxwell3DModel|Maxwell2DModel|"
    r"Q3DModel|Q2DModel|CircuitDesign|IcepakModel)'[\s\S]{0,600}?Name='([^']+)'"
)
_DESIGN_EDITOR_RE = re.compile(r"DesignEditor='([^']+)'")
_BLOCK_TO_RUNTIME = {
    "HFSSModel": "ansys.pyaedt.hfss",
    "PlanarEMCircuit": "ansys.pyaedt.hfss3dlayout",
    "HFSS3DLayout": "ansys.pyaedt.hfss3dlayout",
    "Maxwell3DModel": "ansys.pyaedt.desktop",
    "Maxwell2DModel": "ansys.pyaedt.desktop",
    "Q3DModel": "ansys.pyaedt.desktop",
    "Q2DModel": "ansys.pyaedt.desktop",
    "CircuitDesign": "ansys.pyaedt.desktop",
    "IcepakModel": "ansys.pyaedt.desktop",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _prune_oldest_dirs(root: Path, *, keep: int = 2) -> None:
    """Keep at most ``keep`` newest child directories inside ``root``."""
    if not root.is_dir():
        return
    children = [p for p in root.iterdir() if p.is_dir()]
    if len(children) <= keep:
        return
    children.sort(key=lambda p: p.stat().st_mtime)
    for stale in children[:-keep]:
        shutil.rmtree(stale, ignore_errors=True)


def runtime_state_dir() -> Path:
    path = agent_home(ensure=True) / "runtime"
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_jobs_path() -> Path:
    return runtime_state_dir() / "jobs.sqlite3"


def default_ledger_path() -> Path:
    return runtime_state_dir() / "execution-ledger.sqlite3"


def _manifest_cache_path() -> Path:
    return agent_home(ensure=True) / "runtime" / "manifest-cache.json"


def _patch_store_path() -> Path:
    return agent_home(ensure=True) / "runtime" / "patches.json"


def _leases_db_path() -> Path:
    return agent_home(ensure=True) / "runtime" / "resources.sqlite3"


def _error_object(exc: Exception, *, recoverable: bool = False) -> dict[str, Any]:
    if isinstance(exc, ExecutionError):
        facts = exc.to_dict()
        return {
            "code": str(facts.get("code") or "execution_failed"),
            "message": str(facts.get("message") or str(exc))[:1000],
            "recoverable": recoverable,
            "details": {
                **(facts.get("evidence") or {}),
                **{
                    k: v for k, v in facts.items() if k not in {"code", "message"} and v is not None
                },
            },
        }
    return {
        "code": type(exc).__name__,
        "message": str(exc)[:1000],
        "recoverable": recoverable,
        "details": {},
    }


@dataclass(frozen=True)
class RequestV2:
    operation: str
    target: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)
    request_id: str = field(default_factory=lambda: f"req_{uuid.uuid4().hex[:12]}")
    timeout_seconds: int | float = 30
    idempotency_key: str | None = None
    created_at: str = field(default_factory=_utc_now)
    protocol: str = REQUEST_PROTOCOL

    def __post_init__(self) -> None:
        if self.protocol != REQUEST_PROTOCOL:
            raise ValueError(f"Unsupported request protocol: {self.protocol!r}")
        if not isinstance(self.operation, str) or not self.operation.strip():
            raise ValueError("operation is required")
        if not isinstance(self.target, dict):
            raise ValueError("target must be a JSON object")
        if not isinstance(self.payload, dict):
            raise ValueError("payload must be a JSON object")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RequestV2:
        raw = dict(data)
        return cls(
            protocol=str(raw.get("protocol") or REQUEST_PROTOCOL),
            request_id=str(raw.get("request_id") or f"req_{uuid.uuid4().hex[:12]}"),
            operation=str(raw.get("operation") or ""),
            target=dict(raw.get("target") or {}),
            payload=dict(raw.get("payload") or {}),
            timeout_seconds=raw.get("timeout_seconds", 30),
            idempotency_key=(
                str(raw["idempotency_key"]) if raw.get("idempotency_key") is not None else None
            ),
            created_at=str(raw.get("created_at") or _utc_now()),
        )


@dataclass(frozen=True)
class ResponseV2:
    request_id: str
    ok: bool
    status: str
    job_id: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    error: dict[str, Any] | None = None
    duration_ms: int = 0
    protocol: str = RESPONSE_PROTOCOL

    def __post_init__(self) -> None:
        if self.status not in {"completed", "accepted", "failed", "cancelled"}:
            raise ValueError(f"Invalid response status: {self.status!r}")
        if self.status == "failed" and not self.error:
            raise ValueError("Failed response requires error")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def handshake_response() -> dict[str, Any]:
    return {
        "protocol": HANDSHAKE_PROTOCOL,
        "version": PROTOCOL_VERSION,
        "bridge": BRIDGE_NAME,
        "bridge_version": __version__,
        "fast_ops": list(FAST_OPS),
    }


def _request_fingerprint(request: RequestV2) -> str:
    body = {
        "operation": request.operation,
        "target": request.target,
        "payload": {k: v for k, v in request.payload.items() if k not in {"patch_id", "stage_dir"}},
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class V2JobStore:
    """Durable SQLite job store for detached copy_solve operations."""

    _TRANSITIONS = {
        "queued": {"running", "cancelled", "failed"},
        "running": {"completed", "failed", "cancelled"},
        "completed": set(),
        "failed": set(),
        "cancelled": set(),
    }

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS v2_jobs (
                job_id TEXT PRIMARY KEY,
                request_id TEXT NOT NULL,
                idempotency_key TEXT UNIQUE,
                fingerprint TEXT NOT NULL,
                status TEXT NOT NULL,
                patch_id TEXT NOT NULL,
                stage_dir TEXT NOT NULL,
                request_json TEXT NOT NULL,
                result_json TEXT,
                error_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                worker_pid INTEGER,
                latest_progress_json TEXT,
                last_cursor INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS v2_job_events (
                cursor INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                status TEXT NOT NULL,
                detail_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_v2_job_events_job_cursor
                ON v2_job_events(job_id, cursor);
            CREATE TABLE IF NOT EXISTS v2_job_cancellations (
                job_id TEXT PRIMARY KEY,
                reason TEXT NOT NULL,
                requested_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS v2_live_idempotency (
                idempotency_key TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                status TEXT NOT NULL,
                response_json TEXT
            );
            """
        )
        # Serialize schema inspection and migration across concurrent service/worker starts.
        self.connection.execute("BEGIN IMMEDIATE")
        with self.connection:
            columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(v2_jobs)")}
            additions = {
                "worker_pid": "INTEGER",
                "latest_progress_json": "TEXT",
                "last_cursor": "INTEGER DEFAULT 0",
            }
            migrated = any(name not in columns for name in additions)
            for name, declaration in additions.items():
                if name not in columns:
                    self.connection.execute(f"ALTER TABLE v2_jobs ADD COLUMN {name} {declaration}")
            if migrated:
                # One-time ordered backfill; subsequent status reads never replay history.
                for row in self.connection.execute("SELECT * FROM v2_job_events ORDER BY cursor"):
                    self._update_event_summary(
                        row["job_id"], row["status"], json.loads(row["detail_json"]), row["cursor"]
                    )

    def claim_live_patch(self, request: RequestV2) -> ResponseV2 | None:
        """Commit ownership before mutation; never retry an unfinished execution."""
        fingerprint = _request_fingerprint(request)
        self.connection.execute("BEGIN IMMEDIATE")
        with self.connection:
            row = self.connection.execute(
                "SELECT * FROM v2_live_idempotency WHERE idempotency_key = ?",
                (request.idempotency_key,),
            ).fetchone()
            if row is not None:
                if row["fingerprint"] != fingerprint:
                    raise ExecutionError(
                        "idempotency_conflict",
                        "Idempotency key belongs to a different request",
                        phase="admission",
                    )
                if row["status"] in {"completed", "failed"} and row["response_json"]:
                    return ResponseV2(**json.loads(row["response_json"]))
                raise ExecutionError(
                    "execution_uncertain",
                    "Live patch is running or its outcome is uncertain. Inspect the design "
                    "manually or with a read-only operation before retrying with a new key.",
                    phase="admission",
                )
            self.connection.execute(
                "INSERT INTO v2_live_idempotency VALUES (?, ?, 'running', NULL)",
                (request.idempotency_key, fingerprint),
            )
        return None

    def finish_live_patch(self, request: RequestV2, response: ResponseV2) -> None:
        with self.connection:
            self.connection.execute(
                "UPDATE v2_live_idempotency SET status = ?, response_json = ? "
                "WHERE idempotency_key = ? AND fingerprint = ? AND status = 'running'",
                (
                    response.status,
                    json.dumps(redact(response.to_dict()), ensure_ascii=False, sort_keys=True),
                    request.idempotency_key,
                    _request_fingerprint(request),
                ),
            )

    def submit(
        self,
        request: RequestV2,
        *,
        patch_id: str,
        stage_dir: str,
    ) -> dict[str, Any]:
        fingerprint = _request_fingerprint(request)
        now = _utc_now()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if request.idempotency_key:
                existing = self.connection.execute(
                    "SELECT * FROM v2_jobs WHERE idempotency_key = ?",
                    (request.idempotency_key,),
                ).fetchone()
                if existing:
                    if str(existing["fingerprint"]) != fingerprint:
                        raise ExecutionError(
                            "idempotency_conflict",
                            "Idempotency key belongs to a different request",
                            phase="admission",
                        )
                    self.connection.commit()
                    return self._job(existing)
            job_id = f"job_{uuid.uuid4().hex[:12]}"
            stored_req = RequestV2(
                operation=request.operation,
                target=request.target,
                payload={**request.payload, "patch_id": patch_id, "stage_dir": stage_dir},
                request_id=request.request_id,
                timeout_seconds=request.timeout_seconds,
                idempotency_key=request.idempotency_key,
                created_at=request.created_at,
            )
            self.connection.execute(
                """
                INSERT INTO v2_jobs (
                    job_id, request_id, idempotency_key, fingerprint, status,
                    patch_id, stage_dir, request_json, result_json, error_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, NULL, NULL, ?, ?)
                """,
                (
                    job_id,
                    request.request_id,
                    request.idempotency_key,
                    fingerprint,
                    patch_id,
                    stage_dir,
                    json.dumps(stored_req.to_dict(), sort_keys=True),
                    now,
                    now,
                ),
            )
            self._event(job_id, "queued", {"event": "job.queued", "request_id": request.request_id})
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise
        return self.get(job_id)

    def transition(
        self,
        job_id: str,
        status: str,
        *,
        detail: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.connection.execute("BEGIN IMMEDIATE")
        with self.connection:
            row = self.connection.execute(
                "SELECT * FROM v2_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown job: {job_id}")
            current = str(row["status"])
            if status not in self._TRANSITIONS[current]:
                raise ValueError(f"Invalid job transition: {current} -> {status}")
            now = _utc_now()
            result_json = (
                json.dumps(result, ensure_ascii=False, sort_keys=True)
                if result is not None
                else None
            )
            error_json = (
                json.dumps(error, ensure_ascii=False, sort_keys=True) if error is not None else None
            )
            self.connection.execute(
                """
                UPDATE v2_jobs
                SET status = ?,
                    result_json = COALESCE(?, result_json),
                    error_json = COALESCE(?, error_json),
                    updated_at = ?
                WHERE job_id = ?
                """,
                (status, result_json, error_json, now, job_id),
            )
            self._event(job_id, status, detail or {"event": f"job.{status}"})
        return self.get(job_id)

    def _update_event_summary(self, job_id, status, detail, cursor):
        event = detail.get("event")
        pid = (
            detail.get("pid")
            if event == "worker.started" or (event == "worker.spawned" and status == "queued")
            else None
        )
        progress = detail.get("progress") if event == "job.progress" else None
        ambiguous_spawn = (
            event == "worker.spawned"
            and status == "queued"
            and any(
                ev["detail"].get("event") == "worker.spawned" and ev["detail"].get("pid") != pid
                for ev in self.events(job_id)
            )
        )
        self.connection.execute(
            "UPDATE v2_jobs SET worker_pid = CASE WHEN ? THEN NULL "
            "ELSE COALESCE(?, worker_pid) END, "
            "latest_progress_json = COALESCE(?, latest_progress_json), last_cursor = ? "
            "WHERE job_id = ?",
            (
                ambiguous_spawn,
                pid,
                json.dumps(progress, sort_keys=True) if isinstance(progress, dict) else None,
                cursor,
                job_id,
            ),
        )

    def _event(self, job_id: str, status: str, detail: dict[str, Any]) -> dict[str, Any]:
        timestamp = _utc_now()
        clean_detail = redact(detail)
        cursor = self.connection.execute(
            "INSERT INTO v2_job_events (job_id, timestamp, status, detail_json) "
            "VALUES (?, ?, ?, ?)",
            (job_id, timestamp, status, json.dumps(clean_detail, sort_keys=True)),
        ).lastrowid
        self._update_event_summary(job_id, status, clean_detail, cursor)
        return {"cursor": cursor, "timestamp": timestamp, "status": status, "detail": clean_detail}

    def get(self, job_id: str) -> dict[str, Any]:
        row = self.connection.execute(
            "SELECT * FROM v2_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown job: {job_id}")
        return self._job(row)

    def request(self, job_id: str) -> RequestV2:
        row = self.connection.execute(
            "SELECT request_json FROM v2_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown job: {job_id}")
        return RequestV2.from_dict(json.loads(row["request_json"]))

    def events(self, job_id: str, after_cursor: int = 0) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM v2_job_events WHERE job_id = ? AND cursor > ? ORDER BY cursor",
            (job_id, after_cursor),
        ).fetchall()
        return [
            {
                "cursor": row["cursor"],
                "timestamp": row["timestamp"],
                "status": row["status"],
                "detail": json.loads(row["detail_json"]),
            }
            for row in rows
        ]

    def record_event(self, job_id: str, detail: dict[str, Any]) -> dict[str, Any]:
        self.connection.execute("BEGIN IMMEDIATE")
        with self.connection:
            row = self.connection.execute(
                "SELECT status FROM v2_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown job: {job_id}")
            return self._event(job_id, str(row["status"]), detail)

    def latest_progress(self, job_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT latest_progress_json FROM v2_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown job: {job_id}")
        return json.loads(row[0]) if row[0] else None

    def cancel(self, job_id: str, reason: str = "Cancelled by user") -> dict[str, Any]:
        clean_reason = reason.strip() or "Cancelled by user"
        self.connection.execute("BEGIN IMMEDIATE")
        with self.connection:
            job = self.get(job_id)
            if job["status"] not in {"queued", "running"}:
                return {
                    **job,
                    "cancelled": job["status"] == "cancelled",
                    "cancellation_requested": self.cancellation_requested(job_id),
                }
            self.connection.execute(
                "INSERT OR IGNORE INTO v2_job_cancellations VALUES (?, ?, ?)",
                (job_id, clean_reason, _utc_now()),
            )
            if job["status"] == "queued":
                self.connection.execute(
                    "UPDATE v2_jobs SET status = 'cancelled', updated_at = ? WHERE job_id = ?",
                    (_utc_now(), job_id),
                )
            self._event(
                job_id,
                "cancelled" if job["status"] == "queued" else "running",
                {"event": "cancellation.requested", "reason": clean_reason},
            )
        job = self.get(job_id)
        return {
            **job,
            "status": "cancellation_requested" if job["status"] == "running" else job["status"],
            "cancelled": job["status"] == "cancelled",
            "cancellation_requested": True,
        }

    def cancellation_requested(self, job_id: str) -> bool:
        return (
            self.connection.execute(
                "SELECT 1 FROM v2_job_cancellations WHERE job_id = ?", (job_id,)
            ).fetchone()
            is not None
        )

    def _worker_pids(self, row) -> list[int]:
        if row["worker_pid"] is not None:
            return [int(row["worker_pid"])]
        event = "worker.started" if row["status"] == "running" else "worker.spawned"
        pids = [
            int(ev["detail"]["pid"])
            for ev in self.events(row["job_id"])
            if ev["detail"].get("event") == event
        ]
        return pids[-1:] if row["status"] == "running" else pids

    def recover_orphans(self, job_id: str | None = None) -> list[dict[str, Any]]:
        query = (
            "SELECT job_id, status, worker_pid FROM v2_jobs WHERE status IN ('queued', 'running')"
        )
        rows = self.connection.execute(
            query + (" AND job_id = ?" if job_id is not None else ""),
            (job_id,) if job_id is not None else (),
        ).fetchall()
        recovered: list[dict[str, Any]] = []
        for row in rows:
            pids = self._worker_pids(row)
            if not pids or any(_pid_is_alive(pid) for pid in pids):
                continue
            job_id = str(row["job_id"])
            # Acquire a write lock only for a suspected orphan, then recheck ownership.
            self.connection.execute("BEGIN IMMEDIATE")
            with self.connection:
                current = self.connection.execute(
                    "SELECT job_id, status, worker_pid FROM v2_jobs WHERE job_id = ?", (job_id,)
                ).fetchone()
                if current["status"] not in {"queued", "running"}:
                    continue
                pids = self._worker_pids(current)
                if not pids or any(_pid_is_alive(pid) for pid in pids):
                    continue
                err = {
                    "code": "worker_orphaned",
                    "message": "Detached solver worker exited without writing a terminal result",
                    "recoverable": False,
                    "details": {"last_pid": pids[-1]},
                }
                self.connection.execute(
                    "UPDATE v2_jobs SET status = 'failed', error_json = ?, updated_at = ? "
                    "WHERE job_id = ?",
                    (json.dumps(err, sort_keys=True), _utc_now(), job_id),
                )
                self._event(job_id, "failed", {"event": "worker.orphaned", "last_pid": pids[-1]})
            recovered.append(self.get(job_id))
        return recovered

    def close(self) -> None:
        with suppress(Exception):
            self.connection.close()

    @staticmethod
    def _job(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "job_id": row["job_id"],
            "request_id": row["request_id"],
            "idempotency_key": row["idempotency_key"],
            "status": row["status"],
            "patch_id": row["patch_id"],
            "stage_dir": row["stage_dir"],
            "request": redact(json.loads(row["request_json"])),
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "error": json.loads(row["error_json"]) if row["error_json"] else None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


def _spawn_detached_worker(
    command: list[str],
    *,
    job_id: str,
    log_path: Path,
    store: V2JobStore,
) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stream = log_path.open("ab", buffering=0)
    options: dict[str, object] = {
        "stdin": subprocess.DEVNULL,
        "stdout": stream,
        "stderr": subprocess.STDOUT,
        "close_fds": True,
    }
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        options["start_new_session"] = True
    try:
        process = subprocess.Popen(command, **options)  # noqa: S603
    except Exception:
        stream.close()
        raise
    stream.close()
    store.record_event(
        job_id,
        {"event": "worker.spawned", "pid": process.pid, "log_path": str(log_path)},
    )
    return process.pid


def _infer_aedt_design_info(
    project_path: Path, requested_design: str | None = None
) -> tuple[str | None, str | None]:
    """Return (design_name, block_type) declared inside an .aedt ASCII project file."""
    try:
        with project_path.open("r", encoding="utf-8", errors="ignore") as stream:
            head = stream.read(4 * 1024 * 1024)
    except OSError:
        return (requested_design, None)
    matches = [(m.group(2).strip(), m.group(1).strip()) for m in _DESIGN_BLOCK_RE.finditer(head)]
    if requested_design:
        for name, block in matches:
            if name == requested_design:
                return (name, block)
        for name, block in matches:
            if name.casefold() == requested_design.casefold():
                return (name, block)
    if matches:
        return matches[0]
    editor_match = _DESIGN_EDITOR_RE.search(head)
    if editor_match and editor_match.group(1).strip():
        return (requested_design or editor_match.group(1).strip(), None)
    return (requested_design, None)


def _infer_aedt_design_name(project_path: Path) -> str | None:
    name, _ = _infer_aedt_design_info(project_path)
    return name


def detect_copy_solve_runtime(
    source: Path,
    *,
    requested_design: str | None = None,
    target: Mapping[str, Any] | None = None,
    explicit_runtime: str | None = None,
) -> tuple[str, str, str, str | None]:
    """Select (runtime, mode, resource_kind, design_name) for .aedb, 3D HFSS, 3D Layout, or AEDT."""
    target = target or {}
    if explicit_runtime:
        if explicit_runtime not in BACKENDS:
            raise ValueError(f"Unsupported Ansys runtime: {explicit_runtime!r}")
        backend = BACKENDS[explicit_runtime]
        mode = "offline" if explicit_runtime == "ansys.pyedb" else "background"
        inferred_name, _ = (
            (None, None)
            if explicit_runtime == "ansys.pyedb"
            else _infer_aedt_design_info(source, requested_design)
        )
        return (explicit_runtime, mode, backend.resource_kind, requested_design or inferred_name)

    if source.suffix.casefold() == ".aedb":
        return ("ansys.pyedb", "offline", "edb-database", None)

    inferred_name, block_type = _infer_aedt_design_info(source, requested_design)
    design_name = requested_design or inferred_name
    if block_type and block_type in _BLOCK_TO_RUNTIME:
        runtime_name = _BLOCK_TO_RUNTIME[block_type]
        return (runtime_name, "background", "aedt-project", design_name or "Design1")

    eda_hint = str(target.get("eda") or "").casefold()
    editor_hint = str(target.get("editor") or "").casefold()
    if eda_hint == "hfss3dlayout" or editor_hint == "layout":
        return (
            "ansys.pyaedt.hfss3dlayout",
            "background",
            "aedt-project",
            design_name or "HFSS3DLayout1",
        )
    if eda_hint == "hfss" or editor_hint == "3d modeler":
        return ("ansys.pyaedt.hfss", "background", "aedt-project", design_name or "HFSSDesign1")
    if source.with_suffix(".aedb").is_dir():
        return (
            "ansys.pyaedt.hfss3dlayout",
            "background",
            "aedt-project",
            design_name or "HFSS3DLayout1",
        )
    return ("ansys.pyaedt.hfss", "background", "aedt-project", design_name or "HFSSDesign1")


def _is_windows() -> bool:
    return os.name == "nt"


def authorize_captured_aedt_session(
    context_id: str,
    *,
    project: str | Path | None = None,
    version: str | None = None,
    design: str | None = None,
) -> dict[str, Any]:
    """Validate and return live session coordinates from a host-local eda.context-ref/v1 record."""
    record = load_context_ref(context_id)
    if record is None:
        raise ValueError(f"AnsysEM context reference not found on this host: {context_id!r}")
    session = record.get("session") if isinstance(record.get("session"), dict) else {}
    pid = int(session.get("pid") or 0)
    raw_port = session.get("port")
    port = int(raw_port) if (raw_port is not None and int(raw_port) > 0) else None
    transport = str(session.get("transport") or ("grpc" if port is not None else "com"))
    if pid <= 0 or not _pid_is_alive(pid):
        raise RuntimeError("AnsysEM context session is no longer live")
    if transport == "grpc" and port is None:
        raise RuntimeError("AnsysEM context session is no longer live")
    if transport == "com" and not _is_windows():
        raise RuntimeError(
            "AnsysEM context session has no gRPC port (COM is Windows-only). "
            "Restart AEDT with -grpcsrv <port>."
        )
    recorded_project = str(record.get("workspace_or_project") or "")
    if (
        project
        and recorded_project
        and Path(recorded_project).expanduser().resolve() != Path(project).expanduser().resolve()
    ):
        raise PermissionError("AnsysEM context project identity does not match")
    recorded_version = str(record.get("eda_version") or "")
    if version and recorded_version and recorded_version != str(version):
        raise PermissionError("AnsysEM context version identity does not match")
    recorded_design = str(record.get("design_or_cellview") or "")
    if (
        design
        and recorded_design
        and record.get("scope") != "project"
        and recorded_design != str(design)
    ):
        raise PermissionError("AnsysEM context design identity does not match")
    return {
        "pid": pid,
        "port": port,
        "transport": transport,
        "display": session.get("display"),
        "session_id": session.get("session_id"),
        "version": recorded_version or (str(version) if version else None),
        "project": recorded_project or (str(project) if project else None),
        "design": recorded_design or (str(design) if design else None),
        "ownership": "user-owned-context",
    }


_ORIGINAL_SUBPROCESS_RUN = subprocess.run
_ORIGINAL_SUBPROCESS_POPEN = subprocess.Popen


def _persistent_live_runner(runner: str) -> str:
    """Share the one-shot action implementation, but bind Desktop only once.

    Each action gets a fresh namespace. All imports, COM calls and release run
    on the worker's main thread. The duplicated stdout fd is protocol-only,
    including when native libraries print directly to stdout.
    """
    header, action = runner.split("class _InspectApi:", 1)
    header = header.replace(
        "req_path, res_path = sys.argv[1], sys.argv[2]\n"
        'req = json.loads(open(req_path, encoding="utf-8").read())\n',
        "",
    )
    action = "class _InspectApi:" + action.rsplit("finally:", 1)[0]
    action = action.replace(
        'open(res_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False))',
        "pass  # result is returned through the worker protocol",
    ).replace(
        "except Exception as exc:\n    if req.get", "except BaseException as exc:\n    if req.get"
    )
    return f"""
import contextlib, json, os, sys
sys.stdin.reconfigure(encoding="utf-8")
wire = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
header = compile({header!r}, "<aedt-live-attach>", "exec")
action = compile({action!r}, "<aedt-live-action>", "exec")
bound = None
try:
    for line in sys.stdin:
        fatal = False
        try:
            req = json.loads(line)
            if bound is None:
                bound = {{"req": req}}
                try:
                    exec(header, bound, bound)
                except BaseException:
                    fatal = True
                    raise
            try:
                actual = int(bound["desktop"].odesktop.GetProcessID())
                if actual != int(bound["pid"]):
                    raise RuntimeError("Attached AEDT session identity changed")
            except BaseException:
                fatal = True
                raise
            ns = dict(bound, req=req)
            try:
                exec(action, ns, ns)
            finally:
                # Detect disconnection even when live_patch converted an exception
                # into structured partial-mutation evidence.
                try:
                    if int(bound["desktop"].odesktop.GetProcessID()) != int(bound["pid"]):
                        fatal = True
                except BaseException:
                    fatal = True
            if fatal and ns["out"].get("ok") is not False:
                raise RuntimeError("AEDT connection lost during request")
            reply = {{"result": ns["out"], "fatal": fatal}}
            encoded = json.dumps(reply, ensure_ascii=False)
        except BaseException as exc:
            encoded = json.dumps({{"error": str(exc), "fatal": fatal}})
        wire.write(encoded + "\\n")
        wire.flush()
        if fatal:
            break
finally:
    if bound and "desktop" in bound:
        with contextlib.suppress(BaseException):
            bound["desktop"].release_desktop(close_projects=False, close_on_exit=False)
"""


class _PersistentAedtLiveWorker:
    """Own one Python child, never the attached AEDT process."""

    def __init__(self, python_exe: str, runner: str, env: dict[str, str]):
        self.process = subprocess.Popen(  # noqa: S603
            [python_exe, "-u", "-c", _persistent_live_runner(runner)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=tempfile.gettempdir(),
        )
        self.replies: queue.Queue = queue.Queue()
        self.last_used = time.monotonic()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            for line in self.process.stdout:
                self.replies.put(json.loads(line))
        except (OSError, ValueError):
            pass
        finally:
            self.replies.put(None)

    def request(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        self.process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        try:
            reply = self.replies.get(timeout=timeout)
        except queue.Empty as exc:
            raise subprocess.TimeoutExpired(self.process.args, timeout) from exc
        if reply is None:
            raise RuntimeError("AEDT live worker exited or closed its output")
        self.last_used = time.monotonic()
        return reply

    def close(self):
        with suppress(OSError):
            self.process.stdin.close()
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=2)
        self.process.stdout.close()


class _AedtLiveWorkerPool:
    """Serialize requests and reclaim idle connections without another request."""

    def __init__(self, idle_ttl: float = 120):
        if not 0 < idle_ttl < float("inf"):
            raise ValueError("AEDT live worker idle TTL must be positive and finite")
        self.idle_ttl = idle_ttl
        self.workers: dict[tuple, _PersistentAedtLiveWorker] = {}
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.reaper = threading.Thread(target=self._reap, daemon=True)
        atexit.register(self.close)
        self.reaper.start()

    def _reap(self):
        while not self.stopped.wait(min(self.idle_ttl, 1)):
            with self.lock:
                for key, worker in list(self.workers.items()):
                    if time.monotonic() - worker.last_used >= self.idle_ttl:
                        self.workers.pop(key).close()

    def request(self, key, runner, env, payload, timeout):
        with self.lock:
            if self.stopped.is_set():
                raise RuntimeError("AEDT live worker pool is closed")
            worker = self.workers.get(key)
            if worker and worker.process.poll() is not None:
                self.workers.pop(key).close()
                worker = None
            if worker is None:
                worker = _PersistentAedtLiveWorker(key[0], runner, env)
                self.workers[key] = worker
            try:
                reply = worker.request(payload, timeout)
            except BaseException:
                self.workers.pop(key).close()
                # Never replay a potentially applied live mutation.
                raise
            if reply.get("fatal"):
                self.workers.pop(key).close()
            return reply

    def close(self):
        self.stopped.set()
        with self.lock:
            for worker in self.workers.values():
                worker.close()
            self.workers.clear()
        if threading.current_thread() is not self.reaper:
            self.reaper.join(timeout=2)
        atexit.unregister(self.close)


class AnsysBridgeAdapter:
    """Implements all 13 canonical Protocol v2 bridge operations with flat data responses."""

    name = "ansysem-agent-bridge"
    version = __version__

    def __init__(self):
        self._live_workers = None
        self._live_workers_lock = threading.Lock()

    def close(self):
        with self._live_workers_lock:
            if self._live_workers is not None:
                self._live_workers.close()

    def __del__(self):
        with suppress(Exception):
            self.close()

    def _hydrate_target(self, target: Mapping[str, Any]) -> dict[str, Any]:
        merged = dict(target)
        raw_cid = merged.get("context_id") or merged.get("ref")
        if isinstance(raw_cid, str) and normalize_context_id(raw_cid):
            record = load_context_ref(raw_cid)
            if isinstance(record, dict):
                merged.setdefault("workspace_or_project", record.get("workspace_or_project"))
                merged.setdefault("design_or_cellview", record.get("design_or_cellview"))
                merged.setdefault("eda", record.get("eda"))
                merged.setdefault("eda_version", record.get("eda_version"))
                merged.setdefault("editor", record.get("editor"))
                merged.setdefault("scope", record.get("scope"))
                merged.setdefault("selection", record.get("selection"))
                merged.setdefault("branch_items", record.get("branch_items"))
                if "branch_item_unresolved" in record:
                    merged.setdefault(
                        "branch_item_unresolved", record.get("branch_item_unresolved")
                    )
                if isinstance(record.get("session"), dict):
                    if not merged.get("session"):
                        merged["session"] = dict(record["session"])
                    elif isinstance(merged.get("session"), dict) and record["session"].get(
                        "project_name"
                    ):
                        merged["session"] = dict(merged["session"])
                        merged["session"].setdefault(
                            "project_name", record["session"]["project_name"]
                        )
        return merged

    @staticmethod
    def _extract_workspace_and_cellview(
        target: Mapping[str, Any], payload: Mapping[str, Any]
    ) -> tuple[str | None, str]:
        ws = (
            payload.get("workspace_or_project")
            or payload.get("workspace")
            or payload.get("project")
            or target.get("workspace_or_project")
            or target.get("workspace")
            or target.get("project")
        )
        cv = (
            payload.get("design_or_cellview")
            or payload.get("cellview")
            or payload.get("design")
            or target.get("design_or_cellview")
            or target.get("cellview")
            or target.get("design")
            or ""
        )
        return (str(ws) if ws else None, str(cv).strip())

    @staticmethod
    def _extract_session_coords(
        target: Mapping[str, Any], payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        session = (
            payload.get("session")
            if isinstance(payload.get("session"), Mapping)
            else target.get("session")
            if isinstance(target.get("session"), Mapping)
            else {}
        )
        pid = session.get("pid", target.get("pid", target.get("process_id")))
        raw_port = session.get("port", target.get("port"))
        port = int(raw_port) if (raw_port is not None and int(raw_port) > 0) else None
        display = session.get("display", target.get("display"))
        transport = session.get("transport", target.get("transport"))
        raw_project_name = session.get("project_name", target.get("project_name"))
        project_name = str(raw_project_name).strip() if raw_project_name else None
        return {
            "pid": int(pid) if pid is not None else None,
            "port": port,
            "transport": str(transport) if transport in {"grpc", "com"} else None,
            "display": str(display) if display else None,
            "session_id": session.get("session_id"),
            "project_name": project_name,
        }

    # --- Manifest cache & patch store (always under agent_home()) ---

    @staticmethod
    def _read_manifest_cache(cache_key: str, *, ttl_seconds: float = 15.0) -> dict[str, Any] | None:
        path = _manifest_cache_path()
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        entry = data.get(cache_key)
        if not isinstance(entry, dict):
            return None
        ts = entry.get("cached_at")
        manifest = entry.get("manifest")
        if not isinstance(ts, int | float) or not isinstance(manifest, dict):
            return None
        if (time.time() - float(ts)) > ttl_seconds:
            return None
        return manifest

    @staticmethod
    def _write_manifest_cache(cache_key: str, manifest: dict[str, Any]) -> None:
        path = _manifest_cache_path()
        data: dict[str, Any] = {}
        if path.is_file():
            with suppress(Exception):
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
        data[cache_key] = {"cached_at": time.time(), "manifest": manifest}
        with suppress(Exception):
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            try:
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, path)
            finally:
                with suppress(OSError):
                    if tmp.exists():
                        tmp.unlink()

    @staticmethod
    def _invalidate_manifest_cache() -> None:
        path = _manifest_cache_path()
        with suppress(OSError):
            if path.is_file():
                path.unlink()

    @staticmethod
    def _load_patches() -> dict[str, Any]:
        path = _patch_store_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _save_patches(patches: dict[str, Any]) -> None:
        path = _patch_store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            tmp.write_text(json.dumps(patches, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            with suppress(OSError):
                if tmp.exists():
                    tmp.unlink()

    # --- Live AEDT gRPC subprocess (honors exact captured (pid, port)!) ---

    def _aedt_live_subprocess(
        self,
        *,
        target: Mapping[str, Any],
        req_payload: dict[str, Any],
        wait_sec: int = 60,
    ) -> dict[str, Any]:
        """Run a synchronous manifest, inspect, or live_patch action on live AEDT gRPC."""
        want_version = target.get("eda_version") or target.get("version")
        inst = None
        try:
            inst = select_installation(str(want_version) if want_version else None)
        except Exception:
            found = discover_installations()
            inst = next((x for x in found if getattr(x, "executable", None)), None) or (
                found[0] if found else None
            )
        if inst is None:
            raise RuntimeError("No Ansys AEDT installation found for live gRPC action")

        version = str(getattr(inst, "version", "") or want_version or "2026.1")
        inst_root = str(getattr(inst, "root", "") or "")
        session_coords = self._extract_session_coords(target, req_payload)
        env = dict(os.environ)
        if inst_root:
            parts = version.split(".")
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                tag = parts[0][-2:] + parts[1]
                env.setdefault(f"ANSYSEM_ROOT{tag}", inst_root)
            if os.name == "posix":
                prev_ld = env.get("LD_LIBRARY_PATH", "")
                env["LD_LIBRARY_PATH"] = inst_root + (os.pathsep + prev_ld if prev_ld else "")
        if session_coords.get("display"):
            env["DISPLAY"] = str(session_coords["display"])

        runner = """
import contextlib, hashlib, io, json, os, re, sys, time
from pathlib import Path
req_path, res_path = sys.argv[1], sys.argv[2]
req = json.loads(open(req_path, encoding="utf-8").read())
import ansys.aedt.core
from ansys.aedt.core.generic.general_methods import active_sessions
from eda_bridge_runtime.python_execution import BoundedTextIO, execute_python

want_ver = req.get("version") or "2026.1"
want_pid = req.get("session_pid")
want_port = req.get("session_port")
want_transport = req.get("session_transport")
want_port_pos = int(want_port) if (want_port is not None and int(want_port) > 0) else None
transport = "grpc"


def _attach_com(ver_arg, pid_arg):
    if os.name != "nt":
        raise RuntimeError(
            f"AEDT PID {pid_arg} has no gRPC port (COM is Windows-only). "
            "Restart AEDT with -grpcsrv <port> (for example: ansysedt -grpcsrv 50051)."
        )
    try:
        desk = ansys.aedt.core.Desktop(
            new_desktop=False,
            version=ver_arg,
            port=0,
            aedt_process_id=int(pid_arg),
            close_on_exit=False,
        )
    except Exception as exc:
        raise RuntimeError(
            f"Failed to attach to Windows COM AEDT session PID {pid_arg}: {exc}. "
            "Launch AEDT with -grpcsrv <port> (e.g. ansysedt.exe -grpcsrv 50051) "
            "for reliable binding."
        ) from exc
    actual = int(desk.odesktop.GetProcessID())
    if actual != int(pid_arg):
        with contextlib.suppress(Exception):
            desk.release_desktop(close_projects=False, close_on_exit=False)
        raise RuntimeError(
            f"Requested Windows COM AEDT PID {pid_arg} does not match attached PID {actual}. "
            "Launch AEDT with -grpcsrv <port> for multi-instance binding."
        )
    return desk


def _discover_all_sessions():
    seen = {}
    versions = []
    for cand in (want_ver, "2026.1", "2025.2", "2025.1", "2027.1"):
        if cand and cand not in versions:
            versions.append(cand)
    for cand_ver in versions:
        try:
            sess = active_sessions(version=cand_ver)
        except Exception:
            sess = {}
        for spid, sport in (sess or {}).items():
            ipid = int(spid)
            if ipid not in seen:
                seen[ipid] = (cand_ver, int(sport))
    return seen


if want_pid is not None and want_port_pos is not None:
    ver, port, pid = want_ver, want_port_pos, int(want_pid)
    desktop = ansys.aedt.core.Desktop(
        new_desktop=False,
        version=ver,
        port=port,
        aedt_process_id=pid,
        close_on_exit=False,
    )
    actual_pid = int(desktop.odesktop.GetProcessID())
    if actual_pid != pid:
        with contextlib.suppress(Exception):
            desktop.release_desktop(close_projects=False, close_on_exit=False)
        raise RuntimeError(
            f"Requested AEDT session PID {pid} on port {port} "
            f"does not match attached PID {actual_pid}"
        )
elif want_port_pos is not None:
    ver, port = want_ver, want_port_pos
    desktop = ansys.aedt.core.Desktop(
        new_desktop=False,
        version=ver,
        port=port,
        close_on_exit=False,
    )
    pid = int(desktop.odesktop.GetProcessID())
else:
    all_sessions = _discover_all_sessions()
    if want_pid is not None:
        pid = int(want_pid)
        if pid not in all_sessions:
            raise RuntimeError(f"Requested AEDT session PID {pid} is not active")
        ver, sport = all_sessions[pid]
        if sport > 0:
            port = sport
            desktop = ansys.aedt.core.Desktop(
                new_desktop=False,
                version=ver,
                port=port,
                aedt_process_id=pid,
                close_on_exit=False,
            )
            actual_pid = int(desktop.odesktop.GetProcessID())
            if actual_pid != pid:
                with contextlib.suppress(Exception):
                    desktop.release_desktop(close_projects=False, close_on_exit=False)
                raise RuntimeError(
                    f"Requested AEDT session PID {pid} on port {port} "
                    f"does not match attached PID {actual_pid}"
                )
        else:
            com_pids = sorted(p for p, (_, sp) in all_sessions.items() if sp <= 0)
            if len(com_pids) > 1:
                raise RuntimeError(
                    f"ambiguous_session: Multiple Windows COM AEDT instances active ({com_pids}); "
                    "multi-instance COM binding is unsupported. Restart AEDT with -grpcsrv <port> "
                    "(e.g. ansysedt.exe -grpcsrv 50051) and click Copy for AI again."
                )
            port = None
            transport = "com"
            desktop = _attach_com(ver, pid)
    else:
        if not all_sessions:
            raise RuntimeError("No live AEDT session is available")
        if len(all_sessions) > 1:
            summary = ", ".join(
                f"pid={p}:{'grpc:' + str(sp) if sp > 0 else 'com'}"
                for p, (_, sp) in sorted(all_sessions.items())
            )
            raise RuntimeError(
                f"ambiguous_session: Multiple live AEDT sessions detected ({summary}); "
                "refusing to pick an arbitrary window. Click Copy for AI in the target AEDT "
                "session or supply explicit session pid/port."
            )
        pid, (ver, sport) = next(iter(all_sessions.items()))
        if sport > 0:
            port = sport
            desktop = ansys.aedt.core.Desktop(
                new_desktop=False,
                version=ver,
                port=port,
                aedt_process_id=pid,
                close_on_exit=False,
            )
        else:
            port = None
            transport = "com"
            desktop = _attach_com(ver, pid)

class _InspectApi:
    def __init__(self, app, desktop, pyaedt, oproj=None, reason=None):
        self.app = app
        self.desktop = desktop
        self.pyaedt = pyaedt
        self.odesktop = desktop.odesktop
        self.oproj = oproj
        self.oproject = oproj
        self._reason = reason
    def __getattr__(self, name):
        if self.app is not None and hasattr(self.app, name):
            return getattr(self.app, name)
        extra = f" ({self._reason})" if self._reason else ""
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'{extra}")
    def __dir__(self):
        names = {"app", "desktop", "pyaedt", "odesktop", "oproj", "oproject"}
        if self.app is not None:
            names.update(dir(self.app))
        return sorted(names)

def _run_user_code(source, api, ctx):
    out_buf = BoundedTextIO(1048576)
    err_buf = BoundedTextIO(1048576)
    ns = {"__name__": "__eda_program__", "api": api, "ctx": ctx, "context": ctx, "result": {}}
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        exec(compile(source, "<eda-live-program>", "exec"), ns, ns)
        fn = ns.get("run")
        if callable(fn):
            res = fn(api, dict(ctx))
            if not isinstance(res, dict):
                raise TypeError("run must return a JSON object")
        else:
            raw_res = ns.get("result")
            res = raw_res if isinstance(raw_res, dict) else {"value": raw_res}
    return res, out_buf.getvalue(), err_buf.getvalue()

def disk_snapshot(path):
    try:
        path = Path(path)
        return (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
    except (OSError, ValueError, TypeError):
        return None

source_path = None
before_disk = None
mutation_started = False
save_result = "not_saved"
save_warning = None

def observations():
    after_disk = disk_snapshot(source_path)
    return {
        "save_policy": req.get("save_policy", "user_approval"),
        "source_disk_state": (
            "unknown" if before_disk is None or after_disk is None
            else "unchanged" if before_disk == after_disk else "changed"
        ),
        "target_dirty": None,
        "save_result": save_result,
        **({"save_warning": save_warning} if save_warning else {}),
    }

started = time.monotonic()
try:
    action = req.get("action") or "inspect"
    req_scope = str(req.get("scope") or "")
    raw_projs = desktop.project_list() if callable(desktop.project_list) else desktop.project_list
    open_projs = [str(p) for p in list(raw_projs or [])]
    cv = str(req.get("cellview") or "")
    proj_name, design_name = (cv.split(":", 1) + [""])[:2] if ":" in cv else ("", cv)
    want_ws = str(req.get("workspace") or "").strip()
    if not proj_name and want_ws.lower().endswith(".aedt"):
        proj_name = Path(want_ws).stem
    if not proj_name:
        sess_proj = str(req.get("session_project_name") or "").strip()
        if sess_proj:
            proj_name = sess_proj
    if proj_name and proj_name not in open_projs and action in {
        "inspect",
        "live_patch",
        "manifest",
        "rollback",
    }:
        raise RuntimeError(
            f"Project {proj_name!r} is not open in live AEDT (open projects: {open_projs}). "
            "To inspect completed copy_solve outputs, read the promoted artifact_root files "
            "(summary.json / sparams.json / .sNp) instead of eda.inspect, or open the project."
        )
    if not proj_name:
        proj_name = open_projs[0] if open_projs else ""
    designs = []
    if proj_name:
        with contextlib.suppress(Exception):
            raw_designs = (
                desktop.design_list(proj_name)
                if callable(desktop.design_list)
                else desktop.design_list
            )
            designs = [str(d) for d in list(raw_designs or [])]
    if (
        design_name
        and design_name == proj_name
        and design_name not in designs
        and req_scope in {"project", "branch"}
    ):
        design_name = ""
    is_project_scoped = bool(proj_name) and not design_name and req_scope in {"project", "branch"}
    if proj_name and not design_name and not is_project_scoped:
        design_name = designs[0] if designs else ""
    app = None
    attach_reason = None
    if proj_name and design_name:
        try:
            app = ansys.aedt.core.get_pyaedt_app(proj_name, design_name)
        except Exception as exc:
            attach_reason = f"Failed to attach PyAEDT to {proj_name}:{design_name}: {exc}"
            if action in {"inspect", "live_patch"}:
                raise RuntimeError(attach_reason) from exc
    elif is_project_scoped:
        attach_reason = (
            f"Project-scoped context for {proj_name!r}; "
            "use api.oproj / api.desktop / api.odesktop"
        )
    elif action in {"inspect", "live_patch"}:
        raise RuntimeError(
            f"Could not resolve open AEDT project/design "
            f"(open projects: {open_projs}, design_or_cellview: {cv!r})."
        )
    oproj = getattr(app, "oproject", None) if app is not None else None
    if oproj is None and proj_name:
        with contextlib.suppress(Exception):
            odesktop = desktop.odesktop
            if hasattr(odesktop, "GetProjects"):
                for cand in list(odesktop.GetProjects() or []):
                    with contextlib.suppress(Exception):
                        if str(cand.GetName()) == proj_name:
                            oproj = cand
                            break
            if oproj is None and hasattr(odesktop, "GetActiveProject"):
                active_p = odesktop.GetActiveProject()
                if active_p is not None and str(active_p.GetName()) == proj_name:
                    oproj = active_p
            if oproj is None and hasattr(odesktop, "SetActiveProject"):
                oproj = odesktop.SetActiveProject(proj_name)
    if action == "manifest":
        def _sweep_meta(sw):
            props = getattr(sw, "props", None)
            if not isinstance(props, dict):
                return {"name": str(getattr(sw, "name", "")), "enabled": None, "points": None}
            enabled = None
            spec_text = ""
            points = None
            inner = props.get("Properties") if isinstance(props.get("Properties"), dict) else None
            if inner is not None and "Enable" in inner:
                en = inner.get("Enable")
                en_str = str(en).strip().lower()
                enabled = en if isinstance(en, bool) else en_str in {"true", "1", "yes"}
            elif "Enabled" in props:
                en = props.get("Enabled")
                en_str = str(en).strip().lower()
                enabled = en if isinstance(en, bool) else en_str in {"true", "1", "yes"}
            sweeps_blk = props.get("Sweeps") if isinstance(props.get("Sweeps"), dict) else None
            if sweeps_blk is not None and sweeps_blk.get("Data") is not None:
                spec_text = str(sweeps_blk.get("Data") or "").strip()
            elif isinstance(props.get("Frequencies"), (list, tuple)):
                freqs = list(props.get("Frequencies") or [])
                points = len(freqs)
                if freqs:
                    spec_text = f"{freqs[0]} .. {freqs[-1]} ({points} pts)"
            elif props.get("RangeCount") is not None:
                with contextlib.suppress(Exception):
                    points = int(props.get("RangeCount"))
                spec_parts = (
                    props.get("RangeType"),
                    props.get("RangeStart"),
                    props.get("RangeEnd"),
                    props.get("RangeCount"),
                )
                spec_text = " ".join(str(x) for x in spec_parts if x is not None)
            if points is None and spec_text:
                toks = [t for t in spec_text.replace(";", " ").replace(",", " ").split() if t]
                if toks and toks[0].upper() in {"LINC", "DEC", "LOG"} and len(toks) >= 4:
                    with contextlib.suppress(Exception):
                        points = int(toks[3])
                elif toks and toks[0].upper() == "LIN" and len(toks) >= 4:
                    with contextlib.suppress(Exception):
                        def _to_hz(s):
                            pat = r"([+-]?\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)\\s*([A-Za-z]*)"
                            m = re.fullmatch(pat, str(s).strip())
                            if not m:
                                raise ValueError(s)
                            val = float(m.group(1))
                            unit = m.group(2).lower()
                            scales = {
                                "hz": 1.0,
                                "": 1.0,
                                "khz": 1e3,
                                "mhz": 1e6,
                                "ghz": 1e9,
                                "thz": 1e12,
                            }
                            return val * scales[unit]
                        f0, f1, step = _to_hz(toks[1]), _to_hz(toks[2]), _to_hz(toks[3])
                        if step > 0 and f1 >= f0:
                            points = int(round((f1 - f0) / step)) + 1
                elif toks and toks[0].upper() not in {"LINC", "LIN", "DEC", "LOG"}:
                    points = len(toks)
            item = {"name": str(getattr(sw, "name", "")), "enabled": enabled, "points": points}
            if spec_text:
                item["spec"] = spec_text[:120]
            return item

        proj_file = ""
        if app is not None:
            proj_file = str(getattr(app, "project_file", "") or "")
            if not proj_file and getattr(app, "project_path", None) and proj_name:
                proj_file = str(Path(app.project_path) / f"{proj_name}.aedt")
        setups_out = []
        if app is not None:
            with contextlib.suppress(Exception):
                for s in (getattr(app, "setups", None) or []):
                    sws = []
                    for sw in (getattr(s, "sweeps", None) or []):
                        with contextlib.suppress(Exception):
                            sws.append(_sweep_meta(sw))
                    setups_out.append({"name": str(getattr(s, "name", "")), "sweeps": sws})
        exc_out = []
        if app is not None:
            with contextlib.suppress(Exception):
                exc_out = [str(x) for x in list(getattr(app, "excitation_names", None) or [])[:40]]
        vars_out = {}
        if app is not None:
            with contextlib.suppress(Exception):
                vm = getattr(app, "variable_manager", None)
                if vm is not None:
                    vnames = list(
                        getattr(vm, "independent_variable_names", None)
                        or getattr(vm, "variable_names", None)
                        or []
                    )
                    for vname in vnames[:40]:
                        with contextlib.suppress(Exception):
                            vars_out[str(vname)] = str(vm[vname].expression)
        out = {
            "ok": True,
            "session": {"pid": pid, "port": port, "transport": transport, "version": ver},
            "design_manifest": {
                "open_projects": open_projs,
                "project": proj_name,
                "project_path": proj_file,
                "design": design_name,
                "cellview": f"{proj_name}:{design_name}" if proj_name and design_name else cv,
                "setups": setups_out,
                "excitation_names": exc_out,
                "variables": vars_out,
            },
            "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
        }
    else:
        source_design = design_name
        source_path = getattr(app, "project_file", None) if app is not None else None
        source_path = source_path or want_ws
        before_disk = disk_snapshot(source_path)
        branch_name = str(req.get("branch_name") or "").strip() or None
        if action == "live_patch" and branch_name:
            if app is None:
                raise RuntimeError("branch_name requires an attached source design")
            if not designs:
                raise RuntimeError("Cannot verify existing AEDT designs before branching")
            if branch_name in designs:
                raise RuntimeError(f"design_conflict: AEDT design {branch_name!r} already exists")
            mutation_started = True
            ok_dup = app.duplicate_design(branch_name, save_after_duplicate=False)
            if not ok_dup:
                raise RuntimeError(f"Failed to duplicate AEDT design as {branch_name!r}")
            design_name = branch_name
            app = ansys.aedt.core.get_pyaedt_app(proj_name, branch_name)
        api = _InspectApi(
            app=app, desktop=desktop, pyaedt=ansys.aedt.core, oproj=oproj, reason=attach_reason
        )
        src_cv = f"{proj_name}:{source_design}" if proj_name and source_design else cv
        ctx = {
            "workspace": req.get("workspace"),
            "workspace_or_project": req.get("workspace"),
            "project": proj_name,
            "design_or_cellview": "" if is_project_scoped else (design_name or cv),
            "cellview": f"{proj_name}:{design_name}" if proj_name and design_name else cv,
            "source_cellview": src_cv,
            "selection": req.get("selection") or [],
            "branch_items": req.get("branch_items") or [],
            "branch_item_unresolved": req.get("branch_item_unresolved"),
            "scope": req.get("scope"),
            "mode": action,
        }
        mutation_started = action == "live_patch"
        prog_res, stdout_text, stderr_text = _run_user_code(req["code"], api, ctx)
        val_res = None
        val_code = req.get("validate_code")
        if isinstance(val_code, str) and val_code.strip():
            val_res = execute_python(
                {"language": "python", "source": val_code},
                api,
                ctx,
                entrypoint="validate",
                max_output_bytes=1048576,
            )
            _val_failed = val_res is False or (
                isinstance(val_res, dict)
                and (
                    val_res.get("ok") is False
                    or str(val_res.get("status") or "").strip().lower()
                    in {"failed", "error", "invalid"}
                )
            )
            if _val_failed:
                raise RuntimeError(f"AEDT live validation failed: {val_res}")
        if action == "live_patch" and req.get("save_policy") == "auto_save":
            current_designs = []
            with contextlib.suppress(Exception):
                raw = (
                    desktop.design_list(proj_name)
                    if callable(desktop.design_list) else desktop.design_list
                )
                current_designs = [str(d) for d in list(raw or [])]
            if (
                branch_name or designs != [source_design]
                or current_designs != [source_design] or app is None
            ):
                save_warning = (
                    "AEDT save_project() saves the entire project, including the source design "
                    "and unsaved changes in other designs. Automatic saving is withheld for "
                    "branch_name, multiple designs, or unknown project save scope."
                )
            else:
                try:
                    saved = app.save_project()
                    save_result = "failed" if saved is False else "unknown"
                    saved_disk = disk_snapshot(source_path)
                    if (
                        saved is not False and before_disk is not None
                        and saved_disk is not None and saved_disk != before_disk
                    ):
                        save_result = "saved"
                except Exception as exc:
                    save_result = "failed"
                    save_warning = f"AEDT project save failed: {exc}"
        out = {
            "ok": True,
            "session": {"pid": pid, "port": port, "transport": transport, "version": ver},
            "project": proj_name,
            "design": design_name,
            "source_design": source_design,
            "branch_name": branch_name,
            "cellview": ctx["cellview"],
            "stdout": stdout_text,
            "stderr": stderr_text,
            "program_result": prog_res,
            "validation_result": val_res,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
        }
    if action == "live_patch":
        out.update(observations())
    open(res_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False))
except Exception as exc:
    if req.get("action") != "live_patch":
        raise
    out = {
        "ok": False,
        "error_code": "design_conflict" if "design_conflict:" in str(exc) else "execution_failed",
        "error_message": str(exc),
        "partial_mutation_possible": mutation_started,
        **observations(),
    }
    open(res_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False))
finally:
    with contextlib.suppress(Exception):
        desktop.release_desktop(close_projects=False, close_on_exit=False)
"""
        payload = {
            "version": version,
            "session_pid": session_coords["pid"],
            "session_port": session_coords["port"],
            "session_transport": session_coords.get("transport"),
            "session_project_name": session_coords.get("project_name"),
            **req_payload,
        }
        # Unidentified discovery stays one-shot: an active window may change.
        # Preserve existing subprocess monkeypatch seams used by integrations.
        if (
            session_coords["pid"] is not None
            and subprocess.run is _ORIGINAL_SUBPROCESS_RUN
            and subprocess.Popen is _ORIGINAL_SUBPROCESS_POPEN
        ):
            session = req_payload.get("session") or target.get("session") or {}
            key = (
                sys.executable,
                payload["session_pid"],
                payload["session_port"],
                version,
                env.get("DISPLAY"),
                payload["session_transport"],
                session_coords.get("session_id"),
                str(
                    req_payload.get(
                        "non_graphical", session.get("non_graphical", target.get("non_graphical"))
                    )
                ),
                str(req_payload.get("mode", session.get("mode", target.get("mode")))),
                inst_root,
                hashlib.sha256(json.dumps(env, sort_keys=True).encode()).hexdigest(),
            )
            with self._live_workers_lock:
                if self._live_workers is None:
                    self._live_workers = _AedtLiveWorkerPool(
                        float(os.environ.get("ANSYSEM_LIVE_WORKER_IDLE_TTL", "120"))
                    )
                pool = self._live_workers
            reply = pool.request(key, runner, env, payload, max(5, int(wait_sec)))
            if "error" in reply:
                message = reply["error"]
                if "ambiguous_session:" in message:
                    raise ExecutionError("ambiguous_session", message)
                raise RuntimeError(f"AEDT {req_payload.get('action', 'inspect')} failed: {message}")
            return self._live_result(reply["result"])
        with tempfile.TemporaryDirectory(prefix="aedt-live-") as tmpdir:
            tdir = Path(tmpdir)
            req_file = tdir / "req.json"
            res_file = tdir / "res.json"
            req_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-c", runner, str(req_file), str(res_file)],
                cwd=tempfile.gettempdir(),
                env=env,
                timeout=max(5, int(wait_sec)),
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0 or not res_file.is_file():
                err_tail = (proc.stderr or proc.stdout or "").strip()[-1500:]
                action_name = req_payload.get("action", "inspect")
                if "ambiguous_session:" in err_tail:
                    raise ExecutionError("ambiguous_session", err_tail)
                raise RuntimeError(f"AEDT {action_name} failed (rc={proc.returncode}): {err_tail}")
            result = json.loads(res_file.read_text(encoding="utf-8"))
            return self._live_result(result)

    @staticmethod
    def _live_result(result):
        if result.get("ok") is False:
            raise ExecutionError(
                result.get("error_code", "execution_failed"),
                result.get("error_message", "AEDT live patch failed"),
                evidence={
                    k: v
                    for k, v in result.items()
                    if k not in {"ok", "error_code", "error_message"}
                },
            )
        return result

    # --- Docs root resolution helper ---

    @staticmethod
    def _resolve_docs_root(
        target: Mapping[str, Any], payload: Mapping[str, Any]
    ) -> tuple[Path | None, str | None]:
        explicit_root = payload.get("docs_root") or target.get("docs_root")
        eda_version = (
            payload.get("eda_version")
            or payload.get("version")
            or target.get("eda_version")
            or target.get("version")
        )
        version_str = str(eda_version) if eda_version else None
        if explicit_root:
            return (Path(str(explicit_root)).expanduser().resolve(), version_str)
        configured = os.environ.get("ANSYSEM_DOC_ROOT")
        if configured:
            return (Path(configured).expanduser().resolve(), version_str)
        selector = payload.get("instance") or target.get("instance") or version_str
        try:
            installation = select_installation(str(selector) if selector else None)
        except Exception:
            return (None, version_str)
        version_str = version_str or installation.version
        discovered = installation.docs_root or discover_docs_root(installation.root)
        if not discovered:
            return (None, version_str)
        return (Path(discovered).expanduser().resolve(), version_str)

    # --- 13 Canonical Operations ---

    def op_bridge_info(self, request: RequestV2) -> dict[str, Any]:
        from importlib import metadata

        try:
            dist = metadata.distribution("pyaedt")
            ready = dist.locate_file("ansys/aedt/core/__init__.py").is_file()
            version = dist.version
        except metadata.PackageNotFoundError:
            ready, version = False, None
        target = self._hydrate_target(request.target)
        installs = discover_installations()
        eda_versions = sorted({inst.version for inst in installs if inst.version})

        # Discover live sessions fast from recent context refs without importing PyAEDT.
        seen_sessions: dict[tuple[int | None, int | None], dict[str, Any]] = {}
        for ref in list_context_refs(limit=50):
            sess = ref.get("session") if isinstance(ref.get("session"), dict) else {}
            pid = sess.get("pid")
            port = sess.get("port")
            if pid and _pid_is_alive(int(pid)):
                key = (int(pid), int(port) if port is not None else None)
                if key not in seen_sessions:
                    seen_sessions[key] = {
                        "pid": int(pid),
                        "port": int(port) if port is not None else None,
                        "display": sess.get("display"),
                        "session_id": sess.get("session_id"),
                        "eda": ref.get("eda"),
                        "eda_version": ref.get("eda_version"),
                        "workspace_or_project": ref.get("workspace_or_project"),
                        "design_or_cellview": ref.get("design_or_cellview"),
                    }
        sessions = list(seen_sessions.values())

        manifest: dict[str, Any] | None = None
        if bool(request.payload.get("include_manifest")):
            ws, cv = self._extract_workspace_and_cellview(target, request.payload)
            coords = self._extract_session_coords(target, request.payload)
            cache_key = (
                f"{coords.get('display') or ''}|{coords.get('pid') or ''}|"
                f"{coords.get('port') or ''}|{ws or ''}|{coords.get('project_name') or ''}|{cv}"
            )
            manifest = self._read_manifest_cache(cache_key)
            if manifest is None:
                try:
                    raw = self._aedt_live_subprocess(
                        target=target,
                        req_payload={
                            "action": "manifest",
                            "workspace": ws,
                            "cellview": cv,
                            "scope": target.get("scope"),
                        },
                        wait_sec=min(int(request.timeout_seconds or 30), 30),
                    )
                    if isinstance(raw, dict) and raw.get("ok"):
                        candidate = raw.get("design_manifest")
                        if isinstance(candidate, dict):
                            manifest = candidate
                            self._write_manifest_cache(cache_key, manifest)
                        live_sess = raw.get("session")
                        if isinstance(live_sess, dict) and live_sess.get("pid"):
                            lkey = (int(live_sess["pid"]), live_sess.get("port"))
                            if lkey not in seen_sessions:
                                sessions.insert(
                                    0,
                                    {
                                        "pid": int(live_sess["pid"]),
                                        "port": live_sess.get("port"),
                                        "display": coords.get("display")
                                        or os.environ.get("DISPLAY"),
                                        "eda_version": live_sess.get("version"),
                                        "workspace_or_project": (manifest or {}).get(
                                            "project_path"
                                        ),
                                        "design_or_cellview": (manifest or {}).get("design"),
                                    },
                                )
                except Exception:
                    manifest = None

        data: dict[str, Any] = {
            "bridge": BRIDGE_NAME,
            "pyaedt": {
                "available": ready,
                "version": version,
                "python": sys.executable,
                "hint": None
                if ready
                else "Run pipx inject ansysem-agent-bridge pyaedt==1.4.0 and reconnect "
                "with --remote-python pointing to the pipx venv Python.",
            },
            "bridge_version": __version__,
            "eda": "ansysem",
            "eda_versions": eda_versions,
            "hostname": socket.gethostname(),
            "sessions": sessions,
            "capabilities": {
                "operations": sorted(CANONICAL_OPS),
                "runtimes": sorted(BACKENDS),
                "live_patch_rollback": [],
                "copy_solve_detached": True,
            },
            "prompt_hint": (
                "Ansys Electronics Desktop bridge (HFSS, HFSS 3D Layout, PyAEDT, PyEDB). "
                "Default eda.run(mode='live') edits the active AEDT project directly "
                "with optional branch_name isolation; programmatic rollback is retired. "
                "save_policy defaults to user_approval; agent_decided also never auto-saves. "
                "auto_save requires a confirmed single-design project without branching, "
                "because AEDT saves the entire project. Read source_disk_state, target_dirty "
                "(unknown/null), and save_result independently. Running cancellation returns "
                "cancellation_requested until the worker confirms stopping. "
                "Use mode='background' for zero-copy in-place solves or "
                "mode='copy_solve' for bounded isolated copies. "
                "Use context['helpers'].configure_discrete_sweep(...) and "
                "solve_and_extract_sparams(...); read summary.json/sparams.json from artifact_root."
            ),
        }
        if manifest is not None:
            data["manifest"] = manifest
        return data

    def op_context_list(self, request: RequestV2) -> dict[str, Any]:
        limit = int(request.payload.get("limit") or 20)
        refs = list_context_refs(limit=limit)
        summaries = [
            {
                "id": ref.get("id"),
                "uri": ref.get("uri"),
                "label": ref.get("label"),
                "markdown": ref.get("markdown"),
                "eda": ref.get("eda"),
                "eda_version": ref.get("eda_version"),
                "hostname": ref.get("hostname"),
                "captured_at": ref.get("captured_at"),
                "scope": ref.get("scope"),
                "workspace_or_project": ref.get("workspace_or_project"),
                "design_or_cellview": ref.get("design_or_cellview"),
                "editor": ref.get("editor"),
                "session": ref.get("session"),
                "selection_count": len(ref.get("selection") or []),
                "branch_items_count": len(ref.get("branch_items") or []),
            }
            for ref in refs
        ]
        latest_id = summaries[0]["id"] if summaries else None
        return {"contexts": summaries, "latest_id": latest_id}

    def op_context_get(self, request: RequestV2) -> dict[str, Any]:
        raw_ids = request.payload.get("ids")
        if raw_ids is None and request.payload.get("id") is not None:
            raw_ids = [request.payload["id"]]
        if not isinstance(raw_ids, list):
            raise ValueError("context.get requires payload.ids list")
        found: dict[str, Any] = {}
        missing: list[str] = []
        for raw in raw_ids:
            text = str(raw or "").strip()
            cid = normalize_context_id(text)
            if cid is None:
                missing.append(text)
                continue
            record = load_context_ref(cid)
            if record is None:
                missing.append(cid)
            else:
                found[cid] = record
        return {"contexts": found, "missing": missing}

    def op_docs_status(self, request: RequestV2) -> dict[str, Any]:
        root, version = self._resolve_docs_root(request.target, request.payload)
        if root is None:
            return {
                "ready": False,
                "eda_version": version,
                "doc_count": 0,
                "docs_root": None,
                "building": False,
            }
        st = docs_status(root)
        doc_count = 0
        building = False
        md_root = Path(st["markdown_root"])
        if st["status"] == "ready" and md_root.is_dir():
            doc_count = sum(1 for _ in md_root.rglob("*.md"))
        partition = hashlib.sha256(f"{root}\0{version or 'unknown'}".encode()).hexdigest()[:24]
        cache = agent_home(ensure=False) / "docs" / partition
        pid_file = cache / "builder.pid"
        if pid_file.is_file():
            with suppress(OSError, ValueError):
                building = _pid_is_alive(int(pid_file.read_text(encoding="utf-8").strip()))
        current_file = cache / "current.json"
        if current_file.is_file():
            with suppress(OSError, ValueError):
                state = json.loads(current_file.read_text(encoding="utf-8"))
                doc_count = max(doc_count, int(state.get("document_count") or 0))
                if not state.get("build_complete", True):
                    building = True
        return {
            "ready": st["status"] == "ready",
            "eda_version": version,
            "doc_count": doc_count,
            "docs_root": str(root),
            "building": building,
        }

    def op_docs_query(self, request: RequestV2) -> dict[str, Any]:
        query = str(request.payload.get("query") or "").strip()
        if not query:
            raise ValueError("docs.query requires payload.query")
        limit = int(request.payload.get("limit") or 6)
        root, version = self._resolve_docs_root(request.target, request.payload)
        if root is None:
            return {"hits": []}
        res = query_docs(
            root,
            query,
            module=request.payload.get("module"),
            refresh=bool(request.payload.get("refresh", False)),
            limit=limit,
            version=version,
        )
        hits = []
        for item in res.get("results") or []:
            hit = dict(item)
            if "path" not in hit and item.get("source_ref"):
                hit["path"] = item["source_ref"]
            hits.append(hit)
        return {"hits": hits}

    def op_docs_get(self, request: RequestV2) -> dict[str, Any]:
        doc_path = str(
            request.payload.get("path") or request.payload.get("source_ref") or ""
        ).strip()
        if not doc_path:
            raise ValueError("docs.get requires payload.path")
        root, version = self._resolve_docs_root(request.target, request.payload)
        if root is None:
            raise ValueError("No AnsysEM documentation root is configured")
        res = get_doc(
            root,
            doc_path,
            focus=request.payload.get("focus"),
            max_chars=int(request.payload.get("max_chars") or 4000),
            version=version,
        )
        return {
            "path": res["source_ref"],
            "content": res["excerpt"],
            "truncated": bool(res["truncated"]),
        }

    def op_docs_symbol(self, request: RequestV2) -> dict[str, Any]:
        from .sdk_docs import describe

        query = str(request.payload.get("query") or "").strip()
        if not query:
            raise ValueError("docs.symbol requires payload.query")
        res = describe(
            query,
            sdk=str(request.payload.get("sdk") or "all"),
            limit=int(request.payload.get("limit") or 6),
        )
        return {"symbols": list(res.get("results") or [])}

    def op_eda_inspect(self, request: RequestV2) -> dict[str, Any]:
        code = str(request.payload.get("code") or "")
        if not code.strip():
            raise ValueError("eda.inspect requires payload.code")
        target = self._hydrate_target(request.target)
        ws, cv = self._extract_workspace_and_cellview(target, request.payload)
        wait_sec = int(request.payload.get("timeout_seconds") or request.timeout_seconds or 60)
        out = self._aedt_live_subprocess(
            target=target,
            req_payload={
                "action": "inspect",
                "workspace": ws,
                "cellview": cv,
                "selection": target.get("selection") or [],
                "branch_items": target.get("branch_items") or [],
                "branch_item_unresolved": target.get("branch_item_unresolved"),
                "scope": target.get("scope"),
                "code": code,
            },
            wait_sec=wait_sec,
        )
        data: dict[str, Any] = {
            "stdout": str(out.get("stdout") or ""),
            "stderr": str(out.get("stderr") or ""),
            "result": out.get("program_result"),
        }
        if out.get("artifacts"):
            data["artifacts"] = out["artifacts"]
        return data

    def op_eda_live_patch(self, request: RequestV2) -> dict[str, Any]:
        code = str(request.payload.get("code") or "")
        if not code.strip():
            raise ValueError("eda.live_patch requires payload.code")
        target = self._hydrate_target(request.target)
        ws, cv = self._extract_workspace_and_cellview(target, request.payload)
        branch_name = str(request.payload.get("branch_name") or "").strip() or None
        save_policy = request.payload.get("save_policy", "user_approval")
        if save_policy not in {"user_approval", "agent_decided", "auto_save"}:
            raise ValueError("Unsupported save_policy")
        validate_code = request.payload.get("validate_code")
        patch_id = str(request.payload.get("patch_id") or f"patch_{uuid.uuid4().hex[:10]}")
        wait_sec = int(request.payload.get("timeout_seconds") or request.timeout_seconds or 60)
        out = self._aedt_live_subprocess(
            target=target,
            req_payload={
                "action": "live_patch",
                "save_policy": save_policy,
                "workspace": ws,
                "cellview": cv,
                "branch_name": branch_name,
                "selection": target.get("selection") or [],
                "branch_items": target.get("branch_items") or [],
                "branch_item_unresolved": target.get("branch_item_unresolved"),
                "scope": target.get("scope"),
                "code": code,
                "validate_code": validate_code,
            },
            wait_sec=wait_sec,
        )
        rb_mode = "unsupported"
        rb_scope = "none"
        rb_warning = "Programmatic rollback is retired; use native AEDT Undo or explicit isolation."
        coords = self._extract_session_coords(target, request.payload)
        live_sess = out.get("session") if isinstance(out.get("session"), dict) else {}
        patches = self._load_patches()
        patches[patch_id] = {
            "project": out.get("project") or "",
            "design": out.get("design") or "",
            "source_design": out.get("source_design") or "",
            "branch_name": out.get("branch_name"),
            "cellview": out.get("cellview") or cv,
            "rollback_mode": rb_mode,
            "rollback_scope": rb_scope,
            "session": {
                "pid": live_sess.get("pid") or coords.get("pid"),
                "port": live_sess.get("port") or coords.get("port"),
                "display": coords.get("display"),
                **(
                    {"project_name": out.get("project") or coords.get("project_name")}
                    if (out.get("project") or coords.get("project_name"))
                    else {}
                ),
            },
            "eda_version": live_sess.get("version") or target.get("eda_version"),
        }
        self._save_patches(patches)
        self._invalidate_manifest_cache()
        data: dict[str, Any] = {
            "patch_id": patch_id,
            "rollback_mode": rb_mode,
            "rollback_scope": rb_scope,
            "stdout": str(out.get("stdout") or ""),
            "result": out.get("program_result"),
        }
        data.update(
            {
                "save_policy": save_policy,
                "source_disk_state": out.get("source_disk_state", "unknown"),
                "target_dirty": None,
                "save_result": out.get("save_result", "unknown"),
            }
        )
        if out.get("save_warning"):
            data["save_warning"] = out["save_warning"]
        if rb_warning:
            data["rollback_warning"] = rb_warning
        if branch_name:
            data["branch_name"] = branch_name
        return data

    def op_eda_rollback(self, request: RequestV2) -> dict[str, Any]:
        raise ExecutionError(
            "unsupported_operation",
            "In-place programmatic rollback has been retired; "
            "use native AEDT Undo or explicit branch_name / copy_solve isolation.",
        )

    def execute_copy_solve_sync(
        self,
        request: RequestV2,
        *,
        admission: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run isolated copy_solve (called inside the detached worker process)."""
        code = str(request.payload.get("code") or "")
        if not code.strip():
            raise ValueError("eda.copy_solve requires payload.code")
        target = self._hydrate_target(request.target)
        ws, cv = self._extract_workspace_and_cellview(target, request.payload)
        if not ws:
            raise ValueError("eda.copy_solve requires target.workspace_or_project (.aedt or .aedb)")
        source = Path(ws).expanduser().resolve()
        want_version = target.get("eda_version") or target.get("version")
        inst = select_installation(str(want_version) if want_version else None)
        version = str(inst.version or want_version or "2026.1")
        patch_id = str(request.payload.get("patch_id") or f"patch_{uuid.uuid4().hex[:10]}")
        isolate_copy = bool(request.payload.get("isolate_copy", True))
        stage_dir = request.payload.get("stage_dir")
        requested_design = cv.split(":", 1)[-1] if ":" in cv else (cv or None)
        runtime_name, exec_mode, resource_kind, design_name = detect_copy_solve_runtime(
            source,
            requested_design=requested_design,
            target=target,
            explicit_runtime=request.payload.get("runtime"),
        )
        selectors: dict[str, Any] = {"version": version}
        if resource_kind != "edb-database" and design_name:
            selectors["design"] = design_name

        validate_code = request.payload.get("validate_code")
        val_program = (
            {"language": "python", "source": str(validate_code)}
            if isinstance(validate_code, str) and validate_code.strip()
            else None
        )
        limits = {
            "timeout_seconds": max(
                30,
                min(86400, int(request.payload.get("max_runtime_seconds") or 3600)),
            ),
            "stall_timeout_seconds": (
                900
                if request.payload.get("stall_timeout_seconds") is None
                else max(0, min(86400, int(request.payload["stall_timeout_seconds"])))
            ),
            "max_output_bytes": 1048576,
        }

        if not isolate_copy:
            artifact_output = (
                Path(str(stage_dir)).expanduser().resolve()
                if stage_dir
                else agent_home(ensure=True) / "runs" / patch_id / "artifacts"
            )
            plan = {
                "schema_version": "eda.native-program/v1",
                "runtime": runtime_name,
                "mode": exec_mode,
                "effect": "mutate",
                "program": {"language": "python", "source": code},
                "scope": {
                    "resource_kind": resource_kind,
                    "selectors": selectors,
                    "read_paths": [str(source)],
                    "write_paths": [str(artifact_output)],
                    "artifacts": ["summary.json"],
                },
                "transaction": {
                    "strategy": "in_place",
                    "source_fingerprints": {},
                    "fresh_reopen": False,
                    "promotion": "none",
                },
                "validation": {
                    "program": val_program,
                    "required_artifacts": ["summary.json"],
                },
                "limits": limits,
            }
            result = execute_native_program(
                plan,
                redact_paths=False,
                admission=admission,
            )
            promoted_art = str(result.get("artifact_root") or artifact_output)
            return {
                "patch_id": patch_id,
                "in_place": True,
                "runtime": runtime_name,
                "workspace": str(source),
                "output_workspace": str(source),
                "artifact_root": promoted_art,
                "program_result": result.get("program_result"),
                "validation_result": result.get("validation_result"),
                "metrics": (result.get("validation_result") or {}).get("metrics")
                or (result.get("program_result") or {}).get("metrics"),
                "artifacts": [promoted_art],
            }

        # Explicit opt-in isolated copy: keep copies in bounded managed scratch dir (max 3),
        # never littering *_patch_* copies beside the user's project unless stage_dir is set.
        suffix = ".aedb" if resource_kind == "edb-database" else ".aedt"
        if stage_dir:
            out_parent = Path(str(stage_dir)).expanduser().resolve()
            out_parent.mkdir(parents=True, exist_ok=True)
            output_path = out_parent / f"{source.stem}_{patch_id}{suffix}"
            artifact_output = out_parent / f"{source.stem}_{patch_id}_artifacts"
            stage_root_arg = str(out_parent / f".native-{patch_id}")
        else:
            iso_root = agent_home(ensure=True) / "isolated_runs"
            iso_root.mkdir(parents=True, exist_ok=True)
            _prune_oldest_dirs(iso_root, keep=2)
            run_bucket = iso_root / patch_id
            run_bucket.mkdir(parents=True, exist_ok=True)
            output_path = run_bucket / f"{source.stem}{suffix}"
            artifact_output = run_bucket / "artifacts"
            stage_root_arg = str(run_bucket / ".stage")
        plan = {
            "schema_version": "eda.native-program/v1",
            "runtime": runtime_name,
            "mode": exec_mode,
            "effect": "mutate",
            "program": {"language": "python", "source": code},
            "scope": {
                "resource_kind": resource_kind,
                "selectors": selectors,
                "read_paths": [str(source)],
                "write_paths": [str(output_path), str(artifact_output)],
                "artifacts": ["summary.json"],
            },
            "transaction": {
                "strategy": "adapter_staging",
                "source_fingerprints": {},
                "fresh_reopen": bool(val_program is not None),
                "promotion": "direct",
            },
            "validation": {
                "program": val_program,
                "required_artifacts": ["summary.json"],
            },
            "limits": limits,
        }
        result = execute_native_program(
            plan,
            redact_paths=False,
            admission=admission,
            stage_root=stage_root_arg,
        )
        promoted_art = str(result.get("artifact_root") or artifact_output)
        return {
            "patch_id": patch_id,
            "in_place": False,
            "runtime": runtime_name,
            "workspace": str(output_path),
            "output_workspace": str(output_path),
            "artifact_root": promoted_art,
            "program_result": result.get("program_result"),
            "validation_result": result.get("validation_result"),
            "metrics": (result.get("validation_result") or {}).get("metrics")
            or (result.get("program_result") or {}).get("metrics"),
            "artifacts": [str(output_path), promoted_art],
        }


class DurableAnsysService:
    """Protocol v2 request router and detached copy_solve job supervisor."""

    def __init__(
        self,
        jobs_path: str | Path | None = None,
        ledger_path: str | Path | None = None,
        *,
        profile_id: str | None = None,
    ):
        self.jobs_path = Path(jobs_path or default_jobs_path()).resolve()
        self.ledger_path = Path(ledger_path or default_ledger_path()).resolve()
        self.profile_id = profile_id
        self.store = V2JobStore(self.jobs_path)
        self.adapter = AnsysBridgeAdapter()
        self.spawn = _spawn_detached_worker

    def close(self) -> None:
        self.adapter.close()
        self.store.close()

    def _worker_command(self, request: RequestV2, job_id: str) -> list[str]:
        command = [sys.executable, "-m", "ansysem_agent_bridge.cli"]
        profile = request.target.get("profile") or self.profile_id
        if profile:
            command.extend(["--profile", str(profile)])
        return command + [
            "runtime",
            "worker",
            "--jobs",
            str(self.jobs_path),
            "--ledger",
            str(self.ledger_path),
            "--job-id",
            job_id,
        ]

    @staticmethod
    def should_detach(request: RequestV2) -> bool:
        return request.operation == "eda.copy_solve"

    @staticmethod
    def copy_solve_resource_key(request: RequestV2, patch_id: str) -> str:
        ws = (
            request.payload.get("workspace_or_project")
            or request.payload.get("workspace")
            or request.target.get("workspace_or_project")
            or request.target.get("workspace")
            or request.target.get("project")
            or "unresolved"
        )
        canonical = (
            os.path.normcase(str(Path(str(ws)).expanduser().resolve()))
            if ws != "unresolved"
            else "unresolved"
        )
        return f"ansysem:copy_solve:{canonical}:{patch_id}"

    def _op_job_status(self, request: RequestV2) -> dict[str, Any]:
        job_id = str(request.payload.get("job_id") or "").strip()
        if not job_id:
            raise ValueError("job.status requires payload.job_id")
        self.store.recover_orphans(job_id)
        job = self.store.get(job_id)
        latest_progress = self.store.latest_progress(job_id)
        elapsed_seconds: float | None = None
        try:
            started_dt = datetime.fromisoformat(str(job["created_at"]).replace("Z", "+00:00"))
            end_dt = (
                datetime.fromisoformat(str(job["updated_at"]).replace("Z", "+00:00"))
                if job["status"] in {"completed", "failed", "cancelled"}
                else datetime.now(timezone.utc)
            )
            elapsed_seconds = round(max(0.0, (end_dt - started_dt).total_seconds()), 1)
        except Exception:
            elapsed_seconds = None
        stage = (latest_progress or {}).get("phase") or job["status"]
        percent = (latest_progress or {}).get("percent")
        public_status = (
            "cancellation_requested"
            if job["status"] == "running" and self.store.cancellation_requested(job_id)
            else job["status"]
        )
        data: dict[str, Any] = {
            "job_id": job["job_id"],
            "status": public_status,
            "progress": latest_progress,
            "percent": percent,
            "stage": stage,
            "elapsed_seconds": elapsed_seconds,
        }
        if job.get("result") is not None:
            data["result"] = job["result"]
            if isinstance(job["result"], dict) and job["result"].get("artifacts"):
                data["artifacts"] = job["result"]["artifacts"]
        if job.get("error") is not None:
            data["error"] = job["error"]
        return data

    def _op_job_cancel(self, request: RequestV2) -> dict[str, Any]:
        job_id = str(request.payload.get("job_id") or "").strip()
        if not job_id:
            raise ValueError("job.cancel requires payload.job_id")
        reason = str(request.payload.get("reason") or "Cancelled by user")
        job = self.store.cancel(job_id, reason)
        return {
            "job_id": job["job_id"],
            "status": job["status"],
            "cancelled": job["cancelled"],
            "cancellation_requested": job["cancellation_requested"],
        }

    def _submit_copy_solve(self, request: RequestV2, started: float) -> ResponseV2:
        target = self.adapter._hydrate_target(request.target)
        patch_id = str(request.payload.get("patch_id") or f"patch_{uuid.uuid4().hex[:10]}")
        isolate_copy = bool(request.payload.get("isolate_copy", True))
        if request.payload.get("stage_dir"):
            stage_dir = str(Path(str(request.payload["stage_dir"])).expanduser().resolve())
        elif not isolate_copy:
            stage_dir = str(agent_home(ensure=True) / "runs" / patch_id)
        else:
            stage_dir = str(agent_home(ensure=True) / "isolated_runs" / patch_id)
        enriched = RequestV2(
            operation=request.operation,
            target=target,
            payload=request.payload,
            request_id=request.request_id,
            timeout_seconds=request.timeout_seconds,
            idempotency_key=request.idempotency_key,
            created_at=request.created_at,
        )
        job = self.store.submit(enriched, patch_id=patch_id, stage_dir=stage_dir)
        spawned = any(
            ev["detail"].get("event") == "worker.spawned" for ev in self.store.events(job["job_id"])
        )
        if job["status"] == "queued" and not spawned:
            self.spawn(
                self._worker_command(enriched, job["job_id"]),
                job_id=job["job_id"],
                log_path=self.jobs_path.parent / "job-logs" / f"{job['job_id']}.log",
                store=self.store,
            )
            job = self.store.get(job["job_id"])
        elapsed_ms = int(round((time.monotonic() - started) * 1000))
        if job["status"] in {"queued", "running"}:
            return ResponseV2(
                request_id=request.request_id,
                ok=True,
                status="accepted",
                job_id=job["job_id"],
                data={
                    "patch_id": job["patch_id"],
                    "job_id": job["job_id"],
                    "in_place": not isolate_copy,
                    "stage_dir": job["stage_dir"],
                },
                error=None,
                duration_ms=elapsed_ms,
            )
        ok = job["status"] == "completed"
        return ResponseV2(
            request_id=request.request_id,
            ok=ok,
            status=job["status"],
            job_id=job["job_id"],
            data=job["result"] if isinstance(job.get("result"), dict) else {},
            error=job.get("error"),
            duration_ms=elapsed_ms,
        )

    def handle(self, request: RequestV2) -> ResponseV2:
        started = time.monotonic()
        live_claimed = False
        try:
            op = request.operation
            if op not in CANONICAL_OPS:
                raise ValueError(f"Unsupported Protocol v2 operation: {op!r}")
            if op == "eda.copy_solve":
                return self._submit_copy_solve(request, started)
            if op == "eda.live_patch" and request.idempotency_key:
                cached = self.store.claim_live_patch(request)
                if cached is not None:
                    return cached
                live_claimed = True
            dispatch_map = {
                "bridge.info": self.adapter.op_bridge_info,
                "context.list": self.adapter.op_context_list,
                "context.get": self.adapter.op_context_get,
                "docs.status": self.adapter.op_docs_status,
                "docs.query": self.adapter.op_docs_query,
                "docs.get": self.adapter.op_docs_get,
                "docs.symbol": self.adapter.op_docs_symbol,
                "job.status": self._op_job_status,
                "job.cancel": self._op_job_cancel,
                "eda.inspect": self.adapter.op_eda_inspect,
                "eda.live_patch": self.adapter.op_eda_live_patch,
                "eda.rollback": self.adapter.op_eda_rollback,
            }
            data = dispatch_map[op](request)
            elapsed_ms = int(round((time.monotonic() - started) * 1000))
            response = ResponseV2(
                request_id=request.request_id,
                ok=True,
                status="completed",
                job_id=None,
                data=data,
                error=None,
                duration_ms=elapsed_ms,
            )
        except Exception as exc:
            elapsed_ms = int(round((time.monotonic() - started) * 1000))
            response = ResponseV2(
                request_id=request.request_id,
                ok=False,
                status="failed",
                job_id=None,
                data={},
                error=_error_object(exc),
                duration_ms=elapsed_ms,
            )
        if live_claimed:
            self.store.finish_live_patch(request, response)
        return response


def serve_json_lines_v2(
    input_stream: TextIO,
    output_stream: TextIO,
    service: DurableAnsysService,
) -> None:
    for line in input_stream:
        if not line.strip():
            continue
        data: dict[str, Any] = {}
        try:
            loaded = json.loads(line)
            if not isinstance(loaded, dict):
                raise ValueError("Runtime frame must be a JSON object")
            data = loaded
            if data.get("protocol") == HANDSHAKE_PROTOCOL:
                if data.get("version") != PROTOCOL_VERSION and PROTOCOL_VERSION not in (
                    data.get("versions") or []
                ):
                    raise ValueError(f"Unsupported handshake version: {data.get('version')!r}")
                response_dict: dict[str, Any] = handshake_response()
            else:
                req = RequestV2.from_dict(data)
                response_dict = service.handle(req).to_dict()
        except Exception as exc:
            response_dict = ResponseV2(
                request_id=str(data.get("request_id") or f"req_{uuid.uuid4().hex[:12]}"),
                ok=False,
                status="failed",
                job_id=None,
                data={},
                error=_error_object(exc),
                duration_ms=0,
            ).to_dict()
        output_stream.write(
            json.dumps(response_dict, ensure_ascii=False, separators=(",", ":")) + "\n"
        )
        output_stream.flush()


def serve(
    jobs_path: str | Path,
    ledger_path: str | Path,
    input_stream: TextIO,
    output_stream: TextIO,
    *,
    profile_id: str | None = None,
) -> None:
    """Serve Protocol v2 JSON-lines over stdio, upgrading configured add-ins first."""
    resolved_jobs = Path(jobs_path).expanduser().resolve()
    resolved_ledger = Path(ledger_path).expanduser().resolve()
    _avoid_home_cwd_for_pyaedt()
    from .context_addin import reconcile_configured

    try:
        reconcile_configured(profile_id)
    except (OSError, RuntimeError, ValueError, ImportError) as exc:
        print(f"Context Add-in needs repair: {exc}", file=sys.stderr)
    service = DurableAnsysService(resolved_jobs, resolved_ledger, profile_id=profile_id)
    try:
        serve_json_lines_v2(input_stream, output_stream, service)
    finally:
        service.close()


def run_worker(jobs_path: str | Path, ledger_path: str | Path, job_id: str) -> ResponseV2:
    """Execute one queued detached copy_solve job and write its terminal status."""
    del ledger_path
    resolved_jobs = Path(jobs_path).expanduser().resolve()
    _avoid_home_cwd_for_pyaedt()
    started = time.monotonic()
    store = V2JobStore(resolved_jobs)
    job = store.get(job_id)
    if job["status"] != "queued":
        raise ValueError(f"Job {job_id} is not runnable from status {job['status']}")
    store.transition(job_id, "running", detail={"event": "worker.started", "pid": os.getpid()})
    request = store.request(job_id)
    adapter = AnsysBridgeAdapter()

    lease_db = _leases_db_path()
    leases_store = LeaseStore(lease_db)
    resource_key = DurableAnsysService.copy_solve_resource_key(request, job["patch_id"])
    lease = leases_store.acquire(resource_key, job_id)
    stop_hb = threading.Event()

    def _renew_loop() -> None:
        while not stop_hb.wait(20.0):
            with suppress(Exception):
                leases_store.renew(lease, ttl_seconds=90)

    hb = threading.Thread(target=_renew_loop, daemon=True)
    hb.start()
    admission = {"store": str(lease_db), "leases": [lease.__dict__]}

    try:
        with (
            cancellation_scope(lambda: store.cancellation_requested(job_id)),
            progress_scope(
                lambda info: store.record_event(
                    job_id, {"event": "job.progress", "progress": dict(info)}
                )
            ),
        ):
            result_data = adapter.execute_copy_solve_sync(request, admission=admission)
        elapsed_ms = int(round((time.monotonic() - started) * 1000))
        store.transition(
            job_id,
            "completed",
            detail={"event": "job.completed"},
            result=result_data,
        )
        return ResponseV2(
            request_id=request.request_id,
            ok=True,
            status="completed",
            job_id=job_id,
            data=result_data,
            error=None,
            duration_ms=elapsed_ms,
        )
    except Exception as exc:
        elapsed_ms = int(round((time.monotonic() - started) * 1000))
        facts = error_facts(exc)
        cancelled = facts.get("code") == "cancelled" or (
            not facts.get("execution_uncertain") and store.cancellation_requested(job_id)
        )
        err_obj = _error_object(exc)
        terminal = "cancelled" if cancelled else "failed"
        store.transition(
            job_id,
            terminal,
            detail={"event": f"job.{terminal}", "error": err_obj},
            error=None if cancelled else err_obj,
        )
        return ResponseV2(
            request_id=request.request_id,
            ok=False,
            status=terminal,
            job_id=job_id,
            data={},
            error=None if cancelled else err_obj,
            duration_ms=elapsed_ms,
        )
    finally:
        stop_hb.set()
        with suppress(Exception):
            hb.join(timeout=1.0)
        with suppress(Exception):
            leases_store.release(lease)
        with suppress(Exception):
            leases_store.connection.close()
        store.close()
