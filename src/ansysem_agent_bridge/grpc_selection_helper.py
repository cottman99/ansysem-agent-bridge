"""Persistent warm UDS gRPC selection reader for sub-50ms AEDT hotkey capture (Plan 4).

Keeps a single PyAEDT Desktop gRPC handle open in memory so reading the active
project, design, and canvas selection takes ~10-45 ms instead of ~660+ ms.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import Any


def _find_active_session(target_pid: int | None = None) -> tuple[str, int, int] | None:
    from ansys.aedt.core.generic.general_methods import active_sessions

    for version in ("2026.1", "2025.2", "2025.1", "2024.2", "2027.1"):
        try:
            sessions = active_sessions(version=version)
        except Exception:
            continue
        if not sessions:
            continue
        if target_pid and target_pid in sessions:
            return (version, int(sessions[target_pid]), int(target_pid))
        pid, port = next(iter(sessions.items()))
        return (version, int(port), int(pid))
    return None


class WarmAedtReader:
    def __init__(self) -> None:
        self._desktop: Any = None
        self._key: tuple[str, int, int] | None = None

    def _ensure_connected(
        self,
        *,
        version: str | None = None,
        port: int | None = None,
        pid: int | None = None,
    ) -> Any:
        # Fast path: reuse already-connected warm UDS gRPC handle without scanning sessions
        if self._desktop is not None and self._key is not None:
            pid_matches = pid is None or self._key[2] == int(pid)
            port_matches = port is None or self._key[1] == int(port)
            if pid_matches and port_matches:
                return self._desktop

        if version and port and pid:
            want = (str(version), int(port), int(pid))
        else:
            found = _find_active_session(target_pid=pid)
            if found is None:
                raise RuntimeError("No live AEDT gRPC session found.")
            want = found

        self.close()
        import ansys.aedt.core

        v, p, proc_id = want
        self._desktop = ansys.aedt.core.Desktop(
            new_desktop=False,
            version=v,
            port=p,
            aedt_process_id=proc_id,
            close_on_exit=False,
        )
        self._key = want
        return self._desktop

    def capture(
        self,
        *,
        version: str | None = None,
        port: int | None = None,
        pid: int | None = None,
    ) -> dict[str, Any]:
        from .aedt_addin_assets.native_selection import capture as native_capture

        t0 = time.perf_counter()
        desktop = self._ensure_connected(version=version, port=port, pid=pid)
        try:
            identity = native_capture(desktop.odesktop, "auto")
        except Exception:
            # Retry once with a fresh handle in case AEDT restarted on same port
            self.close()
            desktop = self._ensure_connected(version=version, port=port, pid=pid)
            identity = native_capture(desktop.odesktop, "auto")
        identity["_capture_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return identity

    def close(self) -> None:
        if self._desktop is not None:
            with suppress(Exception):
                self._desktop.release_desktop(False, False)
            self._desktop = None
            self._key = None


def main() -> int:
    # Isolate our JSON-line protocol on a dedicated dup of fd 1, then redirect
    # fd 1 -> stderr so PyAEDT INFO chatter can NEVER corrupt JSON framing.
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    proto_out = os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr

    # Avoid PyAEDT pkgutil scanning $HOME when started from ~
    with suppress(OSError):
        if Path.cwd() == Path.home():
            os.chdir(tempfile.gettempdir())

    # Pre-import ansys.aedt.core once at startup while idle
    reader = WarmAedtReader()
    # Optional eager warmup if an AEDT session is already alive
    with suppress(Exception):
        reader._ensure_connected()

    # Signal readiness on isolated protocol stream
    proto_out.write(json.dumps({"ready": True, "pid": os.getpid()}) + "\n")
    proto_out.flush()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if req.get("cmd") == "quit":
                break
            if req.get("cmd") == "ping":
                resp: dict[str, Any] = {"ok": True, "connected": reader._desktop is not None}
            else:
                ident = reader.capture(
                    version=req.get("version"),
                    port=req.get("port"),
                    pid=req.get("pid"),
                )
                resp = {"ok": True, "identity": ident}
        except Exception as exc:
            resp = {"ok": False, "error": str(exc)}
        proto_out.write(json.dumps(resp, ensure_ascii=False) + "\n")
        proto_out.flush()

    reader.close()
    proto_out.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
