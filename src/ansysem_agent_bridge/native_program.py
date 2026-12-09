"""One official-program execution path for live AEDT, owned AEDT and offline EDB."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from eda_bridge_runtime import validate_native_program
from eda_bridge_runtime.admission import assert_admission
from eda_bridge_runtime.cancellation import emit_progress
from eda_bridge_runtime.errors import ExecutionError
from eda_bridge_runtime.process_execution import run_owned_process
from eda_bridge_runtime.promotion import promote_paths
from eda_bridge_runtime.python_execution import execute_python
from eda_bridge_runtime.retention import retain_stage

from .config import agent_home
from .docs_ingest import _pid_is_alive
from .helpers import AnsysCopySolveHelpers
from .native_backends import backend_for
from .project_bundle import bundle_content_sha256, commit_staged_project_bundle, copy_project_bundle


def _rewrite_stage_paths(obj: Any, replacements: Sequence[tuple[str, str]]) -> Any:
    """Recursively replace temporary staging paths with promoted final paths in JSON values."""
    if not replacements:
        return obj
    if isinstance(obj, str):
        updated = obj
        for src, dst in replacements:
            if src and dst and src in updated:
                updated = updated.replace(src, dst)
        return updated
    if isinstance(obj, list):
        return [_rewrite_stage_paths(item, replacements) for item in obj]
    if isinstance(obj, dict):
        return {k: _rewrite_stage_paths(v, replacements) for k, v in obj.items()}
    return obj


def _record_session_pid(session_pids_file: Path, pid: int | None, project: Path) -> None:
    if pid is None or int(pid) <= 1:
        return
    pids: list[int] = []
    if session_pids_file.is_file():
        with suppress(OSError, ValueError):
            existing = json.loads(session_pids_file.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                if isinstance(existing.get("pids"), list):
                    pids.extend(int(item) for item in existing["pids"] if isinstance(item, int))
                elif isinstance(existing.get("odesktop_pid"), int):
                    pids.append(int(existing["odesktop_pid"]))
    if int(pid) not in pids:
        pids.append(int(pid))
    payload = {"odesktop_pid": int(pid), "pids": pids, "project": str(project)}
    tmp = (
        session_pids_file.parent
        / f".{session_pids_file.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, session_pids_file)
    finally:
        with suppress(OSError):
            if tmp.exists():
                tmp.unlink()


def _reap_session_pids(session_pids_file: Path, *, grace_seconds: float = 1.0) -> list[int]:
    """Explicitly reap any surviving isolated AEDT desktop PIDs recorded in session_pids.json."""
    if not session_pids_file.is_file():
        return []
    try:
        data = json.loads(session_pids_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    candidates: list[int] = []
    if isinstance(data.get("odesktop_pid"), int):
        candidates.append(int(data["odesktop_pid"]))
    if isinstance(data.get("pids"), list):
        for item in data["pids"]:
            if isinstance(item, int) and item not in candidates:
                candidates.append(item)
    self_pid = os.getpid()
    alive = [pid for pid in candidates if pid > 1 and pid != self_pid and _pid_is_alive(pid)]
    if not alive:
        return []
    reaped: list[int] = []
    for pid in alive:
        reaped.append(pid)
        if os.name == "nt":
            with suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
        else:
            with suppress(ProcessLookupError, OSError):
                os.kill(pid, signal.SIGTERM)
    if os.name != "nt" and grace_seconds > 0:
        deadline = time.monotonic() + grace_seconds
        while time.monotonic() < deadline and any(_pid_is_alive(pid) for pid in reaped):
            time.sleep(0.05)
        for pid in reaped:
            if _pid_is_alive(pid):
                with suppress(ProcessLookupError, OSError):
                    os.kill(pid, signal.SIGKILL)
    return reaped


def _parse_ansys_progress(stdout_tail: str, stderr_tail: str) -> dict[str, Any]:
    """Extract coarse HFSS / PyAEDT solver phase and pass info from worker or .prof tails."""
    text = f"{stdout_tail}\n{stderr_tail}"
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    phase = "running"
    detail = ""
    if any("Design setup" in line and "solved correctly" in line for line in lines):
        phase = "postprocess"
        detail = "Solved setup; extracting solution data"
    elif any("Solving design setup" in line for line in lines):
        phase = "solving"
        for line in reversed(lines):
            if "Solving design setup" in line:
                detail = line
                break
    elif any(
        "Creating mesh" in line or "Meshing" in line or "Mesh Generation" in line for line in lines
    ):
        phase = "meshing"
        detail = "Generating EM mesh"
    elif any("been opened" in line or "Loaded" in line for line in lines):
        phase = "opened"
        detail = "Project opened in Ansys worker"
    elif any(
        "Launching AEDT server" in line or "Initializing new Desktop" in line for line in lines
    ):
        phase = "launching"
        detail = "Launching Ansys Desktop gRPC worker"
    for line in reversed(lines):
        m_pass = re.search(
            r"Adaptive Pass\s+(\d+)(?:.*?Delta\s*S\s*=?\s*([0-9.eE+-]+))?", line, re.I
        )
        if m_pass:
            phase = "solving"
            detail = (
                f"Adaptive Pass {m_pass.group(1)} (DeltaS={m_pass.group(2)})"
                if m_pass.group(2)
                else f"Adaptive Pass {m_pass.group(1)}"
            )
            break
        m_name_pass = re.search(r"Name='(Adaptive Pass[^']*|\s*Pass\s*\d+[^']*)'", line, re.I)
        if m_name_pass:
            phase = "solving"
            detail = m_name_pass.group(1).strip()
            break
        m_name_freq = re.search(r"Name='Frequency\s*-\s*([^']+)'", line, re.I)
        if m_name_freq:
            phase = "sweep"
            detail = f"Solving frequency {m_name_freq.group(1).strip()}"
            break
        m_name_mesh = re.search(r"Name='(Initial Mesh[^']*|Mesh[^']*)'", line, re.I)
        if m_name_mesh:
            phase = "meshing"
            detail = m_name_mesh.group(1).strip()
            break
        m_sweep = re.search(
            r"(?:Sweep|Frequency)\s+.*?(\d+\s*/\s*\d+|\d+(?:\.\d+)?\s*(?:GHz|MHz|%))",
            line,
            re.I,
        )
        if m_sweep:
            phase = "sweep"
            detail = line[:120]
            break
        if any(
            tok in line
            for tok in ("Matrix Solve", "Mesh Generation", "Converged", "Discrete Sweep")
        ):
            phase = "solving"
            detail = line[:120]
            break
    out: dict[str, Any] = {"phase": phase}
    if detail:
        out["detail"] = detail[:140]
    return out


def _tail_aedt_solver_progress(
    stage_root: Path | None, progress_file: Path | None
) -> dict[str, Any] | None:
    """Read structured preflight/progress JSON and newest solver profile under stage_root."""
    prog_data: dict[str, Any] = {}
    if progress_file is not None and progress_file.is_file():
        with suppress(Exception):
            loaded = json.loads(progress_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prog_data = loaded

    prof_parsed: dict[str, Any] = {}
    if stage_root is not None and stage_root.is_dir():
        newest_mtime = -1.0
        newest_path: Path | None = None
        with suppress(Exception):
            for pattern in ("profile.txt", "*.prof", "*.log"):
                for cand in stage_root.rglob(pattern):
                    if not cand.is_file():
                        continue
                    if pattern == "*.log" and ".aedtresults" not in cand.as_posix():
                        continue
                    st = cand.stat()
                    if st.st_mtime > newest_mtime:
                        newest_mtime = st.st_mtime
                        newest_path = cand
        if newest_path is not None:
            with suppress(Exception):
                with newest_path.open("rb") as fh:
                    fh.seek(0, 2)
                    size = fh.tell()
                    fh.seek(max(0, size - 8192))
                    tail = fh.read(8192).decode("utf-8", errors="replace")
                prof_parsed = _parse_ansys_progress(tail, "")

    preflight_detail = str(prog_data.get("detail") or "").strip()
    prof_detail = str(prof_parsed.get("detail") or "").strip()
    prof_phase = str(prof_parsed.get("phase") or "").strip()
    phase = str(prog_data.get("phase") or prof_phase or "").strip()
    if (
        prof_detail
        and prof_detail != preflight_detail
        and prof_phase in {"solving", "sweep", "meshing"}
    ):
        if preflight_detail:
            detail = f"{preflight_detail} | {prof_detail}"[:140]
        else:
            detail = prof_detail[:140]
        phase = prof_phase
    else:
        detail = (preflight_detail or prof_detail)[:140]
    if not phase and not detail:
        return None
    out: dict[str, Any] = {"phase": phase or "running"}
    if detail:
        out["detail"] = detail
    return out


def _validation_failed(val: Any) -> bool:
    if val is False:
        return True
    if isinstance(val, dict):
        if val.get("ok") is False:
            return True
        status = str(val.get("status") or "").strip().lower()
        if status in {"failed", "error", "invalid"}:
            return True
    return False


def _require_admission(admission: dict | None) -> None:
    if isinstance(admission, dict) and admission.get("leases"):
        assert_admission(admission)


def _validate_ansys_plan(value: Any) -> dict[str, Any]:
    plan = validate_native_program(value)
    backend = backend_for(plan["runtime"], plan["mode"])
    scope = plan["scope"]
    selectors = scope["selectors"]
    if plan["program"]["language"] != "python":
        raise ExecutionError(
            "runtime_unsupported", "Ansys backends accept official Python programs"
        )
    if scope["resource_kind"] != backend.resource_kind or len(scope["read_paths"]) != 1:
        raise ValueError(f"{backend.runtime} requires one {backend.resource_kind} source")
    if not selectors.get("version") or (
        backend.resource_kind == "aedt-project"
        and plan["runtime"] != "ansys.pyaedt.desktop"
        and not selectors.get("design")
    ):
        raise ValueError("An exact SDK version and applicable design are required")
    in_place = plan["effect"] == "mutate" and plan["transaction"]["strategy"] == "in_place"
    if in_place:
        expected_writes = 1 if scope["artifacts"] else 0
    else:
        expected_writes = 0 if plan["effect"] == "observe" else 1 + bool(scope["artifacts"])
    if len(scope["write_paths"]) != expected_writes:
        raise ValueError("Declared write scope does not match effect and artifacts")
    if plan["mode"] == "live" and plan["transaction"]["strategy"] != "none":
        raise ExecutionError(
            "runtime_unsupported", "This AEDT live backend has no general vendor transaction"
        )
    if plan["mode"] == "live" and scope["artifacts"]:
        raise ValueError("Live artifacts require a dedicated artifact workflow")
    return plan


def _fingerprint(path: Path, kind: str) -> str:
    if kind == "aedt-project":
        return bundle_content_sha256(path)
    digest = hashlib.sha256()
    for item in sorted(path.rglob("*")):
        if item.is_file():
            digest.update(item.relative_to(path).as_posix().encode())
            digest.update(hashlib.sha256(item.read_bytes()).digest())
    return digest.hexdigest()


def execute_native_program(
    value: Any,
    *,
    redact_paths: bool = True,
    binding: dict | None = None,
    admission: dict | None = None,
    stage_root: str | Path | None = None,
) -> dict[str, Any]:
    plan = _validate_ansys_plan(value)
    _require_admission(admission)
    if plan["mode"] == "live" and not binding:
        raise ExecutionError(
            "session_unavailable", "Bind a captured AEDT session for live execution"
        )
    run_dir = agent_home(ensure=True) / "runtime" / "native-runs" / uuid.uuid4().hex
    run_dir.mkdir(parents=True)
    request_path, result_path = run_dir / "request.json", run_dir / "result.json"
    progress_file = run_dir / "progress.json"
    session_pids_file = run_dir / "session_pids.json"
    in_place = plan["mode"] != "live" and plan["transaction"]["strategy"] == "in_place"
    resolved_stage: Path | None = None
    if plan["mode"] != "live" and not in_place:
        if stage_root is not None:
            resolved_stage = Path(stage_root).expanduser().resolve()
        else:
            if plan["effect"] == "mutate" and plan["scope"].get("write_paths"):
                stage_parent = Path(plan["scope"]["write_paths"][0]).expanduser().resolve().parent
            else:
                stage_parent = agent_home(ensure=True) / "runtime" / "native-stages"
            resolved_stage = stage_parent / (".native-" + uuid.uuid4().hex)
        resolved_stage.mkdir(parents=True, exist_ok=True)
    tail_dir = (
        resolved_stage
        if resolved_stage is not None
        else (
            Path(plan["scope"]["read_paths"][0]).expanduser().resolve().parent if in_place else None
        )
    )
    request_path.write_text(
        json.dumps(
            {
                "plan": plan,
                "redact_paths": redact_paths,
                "binding": binding,
                "admission": admission,
                **({"stage_root": str(resolved_stage)} if resolved_stage is not None else {}),
                "progress_file": str(progress_file),
            }
        ),
        encoding="utf-8",
    )
    try:
        is_isolated = (
            plan["mode"] != "live" and plan["transaction"]["strategy"] == "adapter_staging"
        )
        watch_dirs = [run_dir]
        if resolved_stage is not None:
            watch_dirs.append(resolved_stage)
        emit_progress(
            {
                "phase": "starting",
                "detail": (
                    "Starting in-place Ansys background worker"
                    if in_place
                    else "Starting isolated Ansys worker"
                ),
                "elapsed_seconds": 0.0,
            }
        )

        def _on_progress(raw: dict[str, Any]) -> None:
            solver_prog = _tail_aedt_solver_progress(tail_dir, progress_file)
            parsed = _parse_ansys_progress(raw.get("stdout_tail", ""), raw.get("stderr_tail", ""))
            merged = dict(parsed)
            if solver_prog is not None:
                merged.update({k: v for k, v in solver_prog.items() if v})
            emit_progress(
                {
                    **merged,
                    "elapsed_seconds": raw.get("elapsed_seconds", 0.0),
                    "idle_seconds": raw.get("idle_seconds", 0.0),
                }
            )

        completed = run_owned_process(
            [
                sys.executable,
                "-m",
                "ansysem_agent_bridge.native_program_worker",
                "--request",
                str(request_path),
                "--result",
                str(result_path),
            ],
            timeout=plan["limits"]["timeout_seconds"],
            stall_timeout=plan["limits"].get("stall_timeout_seconds"),
            isolated_copy=is_isolated,
            progress_callback=_on_progress,
            progress_interval_seconds=3.0,
            watch_paths=watch_dirs,
            max_output_bytes=plan["limits"]["max_output_bytes"] + 1048576,
            kill_tree=plan["mode"] != "live",
            log_path=str(run_dir / "worker.log"),
        )
        if not result_path.is_file():
            raise ExecutionError(
                "execution_uncertain",
                "Native worker returned no result",
                uncertain=True,
                evidence={"stderr": completed.stderr[-2000:]},
            )
        if result_path.stat().st_size > plan["limits"]["max_output_bytes"] + 65536:
            raise ExecutionError("output_limit", "Native worker result exceeds its bound")
        record = json.loads(result_path.read_text(encoding="utf-8"))
        if completed.returncode or not record.get("ok"):
            facts = record.get("error") or {}
            raise ExecutionError(
                facts.get("code", "execution_failed"),
                facts.get("message", "Native worker failed"),
                phase=facts.get("phase", "execution"),
                evidence={**facts.get("evidence", {}), "worker_log": str(run_dir / "worker.log")},
                uncertain=bool(facts.get("execution_uncertain")),
            )
        return record["result"]
    except ExecutionError as exc:
        if resolved_stage is not None and resolved_stage.exists():
            retain_stage(resolved_stage, uncertain=exc.uncertain)
        exc.evidence["run_record"] = str(run_dir)
        retain_stage(run_dir, uncertain=exc.uncertain)
        raise
    finally:
        if plan["mode"] != "live":
            _reap_session_pids(session_pids_file)


def execute_bound_program(
    plan: dict,
    *,
    redact_paths: bool,
    binding: dict | None,
    admission: dict,
    stage_root: str | Path | None = None,
    progress_file: str | Path | None = None,
) -> dict:
    """Worker-only lifecycle; all modes use the same program and verification engine."""
    plan = _validate_ansys_plan(plan)
    _require_admission(admission)
    backend = backend_for(plan["runtime"], plan["mode"])
    scope, mode, effect = plan["scope"], plan["mode"], plan["effect"]
    source = Path(scope["read_paths"][0]).expanduser().resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    live = mode == "live"
    in_place = not live and effect == "mutate" and plan["transaction"]["strategy"] == "in_place"
    source_fps = plan["transaction"].get("source_fingerprints") or {}
    skip_fingerprint = not source_fps and (
        in_place
        or (
            plan["transaction"].get("strategy") == "adapter_staging"
            and plan["transaction"].get("promotion") == "direct"
        )
    )
    source_before: str | None = None
    if not skip_fingerprint:
        source_before = _fingerprint(source, backend.resource_kind)
        expected = source_fps.get(scope["read_paths"][0])
        if expected and expected != source_before:
            raise ExecutionError("target_changed", "Source fingerprint changed before execution")
    output = (
        Path(scope["write_paths"][0]).expanduser().resolve()
        if (effect == "mutate" and not in_place)
        else None
    )
    if live and output is not None and output != source:
        raise ValueError("Live write scope must identify the selected source project")
    if not live and not in_place and output is not None and output == source:
        raise ValueError("Background and offline mutations require a distinct output")
    source_has_aedb = (
        backend.resource_kind == "aedt-project" and source.with_suffix(".aedb").is_dir()
    )
    if (
        not live
        and not in_place
        and output is not None
        and (output.exists() or (source_has_aedb and output.with_suffix(".aedb").exists()))
    ):
        raise FileExistsError("Output project or database already exists")
    stage_dir: Path | None = (
        Path(stage_root).expanduser().resolve() if (stage_root and not in_place) else None
    )
    progress_path = Path(progress_file).expanduser().resolve() if progress_file else None
    session_pids_file = progress_path.parent / "session_pids.json" if progress_path else None
    succeeded = False
    app = None
    path = source
    try:
        if not live and not in_place:
            if stage_dir is None:
                parent = (
                    output.parent
                    if output
                    else agent_home(ensure=True) / "runtime" / "native-stages"
                )
                stage_dir = parent / (".native-" + uuid.uuid4().hex)
            stage_dir.mkdir(parents=True, exist_ok=True)
            path = stage_dir / (output.name if output else source.name)
            if backend.resource_kind == "aedt-project":
                copy_project_bundle(source, path)
                if (
                    scope["selectors"].get("include_results")
                    and Path(str(source) + "results").is_dir()
                ):
                    if source.name != path.name:
                        raise ValueError("Persisted results require matching project basenames")
                    shutil.copytree(Path(str(source) + "results"), Path(str(path) + "results"))
            else:
                shutil.copytree(source, path)
        if in_place:
            final_artifacts = (
                Path(scope["write_paths"][0]).expanduser().resolve()
                if scope["artifacts"] and scope.get("write_paths")
                else None
            )
            artifacts = (
                final_artifacts
                if final_artifacts is not None
                else agent_home(ensure=True) / "runtime" / "native-artifacts" / uuid.uuid4().hex
            )
            artifacts.mkdir(parents=True, exist_ok=True)
        else:
            artifacts = (
                (stage_dir / "artifacts")
                if stage_dir
                else agent_home(ensure=True) / "runtime" / "native-artifacts" / uuid.uuid4().hex
            )
            artifacts.mkdir(parents=True, exist_ok=True)
            final_artifacts = (
                Path(scope["write_paths"][1]).expanduser().resolve()
                if (not live and output is not None and scope["artifacts"])
                else None
            )
        context = {
            **scope["selectors"],
            "project": str(path),
            "source_project": str(source),
            "artifact_root": str(artifacts),
            "mode": mode,
            "effect": effect,
        }
        helpers = AnsysCopySolveHelpers(None, context, progress_file=progress_path)
        context["emit_progress"] = helpers.emit_progress
        app = backend.open(path, scope["selectors"], mode=mode, binding=binding)
        helpers._api = app
        context["helpers"] = helpers
        if session_pids_file is not None:
            with suppress(Exception):
                pid = int(app.odesktop.GetProcessID()) if hasattr(app, "odesktop") else None
                _record_session_pid(session_pids_file, pid, path)
        _require_admission(admission)
        result = execute_python(
            plan["program"], app, context, max_output_bytes=plan["limits"]["max_output_bytes"]
        )
        verification = None
        did_fresh_reopen = False
        if effect == "mutate" and not live:
            backend.save(app)
            if (
                plan["transaction"].get("fresh_reopen")
                and plan["validation"]["program"] is not None
            ):
                backend.close(app, mode=mode)
                app = None
                app = backend.open(path, scope["selectors"], mode=mode)
                helpers._api = app
                did_fresh_reopen = True
                if session_pids_file is not None:
                    with suppress(Exception):
                        pid = int(app.odesktop.GetProcessID()) if hasattr(app, "odesktop") else None
                        _record_session_pid(session_pids_file, pid, path)
        if plan["validation"]["program"] is not None:
            verification = execute_python(
                plan["validation"]["program"],
                app,
                context,
                entrypoint="validate",
                max_output_bytes=plan["limits"]["max_output_bytes"],
            )
            if _validation_failed(verification):
                raise ExecutionError(
                    "validation_failed",
                    "Independent native validation failed",
                    phase="validation",
                    evidence={"program_result": result, "validation": verification},
                )
        backend.close(app, mode=mode)
        app = None

        replacements: list[tuple[str, str]] = []
        if not live and not in_place and output is not None:
            replacements.append((str(path), str(output)))
            if final_artifacts is not None:
                replacements.append((str(artifacts), str(final_artifacts)))
            if stage_dir is not None:
                replacements.append((str(stage_dir), str(output.parent)))
        result = _rewrite_stage_paths(result, replacements)
        verification = _rewrite_stage_paths(verification, replacements)

        # Rewrite path references in JSON artifacts and emit summary.json before promotion.
        if replacements:
            for item in artifacts.iterdir():
                if (
                    item.is_file()
                    and item.suffix.lower() == ".json"
                    and item.stat().st_size < 2_097_152
                ):
                    with suppress(Exception):
                        text = item.read_text(encoding="utf-8")
                        rewritten = text
                        for src_p, dst_p in replacements:
                            if src_p and dst_p:
                                rewritten = rewritten.replace(src_p, dst_p)
                        if rewritten != text:
                            item.write_text(rewritten, encoding="utf-8")

        promoted_art_str = str(final_artifacts or artifacts)
        artifact_files = sorted(
            f.name for f in artifacts.iterdir() if f.is_file() and f.name != "summary.json"
        )
        summary_payload = {
            "program_id": plan["program_id"],
            "runtime": plan["runtime"],
            "output_project": str(output) if output else str(source),
            "artifact_root": promoted_art_str,
            "files": [*artifact_files, "summary.json"],
            "program_result": result,
            "validation_result": verification,
        }
        (artifacts / "summary.json").write_text(
            json.dumps(summary_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        for relative in plan["validation"]["required_artifacts"]:
            if not (artifacts / relative).is_file():
                raise ExecutionError(
                    "validation_failed",
                    f"Required artifact missing: {relative}",
                    phase="validation",
                )
        if (
            not live
            and not in_place
            and source_before is not None
            and _fingerprint(source, backend.resource_kind) != source_before
        ):
            raise ExecutionError("target_changed", "Original source changed during execution")
        output_fingerprint = None
        if not live and not in_place and output is not None:
            _require_admission(admission)
            if source_before is not None:
                output_fingerprint = _fingerprint(path, backend.resource_kind)
            extra = []
            if Path(str(path) + "results").exists():
                extra.append((Path(str(path) + "results"), Path(str(output) + "results")))
            if final_artifacts is not None:
                extra.append((artifacts, final_artifacts))
            if backend.resource_kind == "aedt-project":
                commit_staged_project_bundle(path, output, extra_moves=extra)
            else:
                promote_paths([(path, output), *extra])
        succeeded = True
        return {
            "status": "passed",
            "program_id": plan["program_id"],
            "runtime": plan["runtime"],
            "mode": mode,
            "effect": effect,
            "execution": "completed",
            "validation": "passed" if verification else "not_requested",
            "source_preserved": not live and not in_place,
            "in_place": in_place,
            "source_fingerprint": source_before,
            "output_fingerprint": output_fingerprint,
            "program_result": result,
            "validation_result": verification,
            "fresh_reopen": did_fresh_reopen,
            "output_project": (
                (output.name if redact_paths else str(output))
                if output
                else ((source.name if redact_paths else str(source)) if in_place else None)
            ),
            "artifact_root": (
                (final_artifacts.name if redact_paths else str(final_artifacts))
                if final_artifacts
                else (artifacts.name if redact_paths else str(artifacts))
            ),
        }
    except Exception as exc:
        from eda_bridge_runtime.errors import error_facts

        facts = error_facts(exc)
        retain_stage(stage_dir, uncertain=bool(facts.get("execution_uncertain")))
        evidence = {
            **facts.get("evidence", {}),
            "retained_stage": str(stage_dir) if stage_dir else None,
        }
        raise ExecutionError(
            facts["code"],
            facts["message"],
            phase=facts.get("phase", "execution"),
            evidence=evidence,
            uncertain=bool(facts.get("execution_uncertain")),
        ) from exc
    finally:
        if app is not None:
            with suppress(Exception):
                backend.close(app, mode=mode)
        if succeeded and stage_dir is not None:
            shutil.rmtree(stage_dir)
