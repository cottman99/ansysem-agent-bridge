# ruff: noqa: E501
"""Pre-warmed millisecond-latency Arknights-style popover daemon for Ansys AEDT.

Supports BOTH fast lanes simultaneously:
- Plan 2 (In-AEDT IronPython -> 127.0.0.1 loopback TCP): ~15-25 ms click-to-popover.
- Plan 4 (Optional AEDT-scoped X11 XGrabKey + warm UDS gRPC reader): ~25-60 ms
  zero-click hotkey capture directly from the 3D/Layout canvas.

Designed to run standalone under system `/usr/bin/python3` on Linux (native GTK3,
zero LD_LIBRARY_PATH pollution, Python 3.9+ compatible) or standard Python + Tk on Windows.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

# ---------------------------------------------------------------------------
# Shared staging / formatting helpers (stdlib-only so system python3 works)
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _agent_home() -> Path:
    env_home = os.environ.get("ANSYSEM_AGENT_HOME")
    root = Path(env_home).expanduser() if env_home else (Path.home() / ".ansysem-agent")
    root.mkdir(parents=True, exist_ok=True)
    return root


def runtime_dir() -> Path:
    d = _agent_home() / "runtime"
    d.mkdir(parents=True, exist_ok=True)
    return d


def normalize_display_key(display: str | None = None) -> str:
    raw = (display or os.environ.get("DISPLAY") or "default").strip()
    if re.search(r":\d+\.\d+$", raw) and raw.endswith(".0"):
        raw = raw[:-2]
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", raw)
    return cleaned or "default"


def staging_file_path(display: str | None = None) -> Path:
    root = Path.home() / ".eda-bridge-vnext"
    root.mkdir(parents=True, exist_ok=True)
    return root / f"queue-{normalize_display_key(display)}.json"


@contextmanager
def queue_flock(queue_path: Path):
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    if _fcntl is None:
        yield
        return
    lock_path = queue_path.parent / f".{queue_path.stem}.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        _fcntl.flock(fd, _fcntl.LOCK_EX)
        yield
    finally:
        with suppress(OSError):
            _fcntl.flock(fd, _fcntl.LOCK_UN)
        with suppress(OSError):
            os.close(fd)


def daemon_state_path(display: str | None = None) -> Path:
    return runtime_dir() / f"popover-daemon-{normalize_display_key(display)}.json"


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        with suppress(OSError):
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            with suppress(OSError):
                os.unlink(tmp)


def _load_batch_unlocked(target: Path) -> dict[str, Any]:
    if target.is_file():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("groups"), list):
                data.setdefault("schema_version", 1)
                data.setdefault("revision", 0)
                return data
        except (OSError, ValueError):
            pass
    return {
        "schema_version": 1,
        "batch_id": "batch_" + hashlib.sha256(_utc_now().encode("utf-8")).hexdigest()[:12],
        "state": "staging",
        "groups": [],
        "ref_seq": 0,
        "copy_seq": 0,
        "revision": 0,
        "updated_at": _utc_now(),
    }


def _load_batch(path: Path | None = None) -> dict[str, Any]:
    target = path or staging_file_path()
    with queue_flock(target):
        return _load_batch_unlocked(target)


def _group_label(idx: int) -> str:
    return f"#{idx + 1}"


def format_selection_handle(g: dict[str, Any], *, include_note: bool = False) -> str:
    ref_id = str(g.get("ref_id") or g.get("label") or "S1").strip()
    cv = str(g.get("cellview") or "aedt").strip()
    short_cv = cv.split(":", 1)[0] if cv.count(":") == 1 else cv
    sel = g.get("selection") or []
    sel_part = ""
    if len(sel) > 3:
        sel_part = f"{len(sel)}objs"
    elif sel:
        names = [str(s.get("name") or s.get("id") or s.get("path") or "").strip() for s in sel[:3]]
        sel_part = ",".join(n for n in names if n)
    target = f"{short_cv}/{sel_part}" if sel_part else short_cv
    if len(target) > 56:
        target = target[:55] + "…"
    handle = f"[@eda:{ref_id} {target}]"
    if include_note:
        note = str(g.get("note") or "").strip()
        if note:
            return f"{handle} {note}"
    return handle


def format_clipboard(batch: dict[str, Any], *, intent: str = "batch") -> str:
    groups = batch.get("groups") or []
    if not groups:
        return ""
    if intent == "single":
        last = groups[-1]
        return format_selection_handle(last, include_note=bool(last.get("note")))
    lines = [format_selection_handle(g, include_note=True) for g in groups]
    refs = [
        str(g.get("ref_id") or g.get("label") or "").strip()
        for g in groups
        if g.get("ref_id") or g.get("label")
    ]
    lines.append(
        f"(Use eda.context(refs={json.dumps(refs)}) to resolve exact objects & bundle SHA-256 fingerprints.)"
    )
    return "\n".join(lines)


def commit_stage_action(
    identity: dict[str, Any],
    *,
    action: str,
    note: str = "",
    copy_intent: str | None = None,
    staging_path: Path | None = None,
) -> dict[str, Any] | None:
    """Fast (< 0.5 ms) locked atomic writer into shared queue-<display>.json."""
    target = staging_path or staging_file_path()
    with queue_flock(target):
        if action == "clear":
            prev = _load_batch_unlocked(target)
            empty = {
                "schema_version": 1,
                "batch_id": "batch_" + hashlib.sha256(_utc_now().encode("utf-8")).hexdigest()[:12],
                "state": "staging",
                "groups": [],
                "ref_seq": int(prev.get("ref_seq") or 0),
                "copy_seq": int(prev.get("copy_seq") or 0),
                "revision": int(prev.get("revision") or 0) + 1,
                "updated_at": _utc_now(),
            }
            _write_private_json(target, empty)
            return empty
        if action not in ("stage", "dispatch"):
            return None

        batch = _load_batch_unlocked(target)
        if batch.get("state") in ("dispatched", "consumed"):
            batch = {
                "schema_version": 1,
                "batch_id": "batch_" + hashlib.sha256(_utc_now().encode("utf-8")).hexdigest()[:12],
                "state": "staging",
                "groups": [],
                "ref_seq": int(batch.get("ref_seq") or 0),
                "copy_seq": int(batch.get("copy_seq") or 0),
                "revision": int(batch.get("revision") or 0),
                "updated_at": _utc_now(),
            }

        sel = identity.get("selection") or {}
        items: list[dict[str, Any]] = []
        if isinstance(sel.get("hierarchy"), list) and sel["hierarchy"]:
            items = [{"name": str(n), "type": "canvas_object"} for n in sel["hierarchy"][:32]]
        elif isinstance(sel.get("objects"), list) and sel["objects"]:
            items = [{"name": str(n), "type": "canvas_object"} for n in sel["objects"][:32]]
        elif isinstance(sel.get("path"), list) and sel["path"]:
            items = [
                {
                    "path": "/".join(str(p) for p in sel["path"]),
                    "type": str(sel.get("source") or "tree"),
                }
            ]

        groups = list(batch.get("groups") or [])
        idx = len(groups)
        now = _utc_now()
        ref_seq = int(batch.get("ref_seq") or 0) + 1
        ref_id = f"S{ref_seq}"
        cellview = ":".join(
            part
            for part in (str(identity.get("project_name") or ""), str(identity.get("design") or ""))
            if part
        )
        rec = {
            "group_id": f"aedt_{idx + 1}_{hashlib.sha256(now.encode('utf-8')).hexdigest()[:6]}",
            "ref_id": ref_id,
            "label": _group_label(idx),
            "eda": "ansysem",
            "workspace": str(identity.get("project") or ""),
            "cellview": cellview or str(identity.get("project_name") or "aedt"),
            "selection": items,
            "note": str(note or "").strip(),
            "created_at": now,
            "updated_at": now,
            "state": "dispatched" if action == "dispatch" else "staging",
        }
        rec["handle"] = format_selection_handle(rec)
        groups.append(rec)
        for g_idx, g in enumerate(groups):
            g["label"] = _group_label(g_idx)
        batch["groups"] = groups
        batch["ref_seq"] = ref_seq
        batch["state"] = "dispatched" if action == "dispatch" else "staging"
        batch["revision"] = int(batch.get("revision") or 0) + 1
        batch["updated_at"] = now
        eff_intent = (
            str(copy_intent).strip().lower()
            if copy_intent is not None
            else ("batch" if action == "dispatch" else "single")
        )
        if eff_intent in ("single", "batch"):
            batch["copy_intent"] = eff_intent
            batch["copy_requested_at"] = now
            batch["copy_seq"] = int(batch.get("copy_seq") or 0) + 1
        else:
            batch["copy_intent"] = "none"
        _write_private_json(target, batch)
        return batch


def remove_staged_group(group_id: str, *, staging_path: Path | None = None) -> dict[str, Any]:
    """Delete one staged group by group_id from shared queue-<display>.json (< 0.5 ms)."""
    target = staging_path or staging_file_path()
    with queue_flock(target):
        batch = _load_batch_unlocked(target)
        groups = [g for g in (batch.get("groups") or []) if g.get("group_id") != group_id]
        for idx, g in enumerate(groups):
            g["label"] = _group_label(idx)
        batch["groups"] = groups
        batch["state"] = "staging"
        batch["revision"] = int(batch.get("revision") or 0) + 1
        batch["updated_at"] = _utc_now()
        _write_private_json(target, batch)
        return batch


def format_group_row_text(g: dict[str, Any]) -> tuple[str, str]:
    label = str(g.get("label") or "组")
    sel = g.get("selection") or []
    names = [str(s.get("name") or s.get("id") or s.get("path") or "") for s in sel[:3]]
    sel_str = ", ".join(n for n in names if n) or str(g.get("cellview") or "design")
    note = str(g.get("note") or "").strip()
    detail = f"[{sel_str}]  {note}" if note else f"[{sel_str}]"
    return label, detail


def summarize_identity(identity: dict[str, Any], staged_n: int) -> tuple[str, str]:
    label = _group_label(staged_n)
    sel = identity.get("selection") or {}
    objs = sel.get("hierarchy") or sel.get("objects") or []
    cellview = ":".join(
        p for p in (str(identity.get("project_name") or ""), str(identity.get("design") or "")) if p
    )
    if objs:
        preview = ", ".join(str(x) for x in objs[:3])
        if len(objs) > 3:
            preview += f" (+{len(objs) - 3})"
        summary = f"{len(objs)} selected [{preview}] // {cellview}"
    else:
        summary = f"active design // {cellview or 'AEDT'}"
    return label, summary


# ---------------------------------------------------------------------------
# Persistent Warm UDS gRPC Proxy (Plan 4 helper subprocess)
# ---------------------------------------------------------------------------


class WarmGrpcProxy:
    """Maintains one persistent `ansysem_agent_bridge.grpc_selection_helper` process."""

    def __init__(self, grpc_python: str | None, extra_env: dict[str, str] | None = None) -> None:
        self._python = grpc_python
        self._extra_env = dict(extra_env or {})
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def _start_locked(self) -> None:
        if not self._python:
            raise RuntimeError("No --grpc-python configured for Plan 4 hotkey capture.")
        if self._proc is not None and self._proc.poll() is None:
            return
        env = dict(os.environ)
        env.update(self._extra_env)
        self._proc = subprocess.Popen(
            [self._python, "-m", "ansysem_agent_bridge.grpc_selection_helper"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            cwd=tempfile.gettempdir(),
            env=env,
        )
        assert self._proc.stdout is not None
        ready_line = self._proc.stdout.readline()
        if not ready_line:
            raise RuntimeError("grpc_selection_helper exited before becoming ready.")

    def warm_async(self) -> None:
        if not self._python:
            return

        def _bg() -> None:
            with self._lock, suppress(Exception):
                self._start_locked()

        threading.Thread(target=_bg, daemon=True).start()

    def capture(self, pid: int | None = None) -> dict[str, Any]:
        with self._lock:
            self._start_locked()
            assert self._proc is not None and self._proc.stdin and self._proc.stdout
            payload = {"cmd": "capture", "pid": pid}
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
            line = self._proc.stdout.readline()
            if not line:
                self._proc = None
                raise RuntimeError("grpc_selection_helper closed unexpectedly.")
            resp = json.loads(line)
            if not resp.get("ok"):
                raise RuntimeError(str(resp.get("error") or "AEDT gRPC capture failed"))
            return dict(resp["identity"])

    def close(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                with suppress(Exception):
                    if self._proc.stdin:
                        self._proc.stdin.write('{"cmd":"quit"}\n')
                        self._proc.stdin.flush()
                    self._proc.wait(timeout=1.0)
                with suppress(Exception):
                    self._proc.terminate()
            self._proc = None


# ---------------------------------------------------------------------------
# Plan 4: Optional AEDT-Scoped X11 Hotkey Listener (Pure ctypes libX11.so.6)
# ---------------------------------------------------------------------------

_X11_MODS = {
    "shift": 1 << 0,
    "ctrl": 1 << 2,
    "control": 1 << 2,
    "alt": 1 << 3,
    "mod1": 1 << 3,
    "super": 1 << 6,
    "mod4": 1 << 6,
}


def parse_hotkey(spec: str) -> tuple[int, str] | None:
    spec = (spec or "").strip()
    if not spec:
        return None
    parts = [p.strip() for p in spec.split("+") if p.strip()]
    if not parts:
        return None
    mod_mask = 0
    key_name = parts[-1]
    for p in parts[:-1]:
        bit = _X11_MODS.get(p.lower())
        if bit is None:
            raise ValueError(f"Unsupported hotkey modifier: {p}")
        mod_mask |= bit
    return mod_mask, key_name


class X11AedtHotkeyWatcher(threading.Thread):
    """Grabs one user-configured hotkey on X11 root; ONLY fires when AEDT is focused.

    Uses GrabModeSync + ReplayKeyboard so non-AEDT windows receive the key untouched.
    """

    def __init__(self, hotkey_spec: str, on_trigger: Callable[[int | None], None]) -> None:
        super().__init__(daemon=True)
        self._spec = hotkey_spec
        self._on_trigger = on_trigger
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        parsed = parse_hotkey(self._spec)
        if not parsed or os.name != "posix" or not os.environ.get("DISPLAY"):
            return
        mod_mask, key_name = parsed
        try:
            x11 = ctypes.CDLL("libX11.so.6")
        except OSError:
            return

        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x11.XStringToKeysym.restype = ctypes.c_ulong
        x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XKeysymToKeycode.restype = ctypes.c_ubyte
        x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x11.XInternAtom.restype = ctypes.c_ulong
        x11.XGrabKey.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        x11.XAllowEvents.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ulong]
        x11.XGetWindowProperty.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_long,
            ctypes.c_long,
            ctypes.c_int,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        x11.XFree.argtypes = [ctypes.c_void_p]
        x11.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        x11.XPending.argtypes = [ctypes.c_void_p]
        x11.XPending.restype = ctypes.c_int
        x11.XFlush.argtypes = [ctypes.c_void_p]

        dpy = x11.XOpenDisplay(os.environ["DISPLAY"].encode("utf-8"))
        if not dpy:
            return
        root = x11.XDefaultRootWindow(dpy)
        keysym = x11.XStringToKeysym(key_name.encode("utf-8"))
        if not keysym:
            keysym = x11.XStringToKeysym(key_name.lower().encode("utf-8"))
        keycode = int(x11.XKeysymToKeycode(dpy, keysym))
        if not keycode:
            return

        # Grab with CapsLock (1<<1) and NumLock (1<<4) combinations using GrabModeSync (0)
        # so we can replay the event seamlessly to non-AEDT windows!
        grab_mode_sync = 0
        grab_mode_async = 1
        replay_keyboard = 2
        async_keyboard = 0
        current_time = 0
        for extra in (0, 1 << 1, 1 << 4, (1 << 1) | (1 << 4)):
            x11.XGrabKey(dpy, keycode, mod_mask | extra, root, 0, grab_mode_async, grab_mode_sync)
        x11.XFlush(dpy)

        atom_active = x11.XInternAtom(dpy, b"_NET_ACTIVE_WINDOW", 0)
        atom_pid = x11.XInternAtom(dpy, b"_NET_WM_PID", 0)
        atom_wm_class = x11.XInternAtom(dpy, b"WM_CLASS", 0)
        any_property_type = 0

        def _get_prop(win: int, atom: int) -> tuple[int, bytes]:
            act_type = ctypes.c_ulong()
            act_fmt = ctypes.c_int()
            nitems = ctypes.c_ulong()
            bytes_after = ctypes.c_ulong()
            prop_ptr = ctypes.c_void_p()
            rc = x11.XGetWindowProperty(
                dpy,
                win,
                atom,
                0,
                64,
                0,
                any_property_type,
                ctypes.byref(act_type),
                ctypes.byref(act_fmt),
                ctypes.byref(nitems),
                ctypes.byref(bytes_after),
                ctypes.byref(prop_ptr),
            )
            if rc != 0 or not prop_ptr.value or nitems.value == 0:
                if prop_ptr.value:
                    x11.XFree(prop_ptr)
                return 0, b""
            unit = (
                8
                if act_fmt.value == 32 and ctypes.sizeof(ctypes.c_ulong) == 8
                else max(1, act_fmt.value // 8)
            )
            raw = ctypes.string_at(prop_ptr.value, nitems.value * unit)
            x11.XFree(prop_ptr)
            return act_fmt.value, raw

        def _focused_aedt_pid() -> tuple[bool, int | None]:
            fmt, raw = _get_prop(root, atom_active)
            if not raw or fmt != 32:
                return False, None
            win = int.from_bytes(raw[: ctypes.sizeof(ctypes.c_ulong)], sys.byteorder)
            if not win:
                return False, None
            _, cls_raw = _get_prop(win, atom_wm_class)
            cls_txt = cls_raw.decode("latin-1", errors="ignore").lower()
            is_aedt = any(tok in cls_txt for tok in ("ansysedt", "electronics desktop", "mainwin"))
            if not is_aedt:
                return False, None
            pfmt, praw = _get_prop(win, atom_pid)
            pid_val = (
                int.from_bytes(praw[: ctypes.sizeof(ctypes.c_ulong)], sys.byteorder)
                if praw and pfmt == 32
                else None
            )
            return True, pid_val

        event_buf = (ctypes.c_char * 192)()
        while not self._stop.is_set():
            if x11.XPending(dpy) == 0:
                time.sleep(0.015)
                continue
            x11.XNextEvent(dpy, event_buf)
            ev_type = int.from_bytes(event_buf[0:4], sys.byteorder)
            if ev_type == 2:  # KeyPress
                is_aedt, aedt_pid = _focused_aedt_pid()
                if is_aedt:
                    x11.XAllowEvents(dpy, async_keyboard, current_time)
                    x11.XFlush(dpy)
                    threading.Thread(target=self._on_trigger, args=(aedt_pid,), daemon=True).start()
                else:
                    x11.XAllowEvents(dpy, replay_keyboard, current_time)
                    x11.XFlush(dpy)


# ---------------------------------------------------------------------------
# Pre-warmed GTK3 Arknights Light Industrial 1-Line Popover (Linux)
# ---------------------------------------------------------------------------

_ARKNIGHTS_GTK_CSS = b"""
window#eda-popover {
  background-color: #f3f4f6;
  border: 2px solid #111315;
}
#accent-stripe {
  background-color: #0098dc;
  min-width: 4px;
}
#hdr-bar {
  background-color: #ffffff;
  border-bottom: 1px solid #d4d8df;
  padding: 7px 12px;
}
#grp-badge {
  background-color: #111315;
  color: #ffffff;
  font-family: monospace;
  font-weight: 700;
  font-size: 11px;
  padding: 2px 7px;
}
#sel-label {
  color: #111315;
  font-weight: 700;
  font-size: 12px;
}
#staged-tag {
  color: #0098dc;
  font-family: monospace;
  font-weight: 700;
  font-size: 11px;
}
#body-box {
  padding: 10px 12px 10px 12px;
  background-color: #f3f4f6;
}
entry#note-entry {
  background-color: #ffffff;
  color: #111315;
  border: 1px solid #111315;
  border-radius: 0px;
  padding: 7px 10px;
  font-size: 13px;
  min-height: 32px;
}
entry#note-entry:focus {
  border-color: #0098dc;
}
button.ak-btn {
  border-radius: 0px;
  border: 1px solid #111315;
  background-image: none;
  background-color: #ffffff;
  color: #111315;
  font-family: monospace;
  font-weight: 700;
  font-size: 11px;
  padding: 4px 10px;
  min-height: 26px;
}
button.ak-btn:hover {
  background-color: #eceef1;
}
button.ak-btn.solid {
  background-color: #111315;
  color: #ffffff;
}
button.ak-btn.solid:hover {
  background-color: #272b30;
}
button.ak-btn.cyan {
  background-color: #0098dc;
  border-color: #0098dc;
  color: #ffffff;
}
#staged-panel {
  background-color: #fafafa;
  border-bottom: 1px solid #111315;
}
#staged-panel-hd {
  background-color: #eceef1;
  border-bottom: 1px solid #d4d8df;
  padding: 4px 12px;
}
#staged-panel-title {
  color: #4b5058;
  font-family: monospace;
  font-weight: 700;
  font-size: 10px;
}
.staged-row {
  background-color: #ffffff;
  border-bottom: 1px solid #d4d8df;
  padding: 5px 12px;
}
.staged-badge {
  border: 1px solid #b45309;
  color: #b45309;
  background-color: #ffffff;
  font-family: monospace;
  font-weight: 700;
  font-size: 10px;
  padding: 1px 6px;
}
.staged-detail {
  color: #111315;
  font-size: 11.5px;
}
button.staged-del {
  border-radius: 0px;
  border: 1px solid #d4d8df;
  background-image: none;
  background-color: #ffffff;
  color: #7c828c;
  font-family: monospace;
  font-weight: 700;
  font-size: 11px;
  padding: 0px 6px;
  min-height: 20px;
  min-width: 22px;
}
button.staged-del:hover {
  border-color: #b91c1c;
  color: #b91c1c;
  background-color: #fef2f2;
}
button.ak-btn.danger {
  border-color: #b91c1c;
  color: #b91c1c;
}
"""


class GtkArknightsPopover:
    """Pre-warmed hidden GTK3 window: ~8-15 ms from trigger to cursor-ready input."""

    backend = "gtk3"

    def __init__(self) -> None:
        import gi

        gi.require_version("Gdk", "3.0")
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk, GLib, Gtk

        self._Gtk = Gtk
        self._Gdk = Gdk
        self._GLib = GLib
        self._identity: dict[str, Any] = {}

        provider = Gtk.CssProvider()
        provider.load_from_data(_ARKNIGHTS_GTK_CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        win.set_name("eda-popover")
        win.set_title("EDA BRIDGE // STAGE")
        win.set_decorated(False)
        win.set_keep_above(True)
        win.set_skip_taskbar_hint(True)
        win.set_resizable(False)
        win.set_default_size(520, 122)
        win.connect("delete-event", self._on_delete)
        win.connect("key-press-event", self._on_key_press)
        self._win = win

        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        stripe = Gtk.Box()
        stripe.set_name("accent-stripe")
        outer.pack_start(stripe, False, False, 0)

        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Collapsible staged-groups list (auto-hidden when 0 groups staged)
        staged_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        staged_panel.set_name("staged-panel")
        sp_hd = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sp_hd.set_name("staged-panel-hd")
        self._staged_panel_title = Gtk.Label(label="STAGED // 已暂存 00 组")
        self._staged_panel_title.set_name("staged-panel-title")
        self._staged_panel_title.set_xalign(0.0)
        sp_hd.pack_start(self._staged_panel_title, True, True, 0)
        staged_panel.pack_start(sp_hd, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc.set_propagate_natural_height(True)
        sc.set_max_content_height(136)
        self._staged_rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        sc.add(self._staged_rows_box)
        staged_panel.pack_start(sc, False, False, 0)
        self._staged_panel = staged_panel
        col.pack_start(staged_panel, False, False, 0)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hdr.set_name("hdr-bar")
        self._badge = Gtk.Label(label="A组")
        self._badge.set_name("grp-badge")
        self._sel_lbl = Gtk.Label(label="READY")
        self._sel_lbl.set_name("sel-label")
        self._sel_lbl.set_xalign(0.0)
        self._sel_lbl.set_ellipsize(3)  # Pango.EllipsizeMode.END
        self._sel_lbl.set_max_width_chars(46)
        self._staged_lbl = Gtk.Label(label="00 STAGED")
        self._staged_lbl.set_name("staged-tag")
        hdr.pack_start(self._badge, False, False, 0)
        hdr.pack_start(self._sel_lbl, True, True, 0)
        hdr.pack_end(self._staged_lbl, False, False, 0)
        col.pack_start(hdr, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.set_name("body-box")
        entry = Gtk.Entry()
        entry.set_name("note-entry")
        entry.set_placeholder_text("输入批注… 按 Enter 加入队列（即时同步 Agent）/ Esc 取消")
        self._entry = entry
        body.pack_start(entry, False, False, 0)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._btn_clear = Gtk.Button(label="CLEAR")
        self._btn_clear.get_style_context().add_class("ak-btn")
        self._btn_clear.get_style_context().add_class("danger")
        self._btn_clear.connect("clicked", lambda *_: self._finish("clear"))
        btn_row.pack_start(self._btn_clear, False, False, 0)

        btn_quiet = Gtk.Button(label="+ 暂存")
        btn_quiet.get_style_context().add_class("ak-btn")
        btn_quiet.connect("clicked", lambda *_: self._finish("stage", copy_intent="none"))
        btn_row.pack_end(btn_quiet, False, False, 0)

        btn_batch = Gtk.Button(label="CTRL+ENTER 整批")
        btn_batch.get_style_context().add_class("ak-btn")
        btn_batch.connect("clicked", lambda *_: self._finish("dispatch", copy_intent="batch"))
        btn_row.pack_end(btn_batch, False, False, 0)

        btn_stage = Gtk.Button(label="ENTER 复制本条")
        btn_stage.get_style_context().add_class("ak-btn")
        btn_stage.get_style_context().add_class("solid")
        btn_stage.connect("clicked", lambda *_: self._finish("stage", copy_intent="single"))
        btn_row.pack_end(btn_stage, False, False, 0)

        btn_cancel = Gtk.Button(label="ESC 取消")
        btn_cancel.get_style_context().add_class("ak-btn")
        btn_cancel.connect("clicked", lambda *_: self._finish("cancel"))
        btn_row.pack_end(btn_cancel, False, False, 0)

        body.pack_start(btn_row, False, False, 0)
        col.pack_start(body, True, True, 0)
        outer.pack_start(col, True, True, 0)
        win.add(outer)

        # Realize once offscreen so subsequent present() takes ~8-15 ms!
        win.show_all()
        win.hide()

    def _on_delete(self, *_args: Any) -> bool:
        self._win.hide()
        return True

    def _on_key_press(self, _widget: Any, event: Any) -> bool:
        Gdk = self._Gdk
        kv = event.keyval
        if kv == Gdk.KEY_Escape:
            self._finish("cancel")
            return True
        if kv in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if event.state & Gdk.ModifierType.CONTROL_MASK:
                self._finish("dispatch", copy_intent="batch")
            else:
                self._finish("stage", copy_intent="single")
            return True
        return False

    def _copy_clipboard(self, text: str) -> None:
        if not text:
            return
        cb = self._Gtk.Clipboard.get(self._Gdk.SELECTION_CLIPBOARD)
        cb.set_text(text, -1)
        cb.store()

    def _finish(self, action: str, *, copy_intent: str | None = None) -> None:
        note = self._entry.get_text().strip()
        self._win.hide()
        if action == "cancel":
            return
        eff_intent = (
            copy_intent
            if copy_intent is not None
            else ("batch" if action == "dispatch" else "single")
        )
        batch = commit_stage_action(
            self._identity, action=action, note=note, copy_intent=eff_intent
        )
        if batch and eff_intent in ("single", "batch"):
            clip = format_clipboard(batch, intent=eff_intent)
            if clip:
                with suppress(Exception):
                    self._copy_clipboard(clip)

    def _remove_group(self, group_id: str) -> None:
        remove_staged_group(group_id)
        self._refresh_state()

    def _refresh_state(self) -> int:
        Gtk = self._Gtk
        cur = _load_batch()
        groups = list(cur.get("groups") or []) if cur.get("state") == "staging" else []
        staged_n = len(groups)

        for child in list(self._staged_rows_box.get_children()):
            self._staged_rows_box.remove(child)
        for g in groups:
            gid = str(g.get("group_id") or "")
            g_lbl, g_detail = format_group_row_text(g)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.get_style_context().add_class("staged-row")
            b = Gtk.Label(label=g_lbl)
            b.get_style_context().add_class("staged-badge")
            d = Gtk.Label(label=g_detail)
            d.get_style_context().add_class("staged-detail")
            d.set_xalign(0.0)
            d.set_ellipsize(3)
            d.set_max_width_chars(48)
            xbtn = Gtk.Button(label="×")
            xbtn.get_style_context().add_class("staged-del")
            xbtn.set_can_focus(False)
            xbtn.connect("clicked", lambda _w, _gid=gid: self._remove_group(_gid))
            row.pack_start(b, False, False, 0)
            row.pack_start(d, True, True, 0)
            row.pack_end(xbtn, False, False, 0)
            self._staged_rows_box.pack_start(row, False, False, 0)

        label, summary = summarize_identity(self._identity, staged_n)
        self._badge.set_text(label)
        self._sel_lbl.set_text(summary)
        self._staged_lbl.set_text(f"{staged_n:02d} IN QUEUE")
        self._staged_panel_title.set_text(
            f"QUEUE // 队列已有 {staged_n:02d} 条（直接对 Agent 说话即可读取）"
        )

        self._staged_rows_box.show_all()
        self._staged_panel.set_visible(staged_n > 0)
        self._btn_clear.set_visible(staged_n > 0)
        self._win.resize(520, 122)
        return staged_n

    def schedule_show(self, identity: dict[str, Any]) -> None:
        self._GLib.idle_add(self._show_now, identity)

    def _show_now(self, identity: dict[str, Any]) -> bool:
        self._identity = dict(identity)
        self._entry.set_text("")
        self._win.show_all()
        staged_n = self._refresh_state()

        # Position cleanly beside mouse cursor within monitor bounds
        with suppress(Exception):
            display = self._Gdk.Display.get_default()
            seat = display.get_default_seat()
            pointer = seat.get_pointer()
            screen, px, py = pointer.get_position()
            w = 520
            h = 128 + (min(staged_n, 4) * 32 + 26 if staged_n > 0 else 0)
            sw = screen.get_width()
            sh = screen.get_height()
            nx = max(12, min(px + 14, sw - w - 12))
            ny = max(12, min(py + 14, sh - h - 12))
            self._win.move(nx, ny)

        self._win.present_with_time(self._Gdk.CURRENT_TIME)
        self._entry.grab_focus()
        return False

    def run_mainloop(self) -> None:
        self._Gtk.main()

    def quit(self) -> None:
        self._GLib.idle_add(self._Gtk.main_quit)


# ---------------------------------------------------------------------------
# Pre-warmed Tkinter Arknights Popover (Windows / fallback)
# ---------------------------------------------------------------------------


class TkArknightsPopover:
    backend = "tk"

    def __init__(self) -> None:
        import queue
        import tkinter as tk

        self._tk = tk
        self._q: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._identity: dict[str, Any] = {}

        root = tk.Tk()
        root.title("EDA BRIDGE // STAGE")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg="#111315")
        self._root = root

        frame = tk.Frame(root, bg="#f3f4f6", bd=0)
        frame.pack(fill="both", expand=True, padx=2, pady=2)

        stripe = tk.Frame(frame, bg="#0098dc", width=4)
        stripe.pack(side="left", fill="y")

        col = tk.Frame(frame, bg="#f3f4f6")
        col.pack(side="left", fill="both", expand=True)
        self._col = col

        # Collapsible staged-groups list above header
        self._staged_panel = tk.Frame(col, bg="#eceef1")
        self._staged_panel_title = tk.Label(
            self._staged_panel,
            text="STAGED QUEUE // 已暂存 00 组",
            bg="#eceef1",
            fg="#4b5058",
            font=("Consolas", 8, "bold"),
            anchor="w",
            padx=10,
            pady=3,
        )
        self._staged_panel_title.pack(fill="x")
        self._staged_rows = tk.Frame(self._staged_panel, bg="#ffffff")
        self._staged_rows.pack(fill="x")

        hdr = tk.Frame(col, bg="#ffffff", padx=10, pady=6)
        hdr.pack(fill="x")
        self._hdr = hdr
        self._badge = tk.Label(
            hdr,
            text="A组",
            bg="#111315",
            fg="#ffffff",
            font=("Consolas", 9, "bold"),
            padx=6,
            pady=1,
        )
        self._badge.pack(side="left")
        self._sel_lbl = tk.Label(
            hdr, text="READY", bg="#ffffff", fg="#111315", font=("Segoe UI", 9, "bold"), padx=8
        )
        self._sel_lbl.pack(side="left", fill="x", expand=True)
        self._staged_lbl = tk.Label(
            hdr, text="00 STAGED", bg="#ffffff", fg="#0098dc", font=("Consolas", 9, "bold")
        )
        self._staged_lbl.pack(side="right")

        body = tk.Frame(col, bg="#f3f4f6", padx=10, pady=8)
        body.pack(fill="both", expand=True)
        self._entry = tk.Entry(
            body, bg="#ffffff", fg="#111315", relief="solid", bd=1, font=("Segoe UI", 10)
        )
        self._entry.pack(fill="x", ipady=5, pady=(0, 8))
        self._entry.bind("<Escape>", lambda _e: self._finish("cancel"))
        self._entry.bind("<Return>", lambda _e: self._finish("stage", copy_intent="single"))
        self._entry.bind(
            "<Control-Return>", lambda _e: self._finish("dispatch", copy_intent="batch")
        )

        btns = tk.Frame(body, bg="#f3f4f6")
        btns.pack(fill="x")
        self._btn_clear = tk.Button(
            btns,
            text="CLEAR",
            bg="#ffffff",
            fg="#b91c1c",
            relief="solid",
            bd=1,
            font=("Consolas", 8, "bold"),
            command=lambda: self._finish("clear"),
        )
        self._btn_clear.pack(side="left")
        tk.Button(
            btns,
            text="ENTER 复制本条",
            bg="#111315",
            fg="#ffffff",
            relief="solid",
            bd=1,
            font=("Consolas", 8, "bold"),
            padx=8,
            command=lambda: self._finish("stage", copy_intent="single"),
        ).pack(side="right")
        tk.Button(
            btns,
            text="CTRL+ENTER 整批",
            bg="#ffffff",
            fg="#0098dc",
            relief="solid",
            bd=1,
            font=("Consolas", 8, "bold"),
            padx=8,
            command=lambda: self._finish("dispatch", copy_intent="batch"),
        ).pack(side="right", padx=4)
        tk.Button(
            btns,
            text="+暂存",
            bg="#ffffff",
            fg="#111315",
            relief="solid",
            bd=1,
            font=("Consolas", 8, "bold"),
            padx=6,
            command=lambda: self._finish("stage", copy_intent="none"),
        ).pack(side="right", padx=4)
        tk.Button(
            btns,
            text="ESC 取消",
            bg="#ffffff",
            fg="#111315",
            relief="solid",
            bd=1,
            font=("Consolas", 8, "bold"),
            padx=8,
            command=lambda: self._finish("cancel"),
        ).pack(side="right", padx=4)

        root.withdraw()

    def _finish(self, action: str, *, copy_intent: str | None = None) -> None:
        note = (
            self._entry.get_text().strip()
            if hasattr(self._entry, "get_text")
            else self._entry.get().strip()
        )
        self._root.withdraw()
        if action == "cancel":
            return
        eff_intent = (
            copy_intent
            if copy_intent is not None
            else ("batch" if action == "dispatch" else "single")
        )
        batch = commit_stage_action(
            self._identity, action=action, note=note, copy_intent=eff_intent
        )
        if batch and eff_intent in ("single", "batch"):
            clip = format_clipboard(batch, intent=eff_intent)
            if clip:
                with suppress(Exception):
                    self._root.clipboard_clear()
                    self._root.clipboard_append(clip)
                    self._root.update_idletasks()

    def _remove_group(self, group_id: str) -> None:
        remove_staged_group(group_id)
        self._refresh_state()

    def _refresh_state(self) -> int:
        tk = self._tk
        cur = _load_batch()
        groups = list(cur.get("groups") or []) if cur.get("state") == "staging" else []
        staged_n = len(groups)
        for child in list(self._staged_rows.winfo_children()):
            child.destroy()
        for g in groups[:5]:
            gid = str(g.get("group_id") or "")
            g_lbl, g_detail = format_group_row_text(g)
            r = tk.Frame(self._staged_rows, bg="#ffffff", padx=10, pady=3)
            r.pack(fill="x")
            tk.Label(
                r,
                text=g_lbl,
                bg="#ffffff",
                fg="#b45309",
                relief="solid",
                bd=1,
                font=("Consolas", 8, "bold"),
                padx=4,
            ).pack(side="left")
            tk.Label(
                r,
                text=g_detail[:54],
                bg="#ffffff",
                fg="#111315",
                font=("Segoe UI", 8),
                anchor="w",
                padx=6,
            ).pack(side="left", fill="x", expand=True)
            tk.Button(
                r,
                text="×",
                bg="#ffffff",
                fg="#7c828c",
                relief="solid",
                bd=1,
                font=("Consolas", 8, "bold"),
                padx=3,
                command=lambda _gid=gid: self._remove_group(_gid),
            ).pack(side="right")

        label, summary = summarize_identity(self._identity, staged_n)
        self._badge.config(text=label)
        self._sel_lbl.config(text=summary[:58])
        self._staged_lbl.config(text=f"{staged_n:02d} IN QUEUE")
        self._staged_panel_title.config(
            text=f"QUEUE // 队列已有 {staged_n:02d} 条（直接对 Agent 说话即可读取）"
        )
        if staged_n > 0:
            self._staged_panel.pack(fill="x", before=self._hdr)
            self._btn_clear.pack(side="left")
        else:
            self._staged_panel.pack_forget()
            self._btn_clear.pack_forget()
        return staged_n

    def schedule_show(self, identity: dict[str, Any]) -> None:
        self._q.put(identity)

    def _poll(self) -> None:
        import queue

        while True:
            try:
                item = self._q.get_nowait()
            except queue.Empty:
                break
            if item is None:
                self._root.quit()
                return
            self._identity = dict(item)
            staged_n = self._refresh_state()
            self._entry.delete(0, "end")
            px, py = self._root.winfo_pointerxy()
            h = 128 + (min(staged_n, 5) * 28 + 26 if staged_n > 0 else 0)
            self._root.geometry(f"520x{h}+{px + 14}+{py + 14}")
            self._root.deiconify()
            self._root.lift()
            self._root.focus_force()
            self._entry.focus_set()
        self._root.after(12, self._poll)

    def run_mainloop(self) -> None:
        self._root.after(12, self._poll)
        self._root.mainloop()

    def quit(self) -> None:
        self._q.put(None)


def _create_ui() -> Any:
    if os.name == "posix":
        try:
            return GtkArknightsPopover()
        except Exception:
            pass
    return TkArknightsPopover()


# ---------------------------------------------------------------------------
# Loopback TCP server + CLI entrypoint
# ---------------------------------------------------------------------------


def _run_tcp_server(
    ui: Any,
    grpc_proxy: WarmGrpcProxy,
    token: str,
    state_path: Path,
    hotkey: str | None,
) -> tuple[socket.socket, int]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)
    port = int(srv.getsockname()[1])

    _write_private_json(
        state_path,
        {
            "schema_version": 1,
            "pid": os.getpid(),
            "host": "127.0.0.1",
            "port": port,
            "token": token,
            "display": os.environ.get("DISPLAY") or "default",
            "backend": ui.backend,
            "hotkey": hotkey or None,
            "started_at": _utc_now(),
        },
    )

    def _handle(conn: socket.socket) -> None:
        with conn:
            conn.settimeout(2.0)
            chunks: list[bytes] = []
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
            raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
            if not raw:
                return
            t0 = time.perf_counter()
            try:
                msg = json.loads(raw)
                if msg.get("token") != token:
                    resp: dict[str, Any] = {"ok": False, "error": "unauthorized"}
                else:
                    cmd = str(msg.get("cmd") or "show")
                    if cmd == "ping":
                        resp = {
                            "ok": True,
                            "pid": os.getpid(),
                            "backend": ui.backend,
                            "hotkey": hotkey,
                        }
                    elif cmd == "quit":
                        resp = {"ok": True}
                        ui.quit()
                    elif cmd == "capture_and_show":
                        ident = grpc_proxy.capture(pid=msg.get("pid"))
                        ui.schedule_show(ident)
                        resp = {
                            "ok": True,
                            "capture_ms": ident.get("_capture_ms"),
                            "total_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        }
                    else:
                        ident = msg.get("identity")
                        if not isinstance(ident, dict):
                            raise ValueError("missing identity payload")
                        ui.schedule_show(ident)
                        resp = {
                            "ok": True,
                            "queued_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        }
            except Exception as exc:
                resp = {"ok": False, "error": str(exc)}
            conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))

    def _accept_loop() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            threading.Thread(target=_handle, args=(conn,), daemon=True).start()

    threading.Thread(target=_accept_loop, daemon=True).start()
    return srv, port


def _load_configured_hotkey() -> str | None:
    cfg_path = _agent_home() / "config.json"
    if cfg_path.is_file():
        with suppress(OSError, ValueError):
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            val = cfg.get("popover_hotkey")
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pre-warmed Arknights popover daemon for AEDT")
    parser.add_argument(
        "--hotkey", default=None, help="Optional AEDT-scoped hotkey, e.g. Alt+Shift+A"
    )
    parser.add_argument(
        "--grpc-python", default=None, help="Bridge Python executable for Plan 4 warm gRPC"
    )
    parser.add_argument(
        "--ansysem-root", default=None, help="ANSYSEM_ROOT261 path for Plan 4 warm gRPC"
    )
    parser.add_argument(
        "--gcc-lib", default=None, help="Optional LD_LIBRARY_PATH for Plan 4 warm gRPC"
    )
    args = parser.parse_args(argv)

    hotkey = args.hotkey if args.hotkey is not None else _load_configured_hotkey()
    extra_env: dict[str, str] = {}
    if args.ansysem_root:
        extra_env["ANSYSEM_ROOT261"] = args.ansysem_root
        extra_env["ANSYSROOT261"] = str(Path(args.ansysem_root).parent)
    if args.gcc_lib:
        extra_env["LD_LIBRARY_PATH"] = args.gcc_lib

    grpc_proxy = WarmGrpcProxy(args.grpc_python, extra_env=extra_env)
    if hotkey and args.grpc_python:
        grpc_proxy.warm_async()

    ui = _create_ui()
    token = secrets.token_hex(24)
    state_path = daemon_state_path()
    srv, _port = _run_tcp_server(ui, grpc_proxy, token, state_path, hotkey)

    watcher: X11AedtHotkeyWatcher | None = None
    if hotkey and os.name == "posix":

        def _on_hotkey(aedt_pid: int | None) -> None:
            try:
                ident = grpc_proxy.capture(pid=aedt_pid)
                ui.schedule_show(ident)
            except Exception:
                pass

        watcher = X11AedtHotkeyWatcher(hotkey, _on_hotkey)
        watcher.start()

    try:
        ui.run_mainloop()
    finally:
        if watcher:
            watcher.stop()
        grpc_proxy.close()
        with suppress(OSError):
            srv.close()
        with suppress(OSError):
            if state_path.is_file():
                info = json.loads(state_path.read_text(encoding="utf-8"))
                if info.get("pid") == os.getpid():
                    state_path.unlink()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
