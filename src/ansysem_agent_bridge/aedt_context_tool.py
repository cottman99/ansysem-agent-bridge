"""Small PyAEDT toolkit actions for explicit, secret-free Agent context."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import agent_home, load_config
from .project_bundle import bundle_content_summary, bundle_state_revision


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _context_root() -> Path:
    path = agent_home() / "runtime" / "contexts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def vnext_staging_path() -> Path:
    path = agent_home() / "runtime" / "vnext-staging.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _load_vnext_batch(path: Path | None = None) -> dict[str, Any]:
    target = path or vnext_staging_path()
    if target.is_file():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("groups"), list):
                return data
        except (OSError, ValueError):
            pass
    return {
        "schema_version": 1,
        "batch_id": "batch_" + hashlib.sha256(_utc_now().encode("utf-8")).hexdigest()[:12],
        "state": "staging",
        "groups": [],
        "updated_at": _utc_now(),
    }


def _group_label_for_index(idx: int) -> str:
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    letter = letters[idx] if idx < len(letters) else f"G{idx + 1}"
    return f"{letter}组"


def format_vnext_batch_clipboard(batch: dict[str, Any]) -> str:
    """Format a compact, pasteable summary for Codex CLI / Claude Code / offline web LLMs."""
    groups = batch.get("groups") or []
    if not groups:
        return ""
    lines = [f"[EDA Staged Batch {batch.get('batch_id', '')} | Ansys AEDT]"]
    for g in groups:
        sel = g.get("selection") or []
        names = [str(s.get("name") or s.get("id") or s.get("path") or "") for s in sel[:6]]
        sel_str = ", ".join(n for n in names if n) or "active design"
        note = str(g.get("note") or "").strip()
        line = f"- {g.get('label', 'Group')} ({g.get('cellview', '')} [{sel_str}])"
        if note:
            line += f": {note}"
        lines.append(line)
    lines.append("(Call eda.context to inspect exact objects & bundle SHA-256 fingerprints.)")
    return "\n".join(lines)


def stage_selection_to_vnext(
    identity: dict[str, Any],
    *,
    note: str = "",
    dispatch: bool = False,
    clear: bool = False,
    staging_path: Path | None = None,
) -> dict[str, Any]:
    """Append an AEDT canvas/tree selection group into vnext-staging.json for SSE/MCP sync."""
    target = staging_path or vnext_staging_path()
    prev = _load_vnext_batch(target)
    prev_history = list(prev.get("history") or [])
    if clear:
        empty = {
            "schema_version": 1,
            "batch_id": "batch_" + hashlib.sha256(_utc_now().encode("utf-8")).hexdigest()[:12],
            "state": "staging",
            "groups": [],
            "history": prev_history,
            "updated_at": _utc_now(),
        }
        _write_private_json(target, empty)
        return empty

    batch = prev
    if batch.get("state") in {"dispatched", "consumed"}:
        batch = {
            "schema_version": 1,
            "batch_id": "batch_" + hashlib.sha256(_utc_now().encode("utf-8")).hexdigest()[:12],
            "state": "staging",
            "groups": [],
            "history": prev_history,
            "updated_at": _utc_now(),
        }
    else:
        batch.setdefault("history", prev_history)

    sel = identity.get("selection") or {}
    items: list[dict[str, Any]] = []
    if isinstance(sel.get("hierarchy"), list) and sel["hierarchy"]:
        for name in sel["hierarchy"][:32]:
            items.append({"name": str(name), "type": "canvas_object"})
    elif isinstance(sel.get("objects"), list) and sel["objects"]:
        for name in sel["objects"][:32]:
            items.append({"name": str(name), "type": "canvas_object"})
    elif isinstance(sel.get("items"), list) and sel["items"]:
        for item in sel["items"][:32]:
            items.append({"name": str(item.get("name") or ""), "path": item.get("path")})
    elif isinstance(sel.get("path"), list) and sel["path"]:
        items.append({"name": str(sel["path"][-1]), "path": list(sel["path"])})

    binding = _content_binding(identity)
    fp = f"sha256:{binding['bundle_sha256']}" if binding and binding.get("bundle_sha256") else ""
    cellview = ":".join(
        p for p in (str(identity.get("project_name") or ""), str(identity.get("design") or "")) if p
    )
    groups = list(batch.get("groups") or [])
    group_idx = len(groups)
    gid_hash = hashlib.sha256((_utc_now() + cellview).encode()).hexdigest()[:8]
    group = {
        "group_id": f"grp_{group_idx + 1}_{gid_hash}",
        "label": _group_label_for_index(group_idx),
        "eda": "ansysem",
        "workspace": str(identity.get("project") or ""),
        "cellview": cellview,
        "cellview_fingerprint": fp,
        "selection": items,
        "note": str(note or "").strip(),
        "created_at": _utc_now(),
    }
    groups.append(group)
    batch["groups"] = groups
    batch["state"] = "dispatched" if dispatch else "staging"
    batch["updated_at"] = _utc_now()
    _write_private_json(target, batch)
    return batch


def delete_aedt_staged_group(
    group_id: str, *, staging_path: Path | None = None
) -> dict[str, Any]:
    """Remove a single unstaged group by group_id from vnext-staging.json."""
    target = staging_path or vnext_staging_path()
    batch = _load_vnext_batch(target)
    groups = list(batch.get("groups") or [])
    batch["groups"] = [g for g in groups if str(g.get("group_id") or "") != str(group_id)]
    batch["updated_at"] = _utc_now()
    _write_private_json(target, batch)
    return batch


def dispatch_aedt_batch(*, staging_path: Path | None = None) -> dict[str, Any]:
    """Mark all currently staged AEDT groups as dispatched and copy summary to clipboard."""
    target = staging_path or vnext_staging_path()
    batch = _load_vnext_batch(target)
    if not batch.get("groups"):
        return batch
    batch["state"] = "dispatched"
    batch["dispatched_at"] = _utc_now()
    batch["updated_at"] = _utc_now()
    _write_private_json(target, batch)
    clip = format_vnext_batch_clipboard(batch)
    if clip:
        with suppress(Exception):
            _copy_text(clip)
    return batch


def record_aedt_execution(
    patch_id: str,
    *,
    status: str,
    summary: str = "",
    cellview: str = "",
    elapsed_ms: float | None = None,
    error: str = "",
    groups: list[dict[str, Any]] | None = None,
    staging_path: Path | None = None,
    max_history: int = 20,
) -> dict[str, Any]:
    """Record live AEDT job / copy_solve execution status for the right-side Agent panel."""
    target = staging_path or vnext_staging_path()
    batch = _load_vnext_batch(target)
    history = list(batch.get("history") or [])
    now = _utc_now()
    pid = str(patch_id or "").strip() or f"aedt-{hashlib.sha256(now.encode()).hexdigest()[:8]}"
    existing = next((item for item in history if item.get("patch_id") == pid), None)
    if existing is not None:
        existing["status"] = str(status)
        if summary:
            existing["summary"] = str(summary)[:240]
        if cellview:
            existing["cellview"] = str(cellview)
        if elapsed_ms is not None:
            existing["elapsed_ms"] = round(float(elapsed_ms), 3)
        existing["error"] = str(error or "")[:400]
        if groups is not None:
            existing["group_labels"] = [
                str(g.get("label") or "") for g in groups if isinstance(g, dict) and g.get("label")
            ]
        existing["updated_at"] = now
    else:
        history.insert(
            0,
            {
                "patch_id": pid,
                "status": str(status),
                "summary": str(summary or "AEDT Copy-Solve")[:240],
                "cellview": str(cellview or ""),
                "elapsed_ms": round(float(elapsed_ms), 3) if elapsed_ms is not None else None,
                "error": str(error or "")[:400],
                "group_labels": [
                    str(g.get("label") or "")
                    for g in (groups or [])
                    if isinstance(g, dict) and g.get("label")
                ],
                "created_at": now,
                "updated_at": now,
            },
        )
        del history[max(1, int(max_history)) :]
    batch["history"] = history
    batch["updated_at"] = now
    _write_private_json(target, batch)
    return batch


def _ensure_tcl_tk_env() -> None:
    """Repair broken build-machine TCL_LIBRARY / TK_LIBRARY paths (e.g. Linux AEDT runpython)."""
    if os.name == "nt":
        return
    tcl_env = os.environ.get("TCL_LIBRARY")
    if not (tcl_env and Path(tcl_env, "init.tcl").is_file()):
        for candidate in (
            Path(sys.prefix) / "lib" / "tcl8.6",
            Path(sys.base_prefix) / "lib" / "tcl8.6",
            Path("/usr/share/tcl8.6"),
            Path("/usr/lib64/tcl8.6"),
            Path("/usr/lib/tcl8.6"),
        ):
            if (candidate / "init.tcl").is_file():
                os.environ["TCL_LIBRARY"] = str(candidate)
                break
    if not (os.environ.get("TK_LIBRARY") and Path(os.environ["TK_LIBRARY"], "tk.tcl").is_file()):
        for candidate in (
            Path(sys.prefix) / "lib" / "tk8.6",
            Path(sys.base_prefix) / "lib" / "tk8.6",
            Path("/usr/share/tk8.6"),
            Path("/usr/lib64/tk8.6"),
            Path("/usr/lib/tk8.6"),
        ):
            if (candidate / "tk.tcl").is_file():
                os.environ["TK_LIBRARY"] = str(candidate)
                break


def _show_zenity_staging_dialog(
    *, label: str, summary: str, staged_n: int
) -> dict[str, Any] | None:
    """Linux GTK fallback via zenity when tkinter/Qt is unavailable on RHEL/Rocky."""
    zenity = shutil.which("zenity")
    if not zenity or not os.environ.get("DISPLAY"):
        return None
    safe_summary = summary.replace("_", "__")
    cmd = [
        zenity,
        "--entry",
        "--no-markup",
        f"--title=EDA vNext · {label}（已暂存 {staged_n} 组）",
        f"--text={label} · {safe_summary}\n输入批注后点击「提交全部」或「暂存本组继续选」：",
        "--ok-label=提交全部",
        "--cancel-label=取消",
        "--extra-button=暂存本组",
    ]
    if staged_n > 0:
        cmd.append("--extra-button=清空队列")
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    out = (proc.stdout or "").strip()
    if proc.returncode == 0:
        return {"action": "dispatch", "note": out}
    if out == "清空队列":
        return {"action": "clear", "note": ""}
    if out.startswith("暂存本组"):
        note = out[len("暂存本组") :].strip()
        return {"action": "stage", "note": note}
    return {"action": "cancel", "note": ""}


def _show_aedt_staging_popover(
    identity: dict[str, Any], *, staging_path: Path | None = None
) -> dict[str, Any] | None:
    """Cursor-anchored staging popover matching ADS Ctrl+Shift+A multi-group UX.

    Uses tkinter (with TCL/TK env repair) and falls back cleanly to Linux zenity
    when tk8.6 is absent (e.g. Rocky/RHEL Linux AEDT runpython).
    """
    cur_batch = _load_vnext_batch(staging_path)
    staged_n = (
        len(cur_batch.get("groups") or [])
        if cur_batch.get("state") == "staging"
        else 0
    )
    label = _group_label_for_index(staged_n)
    sel = identity.get("selection") or {}
    objs = sel.get("hierarchy") or sel.get("objects") or []
    cellview = ":".join(
        p for p in (str(identity.get("project_name") or ""), str(identity.get("design") or "")) if p
    )
    summary = (
        f"{len(objs)} selected ({', '.join(str(x) for x in objs[:3])}) · {cellview}"
        if objs
        else f"active design · {cellview}"
    )

    outcome: dict[str, Any] = {"action": None, "note": ""}
    tk_ok = False
    try:
        _ensure_tcl_tk_env()
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
        tk_ok = True
    except Exception:
        tk_ok = False

    if tk_ok:
        root.title(f"EDA vNext · {label}")
        root.attributes("-topmost", True)
        px, py = root.winfo_pointerxy()
        root.geometry(f"430x190+{px + 14}+{py + 14}")
        root.minsize(380, 175)

        frame = ttk.Frame(root, padding=12)
        frame.pack(fill="both", expand=True)

        hdr = ttk.Frame(frame)
        hdr.pack(fill="x", pady=(0, 6))
        ttk.Label(hdr, text=f"{label} · {summary}", wraplength=320).pack(side="left", anchor="w")
        ttk.Label(hdr, text=f"已暂存 {staged_n} 组").pack(side="right", anchor="e")

        text = tk.Text(frame, height=4, wrap="word")
        text.pack(fill="both", expand=True, pady=(0, 8))
        text.focus_set()

        def _finish(act: str) -> None:
            outcome["action"] = act
            outcome["note"] = text.get("1.0", "end").strip()
            root.destroy()

        def _on_key(ev: Any) -> str | None:
            if ev.keysym == "Escape":
                _finish("cancel")
                return "break"
            if ev.keysym in ("Return", "KP_Enter"):
                if ev.state & 0x4:  # Control
                    _finish("dispatch")
                    return "break"
                if ev.state & 0x1:  # Shift -> newline
                    return None
                _finish("stage")
                return "break"
            return None

        text.bind("<KeyPress>", _on_key)

        btns = ttk.Frame(frame)
        btns.pack(fill="x")
        if staged_n > 0:
            ttk.Button(btns, text="清空队列", command=lambda: _finish("clear")).pack(side="left")
        ttk.Button(btns, text="提交全部 (Ctrl+Enter)", command=lambda: _finish("dispatch")).pack(
            side="right"
        )
        ttk.Button(btns, text="暂存本组 (Enter)", command=lambda: _finish("stage")).pack(
            side="right", padx=6
        )
        ttk.Button(btns, text="取消 (Esc)", command=lambda: _finish("cancel")).pack(side="right")

        root.mainloop()
    else:
        fallback = _show_zenity_staging_dialog(label=label, summary=summary, staged_n=staged_n)
        # No interactive GUI toolkit available: safely stage & dispatch with clipboard summary
        outcome = fallback if fallback is not None else {"action": "dispatch", "note": ""}

    act = outcome["action"]
    if act == "clear":
        return stage_selection_to_vnext(identity, clear=True, staging_path=staging_path)
    if act == "stage":
        return stage_selection_to_vnext(
            identity, note=outcome["note"], dispatch=False, staging_path=staging_path
        )
    if act == "dispatch":
        batch = stage_selection_to_vnext(
            identity, note=outcome["note"], dispatch=True, staging_path=staging_path
        )
        clip = format_vnext_batch_clipboard(batch)
        if clip:
            with suppress(Exception):
                _copy_text(clip)
        return batch
    return None


def stage_context(
    *, show_popover: bool = True, note: str = "", dispatch: bool = False
) -> dict[str, Any] | None:
    identity = _desktop_identity()
    identity = _choose_tree_item(identity)
    if identity is None:
        return None
    store_context(identity, make_current=False)
    if show_popover:
        return _show_aedt_staging_popover(identity)
    batch = stage_selection_to_vnext(identity, note=note, dispatch=dispatch)
    if dispatch:
        clip = format_vnext_batch_clipboard(batch)
        if clip:
            with suppress(Exception):
                _copy_text(clip)
    return batch


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
        with suppress(OSError):
            os.chmod(temporary_name, 0o600)
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _desktop_identity(*, scope: str = "auto") -> dict[str, Any]:
    if not all(
        os.environ.get(name)
        for name in ("PYAEDT_DESKTOP_VERSION", "PYAEDT_PROCESS_ID", "PYAEDT_DESKTOP_PORT")
    ):
        raise RuntimeError("Run this action from the exact AEDT session's menu or Automation tab.")
    import ansys.aedt.core
    from ansys.aedt.core.extensions.misc import get_aedt_version, get_port, get_process_id

    version = get_aedt_version()
    port = get_port()
    process_id = get_process_id()
    snapshot = os.environ.pop("ANSYSEM_CONTEXT_CAPTURE", None)
    if snapshot:
        identity = json.loads(snapshot)
        if (identity.get("process_id"), identity.get("port"), identity.get("version")) != (
            process_id,
            port,
            version,
        ):
            raise RuntimeError("The menu selection belongs to a different AEDT session.")
    else:
        from .aedt_addin_assets.native_selection import capture

        desktop = ansys.aedt.core.Desktop(
            new_desktop=False,
            version=version,
            port=port,
            aedt_process_id=process_id,
            close_on_exit=False,
        )
        try:
            identity = capture(desktop.odesktop, scope)
        finally:
            desktop.release_desktop(close_projects=False, close_on_exit=False)
    identity["profile"] = os.environ.get("ANSYSEM_CONTEXT_PROFILE") or load_config().get(
        "default_profile"
    )
    return identity


def _choose_tree_item(identity: dict[str, Any]) -> dict[str, Any] | None:
    choices = identity.pop("pending_tree_choices", None)
    if choices is None:
        return identity
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title("Copy Agent Context")
    root.geometry("620x360")
    root.minsize(440, 240)
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    branch = " / ".join(identity["selection"]["path"])
    ttk.Label(frame, text=branch, wraplength=570).pack(anchor="w")
    ttk.Label(frame, text="Choose items to copy (click to select or deselect):").pack(
        anchor="w", pady=(12, 6)
    )
    items = tk.Listbox(frame, selectmode=tk.MULTIPLE, exportselection=False, activestyle="dotbox")
    for choice in choices:
        base_depth = len(identity["selection"]["path"])
        items.insert("end", " / ".join(choice["path"][base_depth:]))
    items.pack(fill="both", expand=True)
    selected = []

    def accept(_event=None):
        indexes = items.curselection()
        if indexes:
            selected.extend(choices[index] for index in indexes)
            root.destroy()

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(12, 0))
    ttk.Button(buttons, text="Select all", command=lambda: items.selection_set(0, "end")).pack(
        side="left"
    )
    ttk.Button(buttons, text="Clear", command=lambda: items.selection_clear(0, "end")).pack(
        side="left", padx=8
    )
    ttk.Button(buttons, text="Cancel", command=root.destroy).pack(side="right")
    ttk.Button(buttons, text="Copy", command=accept).pack(side="right", padx=8)
    root.bind("<Return>", accept)
    root.bind("<Escape>", lambda _event: root.destroy())
    root.mainloop()
    if not selected:
        return None
    return _apply_tree_selection(identity, selected)


def _apply_tree_selection(
    identity: dict[str, Any], selected: list[dict[str, Any]]
) -> dict[str, Any]:
    if not selected:
        raise ValueError("Select at least one item to copy.")
    _verify_tree_items(identity, [choice["path"] for choice in selected])
    identity["selection"]["items"] = [
        {"name": choice["name"], "path": list(choice["path"])} for choice in selected
    ]
    # Preserve the original single-item fields; multi-item path denotes the branch.
    if len(selected) == 1:
        identity["selection"]["path"] = list(selected[0]["path"])
        identity["selection"]["name"] = selected[0]["name"]
    identity["selection"]["chosen_by"] = "user"
    return identity


def _verify_tree_items(identity: dict[str, Any], paths: list[list[str]]) -> None:
    """Recheck every chosen path in one session before copying any of them."""
    import ansys.aedt.core

    desktop = ansys.aedt.core.Desktop(
        new_desktop=False,
        version=identity["version"],
        port=identity["port"],
        aedt_process_id=identity["process_id"],
        close_on_exit=False,
    )
    try:
        project = next(
            p
            for p in desktop.odesktop.GetProjects()
            if str(p.GetName()) == identity["project_name"]
        )
        actual_path = Path(str(project.GetPath())) / f"{identity['project_name']}.aedt"
        if actual_path.resolve() != Path(identity["project"]).resolve():
            raise ValueError("The selected project path has changed; copy its context again.")
        owner = project
        if identity.get("design"):
            owner = next(
                d
                for d in project.GetDesigns()
                if str(d.GetName()).split(";")[-1] == identity["design"]
            )
        for path in paths:
            node = owner
            for name in path[2:]:
                if name not in list(node.GetChildNames()):
                    raise ValueError("The selected item has changed; copy its context again.")
                node = node.GetChildObject(name)
    finally:
        desktop.release_desktop(close_projects=False, close_on_exit=False)


def _content_binding(identity: dict[str, Any]) -> dict[str, Any] | None:
    if not identity.get("design") or not identity.get("project"):
        return None
    project = Path(str(identity["project"])).expanduser().resolve()
    try:
        summary = bundle_content_summary(project)
        revision = bundle_state_revision(project)
    except (OSError, ValueError):
        return None
    return {
        "schema_version": 1,
        "resource_kind": "aedt-project",
        "bundle_sha256": summary["bundle_sha256"],
        "state_revision": revision,
        "project_name": str(identity["project_name"]),
        "design": str(identity["design"]),
        "version": identity.get("version"),
        "profile": identity.get("profile"),
        "display": identity.get("display"),
    }


def store_context(
    identity: dict[str, Any],
    *,
    connection_id: str | None = None,
    make_current: bool = False,
) -> str:
    from eda_bridge_runtime import EDAContext, capability_digest, stable_origin_id

    stable = json.dumps(
        {
            "process_id": identity.get("process_id"),
            "project": identity["project"],
            "design": identity["design"],
            "port": identity.get("port"),
            "target_kind": identity.get("target_kind", "design"),
            "selection": identity.get("selection", {}),
        },
        sort_keys=True,
    )
    context_id = "ctx_" + hashlib.sha256(stable.encode("utf-8")).hexdigest()[:20]
    root = _context_root()
    path = root / f"{context_id}.json"
    generation = 1
    if path.is_file():
        try:
            generation = int(json.loads(path.read_text(encoding="utf-8"))["generation"]) + 1
        except (OSError, ValueError, KeyError, TypeError):
            generation = 1
    record = {
        "schema_version": 1,
        "context_id": context_id,
        "generation": generation,
        "captured_at": identity.get("captured_at") or _utc_now(),
        "target": identity,
    }
    binding = _content_binding(identity)
    if binding is not None:
        record["binding"] = binding
    _write_private_json(path, record)
    if make_current:
        _write_private_json(root / "active.json", record)
    locator = {"context_id": context_id}
    if connection_id:
        locator["connection_id"] = connection_id
    capability_states = {name: "available" for name in ("inspect", "edit", "simulate")}
    process_id = identity.get("process_id")
    port = identity.get("port")
    live = process_id is not None
    token = EDAContext(
        eda="ansys-electronics-desktop",
        target_kind=identity.get("target_kind", "design"),
        locator=locator,
        display_name=" / ".join(identity.get("selection", {}).get("path", []))
        or ":".join(filter(None, (identity["project_name"], identity.get("design")))),
        generation=generation,
        capabilities_hint=tuple(capability_states),
        origin={"origin_id": stable_origin_id("ansys-electronics-desktop")},
        session={
            "session_id": f"aedt-{process_id}-{port}" if live else None,
            "display": identity.get("display"),
            "process_id": process_id,
            "port": port,
            "profile": identity.get("profile"),
            "state": "live" if live else "closed",
        },
        target={
            "project_name": identity["project_name"],
            "design": identity["design"],
            "version": identity.get("version"),
        },
        selection=identity.get("selection", {}),
        capabilities={
            "states": capability_states,
            "digest": capability_digest(capability_states),
        },
        freshness={
            "scope": "live" if live else "durable",
            "generation": generation,
            "captured_at": record["captured_at"],
            "state": "captured-live" if live else "reopenable",
            "expires_on": "session-restart" if live else None,
        },
    ).encode()
    return token


def capture_context(*, make_current: bool = False, copy_to_clipboard: bool = True) -> str | None:
    identity = _desktop_identity(scope="design") if make_current else _desktop_identity()
    identity = _choose_tree_item(identity)
    if identity is None:
        return None
    token = store_context(identity, make_current=make_current)
    if copy_to_clipboard:
        _copy_text(token)
        action = "selected and copied" if make_current else "copied"
        label = " / ".join(identity.get("selection", {}).get("path", []))
        if identity.get("target_kind") == "selection":
            label += "\n" + ", ".join(identity["selection"]["hierarchy"])
        _show_message(
            "EDA Agent Context", f"{label or identity['project_name']}\nContext {action}."
        )
    return token


def connection_status() -> dict[str, Any]:
    runtime = agent_home() / "runtime"
    active_path = runtime / "contexts" / "active.json"
    active = None
    if active_path.is_file():
        try:
            record = json.loads(active_path.read_text(encoding="utf-8"))
            active = {
                "project_name": record["target"].get("project_name"),
                "design": record["target"].get("design"),
                "captured_at": record.get("captured_at"),
            }
        except (OSError, ValueError, KeyError, TypeError):
            active = None
    counts: dict[str, int] = {}
    jobs = runtime / "jobs.sqlite3"
    if jobs.is_file():
        try:
            connection = sqlite3.connect(f"file:{jobs}?mode=ro", uri=True)
            counts = {
                state: count
                for state, count in connection.execute(
                    "SELECT state, COUNT(*) FROM jobs GROUP BY state"
                )
            }
            connection.close()
        except sqlite3.Error:
            counts = {"unavailable": 1}
    status = {"runtime_installed": _runtime_available(), "active_context": active, "jobs": counts}
    lines = [
        f"Runtime installed: {'yes' if status['runtime_installed'] else 'no'}",
        f"Current design: {active['project_name']}:{active['design']}"
        if active
        else "Current design: none",
        "Jobs: " + (", ".join(f"{key}={value}" for key, value in sorted(counts.items())) or "none"),
    ]
    _show_message("EDA Agent Connection Status", "\n".join(lines))
    return status


def _runtime_available() -> bool:
    try:
        import eda_bridge_runtime  # noqa: F401
    except ImportError:
        return False
    return True


def _copy_text(text: str) -> None:
    if os.name != "nt":
        # X11 owns clipboard data in a live process. Destroying a Tk root here
        # loses the selection as soon as the button script exits.
        import select
        import subprocess
        import sys

        process = subprocess.Popen(
            [sys.executable, "-m", "ansysem_agent_bridge.clipboard_owner"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
        try:
            process.stdin.write(text)
            process.stdin.close()
            ready, _, _ = select.select([process.stdout], [], [], 10)
            if not ready or process.stdout.readline().strip() != "ready":
                raise RuntimeError("The desktop clipboard did not accept the context")
        except Exception:
            process.terminate()
            raise
        finally:
            process.stdout.close()
        return
    import tkinter

    root = tkinter.Tk()
    root.withdraw()
    root.clipboard_clear()
    root.clipboard_append(text)
    root.update()
    root.destroy()


def _show_message(title: str, message: str) -> None:
    try:
        import tkinter
        from tkinter import messagebox

        root = tkinter.Tk()
        root.withdraw()
        try:
            messagebox.showinfo(title, message, parent=root)
        finally:
            root.destroy()
    except Exception:
        print(f"{title}: {message}")


def _prepare_button_process(action: str) -> None:
    """Use the registered Python profile before loading AEDT or desktop libraries.

    AEDT's toolkit launcher exports its bundled Tcl paths and loader paths.
    Those paths do not describe the independently installed Bridge interpreter.
    """
    import subprocess
    import sys

    if os.environ.get("ANSYSEM_CONTEXT_BOOTSTRAPPED") == "1":
        if os.environ.get("ANSYSEM_CONTEXT_DISPLAY"):
            os.environ["DISPLAY"] = os.environ["ANSYSEM_CONTEXT_DISPLAY"]
        return
    config = load_config()
    personal_lib = os.environ.get("PYAEDT_PERSONAL_LIB")
    records = [
        record
        for record in config.get("context_addins", [])
        if personal_lib and Path(record["personal_lib"]).resolve() == Path(personal_lib).resolve()
    ]
    profile = records[0].get("profile") if len(records) == 1 else config.get("default_profile")
    if os.name != "nt":
        if os.environ.get("DISPLAY"):
            os.environ["ANSYSEM_CONTEXT_DISPLAY"] = os.environ["DISPLAY"]
        for name in ("TCL_LIBRARY", "TK_LIBRARY", "TKPATH"):
            os.environ.pop(name, None)
        # Standalone Python's copied venv launcher can lose its relative loader
        # path to Tcl/Tk. Use this interpreter's own library directory.
        library = str(Path(sys.base_prefix) / "lib")
        existing = os.environ.get("LD_LIBRARY_PATH", "")
        os.environ["LD_LIBRARY_PATH"] = library + (os.pathsep + existing if existing else "")
    os.environ["ANSYSEM_CONTEXT_BOOTSTRAPPED"] = "1"
    if profile:
        from .profiles import ensure_profile_process

        os.environ["ANSYSEM_CONTEXT_PROFILE"] = profile
        # AEDT may inherit the marker, then replace its loader paths at startup.
        os.environ.pop("ANSYSEM_ACTIVE_PROFILE", None)
        ensure_profile_process(profile, [action], module="ansysem_agent_bridge.aedt_context_tool")
    else:
        arguments = [sys.executable, "-m", "ansysem_agent_bridge.aedt_context_tool", action]
        if os.name == "nt":
            raise SystemExit(subprocess.call(arguments, creationflags=subprocess.CREATE_NO_WINDOW))
        os.execve(sys.executable, arguments, os.environ.copy())


def main(action: str) -> Any:
    _prepare_button_process(action)
    if action == "stage":
        return stage_context(show_popover=True)
    if action == "copy":
        return capture_context()
    if action == "use-current":
        return capture_context(make_current=True)
    if action == "status":
        return connection_status()
    raise ValueError(f"unsupported context action: {action}")


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
