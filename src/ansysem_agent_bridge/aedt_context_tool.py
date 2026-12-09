"""Fast zero-popup Copy for AI capture producing canonical eda.context-ref/v1 records."""

from __future__ import annotations

import html as _html
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import agent_home, avoid_home_cwd_for_pyaedt, load_config

# Wall-clock time this process reached Python, to split AEDT-side and process start-up time.
_PROCESS_STARTED_AT = time.time()

CONTEXT_REF_SCHEMA = "eda.context-ref/v1"
DEFAULT_MCP_SERVER_NAME = "eda-bridge-runtime"
DEFAULT_COPY_LINK_FORMAT = "mcp-resource"
VALID_COPY_LINK_FORMATS: tuple[str, ...] = ("mcp-resource", "eda", "at")
CONTEXT_ID_RE = re.compile(r"^[a-z0-9]{6,16}$")
_MCP_RESOURCE_LINK_RE = re.compile(
    r"^\[([^\]\n]+)\]\((mcp-resource://([^/\s)]+)/([^\s)?]+)(?:\?[^\s)]*)?)\)$"
)
_EDA_LINK_RE = re.compile(r"^\[([^\]\n]+)\]\((eda://c/([a-z0-9]{6,16}))\)$")
_MCP_RESOURCE_URI_RE = re.compile(r"\bmcp-resource://([^/\s)]+)/([^\s)?]+)(?:\?[^\s)]*)?")
_EDA_URI_RE = re.compile(r"\beda://c/([a-z0-9]{6,16})\b")
_FALSE_ENV_VALUES = frozenset({"0", "false", "no", "off"})
CONTEXT_RETENTION_KEEP = 200
CONTEXT_RETENTION_PRUNE_THRESHOLD = 220
_VALID_SCOPES = frozenset({"selection", "design", "workspace", "project", "branch", "dds"})
_FACE_RE = re.compile(r"^Face\d+$")
_EDGE_RE = re.compile(r"^Edge\d+$")
_VERTEX_RE = re.compile(r"^Vertex\d+$")
_CS_RE = re.compile(r"^(?:Global|RelativeCS\d*|FaceCS\d*|ObjectCS\d*)$")
_WIN_CLIPBOARD_RETRIES = 8
_WIN_CLIPBOARD_RETRY_SLEEP_S = 0.015


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def contexts_dir(*, ensure: bool = False) -> Path:
    path = agent_home(ensure=ensure) / "contexts"
    if ensure:
        path.mkdir(parents=True, exist_ok=True)
    return path


def format_copy_link(
    context_id: str,
    label: str,
    *,
    fmt: str | None = None,
    server_name: str | None = None,
) -> str:
    """Format a captured context link for clipboard copy across native Agent clients.

    - ``mcp-resource`` (default): ``[label](mcp-resource://<server>/eda%3A%2F%2Fc%2F<id>)``
    - ``eda``: ``[label](eda://c/<id>)``
    - ``at``: ``@<server>:eda://c/<id>``
    """
    cid = str(context_id or "").strip().lower()
    if not CONTEXT_ID_RE.fullmatch(cid):
        raise ValueError(f"Invalid context reference id: {context_id!r}")
    clean_label = _sanitize_label(label) or "AEDT"
    eff_fmt = (
        (fmt or os.environ.get("EDA_COPY_LINK_FORMAT") or DEFAULT_COPY_LINK_FORMAT).strip().lower()
    )
    if eff_fmt not in VALID_COPY_LINK_FORMATS:
        eff_fmt = DEFAULT_COPY_LINK_FORMAT
    eff_server = (
        server_name or os.environ.get("EDA_MCP_SERVER_NAME") or DEFAULT_MCP_SERVER_NAME
    ).strip() or DEFAULT_MCP_SERVER_NAME
    uri = f"eda://c/{cid}"
    if eff_fmt == "eda":
        return f"[{clean_label}]({uri})"
    if eff_fmt == "at":
        return f"@{eff_server}:{uri}"
    encoded_server = urllib.parse.quote(eff_server, safe="")
    encoded_uri = urllib.parse.quote(uri, safe="")
    return f"[{clean_label}](mcp-resource://{encoded_server}/{encoded_uri})"


def copy_html_enabled() -> bool:
    """Return True unless ``EDA_COPY_HTML`` explicitly opts out of companion HTML."""
    return os.environ.get("EDA_COPY_HTML", "").strip().lower() not in _FALSE_ENV_VALUES


def build_copy_html(copy_text: str, *, server_name: str | None = None) -> str | None:
    """Build a fallback-preserving Codex ``resourceMention`` HTML span for a copied link."""
    if not copy_html_enabled():
        return None
    raw = str(copy_text or "").strip()
    if not raw:
        return None
    eff_server = (
        server_name or os.environ.get("EDA_MCP_SERVER_NAME") or DEFAULT_MCP_SERVER_NAME
    ).strip() or DEFAULT_MCP_SERVER_NAME
    title = ""
    server = eff_server
    resource_uri = ""
    mcp_match = _MCP_RESOURCE_LINK_RE.fullmatch(raw)
    if mcp_match is not None:
        title = mcp_match.group(1).strip()
        server = urllib.parse.unquote(mcp_match.group(3)).strip() or eff_server
        resource_uri = urllib.parse.unquote(mcp_match.group(4)).strip()
    else:
        eda_match = _EDA_LINK_RE.fullmatch(raw)
        if eda_match is None:
            return None
        title = eda_match.group(1).strip()
        resource_uri = eda_match.group(2).strip()
    if not (title and server and resource_uri.startswith("eda://")):
        return None
    return (
        "<span"
        f' resource-mention-resource-uri="{_html.escape(resource_uri, quote=True)}"'
        f' resource-mention-server="{_html.escape(server, quote=True)}"'
        f' resource-mention-title="{_html.escape(title, quote=True)}"'
        ">"
        f"{_html.escape(raw, quote=False)}"
        "</span>"
    )


def _build_windows_cf_html(html_fragment: str) -> bytes:
    """Encode an HTML fragment into Microsoft's UTF-8 ``CF_HTML`` clipboard format."""
    prefix = b"<html><body><!--StartFragment-->"
    frag = html_fragment.encode("utf-8")
    suffix = b"<!--EndFragment--></body></html>"
    header_tpl = (
        "Version:0.9\r\n"
        "StartHTML:{start_html:010d}\r\n"
        "EndHTML:{end_html:010d}\r\n"
        "StartFragment:{start_frag:010d}\r\n"
        "EndFragment:{end_frag:010d}\r\n"
    )
    dummy = header_tpl.format(start_html=0, end_html=0, start_frag=0, end_frag=0).encode("ascii")
    start_html = len(dummy)
    start_frag = start_html + len(prefix)
    end_frag = start_frag + len(frag)
    end_html = end_frag + len(suffix)
    header = header_tpl.format(
        start_html=start_html,
        end_html=end_html,
        start_frag=start_frag,
        end_frag=end_frag,
    ).encode("ascii")
    return header + prefix + frag + suffix + b"\x00"


def normalize_context_id(raw: str) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    mcp_match = _MCP_RESOURCE_URI_RE.search(text)
    if mcp_match is not None:
        inner = urllib.parse.unquote(mcp_match.group(2)).strip()
        if inner.startswith("eda://c/"):
            cid = inner[len("eda://c/") :].strip().lower()
            if CONTEXT_ID_RE.fullmatch(cid):
                return cid
    uri_match = _EDA_URI_RE.search(text)
    if uri_match is not None:
        return uri_match.group(1)
    return text if CONTEXT_ID_RE.fullmatch(text) else None


def _fast_stat_revision(project_path: str | Path | None) -> dict[str, Any]:
    """Stat-only revision (single os.stat, zero .aedb directory walk or SHA-256)."""
    if project_path:
        try:
            st = os.stat(project_path)
            return {
                "kind": "stat_revision",
                "value": f"mtime:{st.st_mtime_ns}:size:{st.st_size}",
                "stat_mtime_ns": int(st.st_mtime_ns),
            }
        except OSError:
            pass
    return {
        "kind": "stat_revision",
        "value": "unsaved",
        "stat_mtime_ns": 0,
    }


def _eda_kind_and_prefix(identity: dict[str, Any]) -> tuple[str, str]:
    design_type = str(identity.get("design_type") or "").casefold()
    editor = str(
        identity.get("editor") or (identity.get("selection") or {}).get("editor") or ""
    ).casefold()
    if (
        "3d layout" in design_type
        or "planarem" in design_type
        or "hfss3dlayout" in design_type
        or editor == "layout"
    ):
        return ("hfss3dlayout", "HFSS 3D")
    if "hfss" in design_type:
        return ("hfss", "HFSS")
    return ("aedt", "AEDT")


def _resolve_host_tag(hostname: str, explicit_host_tag: str | None = None) -> str:
    if explicit_host_tag is not None:
        return explicit_host_tag.strip()
    configured = os.environ.get("ANSYSEM_AGENT_HOST_TAG", "").strip()
    if configured:
        return configured
    is_remote = bool(
        os.environ.get("SSH_CONNECTION")
        or os.environ.get("SSH_CLIENT")
        or os.environ.get("SSH_TTY")
        or os.environ.get("ANSYSEM_AGENT_REMOTE") == "1"
    )
    if is_remote and hostname:
        return hostname.split(".")[0]
    return ""


def _sanitize_label(text: str) -> str:
    return re.sub(r"[\]\r\n]+", " ", text).strip()


def _classify_selection_name(name: str) -> str:
    clean = str(name or "").strip()
    leaf = clean.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    if _FACE_RE.fullmatch(leaf):
        return "face"
    if _EDGE_RE.fullmatch(leaf):
        return "edge"
    if _VERTEX_RE.fullmatch(leaf):
        return "vertex"
    if _CS_RE.fullmatch(leaf):
        return "coordinate_system"
    return "object"


def _hierarchy_matches_object(hier: str, obj: str) -> bool:
    return hier == obj or hier.endswith("/" + obj) or hier.endswith(":" + obj)


def _normalize_selection(raw_selection: Any) -> list[dict[str, Any]]:
    if isinstance(raw_selection, list):
        items: list[dict[str, Any]] = []
        for entry in raw_selection:
            if isinstance(entry, dict) and entry.get("name"):
                item = dict(entry)
                item.setdefault("kind", _classify_selection_name(str(item["name"])))
                items.append(item)
            elif isinstance(entry, str) and entry.strip():
                clean = entry.strip()
                items.append({"name": clean, "kind": _classify_selection_name(clean)})
        return items
    if not isinstance(raw_selection, dict):
        return []
    raw_items = raw_selection.get("items")
    if isinstance(raw_items, list) and raw_items:
        return _normalize_selection(raw_items)
    objects = [str(x) for x in (raw_selection.get("objects") or []) if str(x)]
    hierarchy = [str(x) for x in (raw_selection.get("hierarchy") or []) if str(x)]
    if not objects and not hierarchy:
        return []
    if not objects:
        return [
            {
                "name": h.rsplit("/", 1)[-1],
                "kind": _classify_selection_name(h),
                **({"hierarchy": h} if "/" in h else {}),
            }
            for h in hierarchy
        ]

    result: list[dict[str, Any]] = []
    if len(objects) == len(hierarchy) and all(
        _hierarchy_matches_object(hierarchy[i], objects[i]) for i in range(len(objects))
    ):
        for obj, hier in zip(objects, hierarchy, strict=True):
            item: dict[str, Any] = {"name": obj, "kind": _classify_selection_name(obj)}
            if hier != obj:
                item["hierarchy"] = hier
            result.append(item)
        return result

    used_hier: set[int] = set()
    for obj in objects:
        item = {"name": obj, "kind": _classify_selection_name(obj)}
        matched_idx = next(
            (
                idx
                for idx, hier in enumerate(hierarchy)
                if idx not in used_hier and _hierarchy_matches_object(hier, obj)
            ),
            None,
        )
        if matched_idx is not None:
            used_hier.add(matched_idx)
            if hierarchy[matched_idx] != obj:
                item["hierarchy"] = hierarchy[matched_idx]
        result.append(item)
    for idx, hier in enumerate(hierarchy):
        if idx not in used_hier:
            leaf = hier.rsplit("/", 1)[-1]
            extra: dict[str, Any] = {"name": leaf, "kind": _classify_selection_name(hier)}
            if hier != leaf:
                extra["hierarchy"] = hier
            result.append(extra)
    return result


def build_context_ref(
    identity: dict[str, Any],
    *,
    ref_id: str | None = None,
    host_tag: str | None = None,
) -> dict[str, Any]:
    """Convert a native AEDT snapshot into a canonical eda.context-ref/v1 document."""
    cid = ref_id or secrets.token_hex(3)
    if not CONTEXT_ID_RE.fullmatch(cid):
        raise ValueError(f"Invalid context reference id: {cid!r}")
    uri = f"eda://c/{cid}"

    eda_code, eda_prefix = _eda_kind_and_prefix(identity)
    hostname = str(identity.get("hostname") or socket.gethostname())
    resolved_tag = _resolve_host_tag(hostname, explicit_host_tag=host_tag)
    eda_head = f"{eda_prefix}@{resolved_tag}" if resolved_tag else eda_prefix

    raw_scope = str(identity.get("scope") or identity.get("target_kind") or "design")
    if raw_scope in {"tree-folder", "tree-item"}:
        scope = "branch"
    elif raw_scope in _VALID_SCOPES:
        scope = raw_scope
    else:
        scope = "design"

    project_path = str(identity.get("project") or "")
    raw_session = identity.get("session") if isinstance(identity.get("session"), dict) else {}
    raw_project_name = str(
        identity.get("project_name") or raw_session.get("project_name") or ""
    ).strip()
    project_name = raw_project_name or (Path(project_path).stem if project_path else "AEDT")
    design_name = str(identity.get("design") or "").strip()
    design_or_cellview = "" if (scope == "project" or not design_name) else design_name

    raw_sel = identity.get("selection")
    selection_list = _normalize_selection(raw_sel)
    branch_items = [str(item) for item in (identity.get("branch_items") or []) if str(item)]

    editor_val = identity.get("editor")
    if not editor_val and isinstance(raw_sel, dict):
        editor_val = raw_sel.get("editor")
    editor = str(editor_val) if editor_val else None

    pid = raw_session.get("pid", identity.get("process_id"))
    raw_port = raw_session.get("port", identity.get("port"))
    port = int(raw_port) if (raw_port is not None and int(raw_port) > 0) else None
    display = raw_session.get("display", identity.get("display"))
    raw_transport = raw_session.get("transport", identity.get("transport"))
    session_id = raw_session.get("session_id")
    if not session_id and pid is not None:
        session_id = f"aedt-{int(pid)}-{port}" if port is not None else f"aedt-{int(pid)}-com"
    session: dict[str, Any] = {
        "pid": int(pid) if pid is not None else None,
        "port": port,
        "display": str(display) if display else None,
        "session_id": str(session_id) if session_id else None,
    }
    if raw_transport in {"grpc", "com"}:
        session["transport"] = str(raw_transport)
    elif pid is not None and port is None:
        session["transport"] = "com"
    raw_sess_project = str(raw_session.get("project_name") or "").strip()
    if (not project_path and raw_project_name) or raw_sess_project:
        session["project_name"] = raw_project_name or raw_sess_project

    display_target = project_name if scope == "project" else (design_name or project_name)
    if scope == "selection" and selection_list:
        names = [item["name"] for item in selection_list]
        summary = ",".join(names) if len(names) <= 3 else f"{names[0]},{names[1]} +{len(names) - 2}"
        label = f"{eda_head} · {display_target} · {summary}"
    elif scope == "branch":
        branch_name = str(identity.get("branch") or "")
        if not branch_name and isinstance(raw_sel, dict):
            path_parts = raw_sel.get("path") or []
            if path_parts:
                branch_name = str(path_parts[-1])
        branch_name = branch_name or "Branch"
        resolved_item = str(identity.get("resolved_item") or "").strip()
        if resolved_item:
            label = f"{eda_head} · {display_target} · {branch_name}/{resolved_item}"
        else:
            label = f"{eda_head} · {display_target} · {branch_name}"
    else:
        label = f"{eda_head} · {display_target}"
    label = _sanitize_label(label)
    markdown = f"[{label}]({uri})"

    record: dict[str, Any] = {
        "schema": CONTEXT_REF_SCHEMA,
        "id": cid,
        "uri": uri,
        "label": label,
        "markdown": markdown,
        "eda": eda_code,
        "eda_version": str(identity.get("version") or ""),
        "hostname": hostname,
        "captured_at": str(identity.get("captured_at") or _utc_now()),
        "scope": scope,
        "workspace_or_project": project_path,
        "design_or_cellview": design_or_cellview,
        "editor": editor,
        "session": session,
        "selection": selection_list,
        "branch_items": branch_items,
        "bbox_uu": identity.get("bbox_uu"),
        "revision": _fast_stat_revision(project_path),
    }
    if "branch_item_unresolved" in identity:
        record["branch_item_unresolved"] = bool(identity["branch_item_unresolved"])
    return record


def _write_atomic_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.parent / f"{path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        if os.name != "nt":
            with suppress(OSError):
                os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            with suppress(OSError):
                tmp.unlink()


def _prune_contexts_if_needed(root: Path) -> int:
    entries: list[tuple[int, Path]] = []
    for item in root.iterdir():
        if not item.is_file() or item.suffix != ".json":
            continue
        if not CONTEXT_ID_RE.fullmatch(item.stem):
            continue
        with suppress(OSError):
            entries.append((item.stat().st_mtime_ns, item))
    if len(entries) <= CONTEXT_RETENTION_PRUNE_THRESHOLD:
        return 0
    entries.sort(key=lambda pair: (pair[0], pair[1].name))
    to_remove = len(entries) - CONTEXT_RETENTION_KEEP
    removed = 0
    for _, target in entries[:to_remove]:
        with suppress(OSError):
            target.unlink()
            removed += 1
    return removed


def store_context(
    identity: dict[str, Any],
    *,
    host_tag: str | None = None,
) -> dict[str, Any]:
    """Mint a 6-char hex context ref, persist atomically, and lazy-prune the ring."""
    root = contexts_dir(ensure=True)
    ref_id = secrets.token_hex(3)
    for _ in range(8):
        if not (root / f"{ref_id}.json").exists():
            break
        ref_id = secrets.token_hex(3)
    record = build_context_ref(identity, ref_id=ref_id, host_tag=host_tag)
    _write_atomic_json(root / f"{ref_id}.json", record)
    _prune_contexts_if_needed(root)
    return record


def load_context_ref(raw_id: str) -> dict[str, Any] | None:
    cid = normalize_context_id(raw_id)
    if cid is None:
        return None
    path = contexts_dir(ensure=False) / f"{cid}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def list_context_refs(*, limit: int = 20) -> list[dict[str, Any]]:
    root = contexts_dir(ensure=False)
    if not root.is_dir():
        return []
    bounded = max(1, min(int(limit), CONTEXT_RETENTION_KEEP))
    candidates: list[tuple[int, Path]] = []
    for item in root.iterdir():
        if not item.is_file() or item.suffix != ".json":
            continue
        if not CONTEXT_ID_RE.fullmatch(item.stem):
            continue
        with suppress(OSError):
            candidates.append((item.stat().st_mtime_ns, item))
    candidates.sort(key=lambda pair: (pair[0], pair[1].name), reverse=True)
    records: list[dict[str, Any]] = []
    for _, path in candidates:
        if len(records) >= bounded:
            break
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(loaded, dict) and loaded.get("schema") == CONTEXT_REF_SCHEMA:
            records.append(loaded)
    records.sort(key=lambda item: str(item.get("captured_at") or ""), reverse=True)
    return records[:bounded]


def _validate_snapshot_session(identity: dict[str, Any]) -> dict[str, Any]:
    env_pid = os.environ.get("PYAEDT_PROCESS_ID")
    env_port = os.environ.get("PYAEDT_DESKTOP_PORT")
    sess = identity.get("session") if isinstance(identity.get("session"), dict) else {}
    cap_pid = sess.get("pid", identity.get("process_id"))
    cap_port = sess.get("port", identity.get("port"))
    env_port_int = int(env_port) if (env_port and env_port.lstrip("-").isdigit()) else 0
    cap_port_int = int(cap_port) if cap_port is not None else 0
    if (
        env_pid
        and cap_pid is not None
        and int(env_pid) != int(cap_pid)
        or env_port_int > 0
        and cap_port_int > 0
        and env_port_int != cap_port_int
    ):
        raise RuntimeError("The menu selection belongs to a different AEDT session.")
    return identity


def _desktop_identity(
    *,
    scope: str = "auto",
    snapshot_file: str | Path | None = None,
) -> dict[str, Any]:
    """IronPython-first identity capture: zero ansys.aedt.core import when snapshot is provided."""
    if snapshot_file is not None:
        raw = Path(snapshot_file).read_text(encoding="utf-8")
        identity = json.loads(raw)
        if not isinstance(identity, dict):
            raise RuntimeError("Invalid AEDT capture snapshot.")
        return _validate_snapshot_session(identity)

    snapshot = os.environ.pop("ANSYSEM_CONTEXT_CAPTURE", None)
    if snapshot:
        identity = json.loads(snapshot)
        if not isinstance(identity, dict):
            raise RuntimeError("Invalid AEDT capture snapshot.")
        return _validate_snapshot_session(identity)

    if not all(
        os.environ.get(name)
        for name in ("PYAEDT_DESKTOP_VERSION", "PYAEDT_PROCESS_ID", "PYAEDT_DESKTOP_PORT")
    ):
        raise RuntimeError("Run this action from the exact AEDT session's menu or Automation tab.")

    avoid_home_cwd_for_pyaedt()
    import ansys.aedt.core
    from ansys.aedt.core.extensions.misc import get_aedt_version, get_port, get_process_id

    from .aedt_addin_assets.native_selection import capture

    version = get_aedt_version()
    port = get_port()
    process_id = get_process_id()
    desktop = ansys.aedt.core.Desktop(
        new_desktop=False,
        version=version,
        port=port,
        aedt_process_id=process_id,
        close_on_exit=False,
    )
    try:
        return capture(desktop.odesktop, scope)
    finally:
        desktop.release_desktop(close_projects=False, close_on_exit=False)


def _copy_windows_clipboard(
    text: str,
    *,
    html: str | None = None,
    max_retries: int = _WIN_CLIPBOARD_RETRIES,
    retry_delay_s: float = _WIN_CLIPBOARD_RETRY_SLEEP_S,
) -> bool:
    try:
        import ctypes
        from ctypes import wintypes

        cf_unicodetext = 13
        gmem_moveable = 0x0002
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterClipboardFormatW.restype = wintypes.UINT

        def _alloc(raw: bytes) -> int:
            h = kernel32.GlobalAlloc(gmem_moveable, len(raw))
            if not h:
                return 0
            p = kernel32.GlobalLock(h)
            if not p:
                kernel32.GlobalFree(h)
                return 0
            try:
                ctypes.memmove(p, raw, len(raw))
            finally:
                kernel32.GlobalUnlock(h)
            return int(h)

        data = (text + "\0").encode("utf-16-le")
        hmem = _alloc(data)
        if not hmem:
            return False
        cf_html = 0
        hhtml = 0
        if html:
            cf_html = int(user32.RegisterClipboardFormatW("HTML Format"))
            if cf_html:
                hhtml = _alloc(_build_windows_cf_html(html))

        opened = False
        attempts = max(1, int(max_retries))
        for attempt in range(attempts):
            if user32.OpenClipboard(None):
                opened = True
                break
            if attempt + 1 < attempts:
                time.sleep(retry_delay_s)
        if not opened:
            kernel32.GlobalFree(hmem)
            if hhtml:
                kernel32.GlobalFree(hhtml)
            return False
        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(cf_unicodetext, hmem):
                kernel32.GlobalFree(hmem)
                if hhtml:
                    kernel32.GlobalFree(hhtml)
                return False
            if cf_html and hhtml and not user32.SetClipboardData(cf_html, hhtml):
                kernel32.GlobalFree(hhtml)
            return True
        finally:
            user32.CloseClipboard()
    except Exception:
        return False


def _copy_posix_clipboard(text: str, *, html: str | None = None) -> None:
    payload_bytes = text.encode("utf-8")
    if os.environ.get("WAYLAND_DISPLAY"):
        wl_copy = shutil.which("wl-copy")
        if wl_copy:
            try:
                subprocess.run(
                    [wl_copy],
                    input=payload_bytes,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    check=True,
                )
                return
            except (OSError, subprocess.SubprocessError):
                pass
    if os.environ.get("DISPLAY"):
        xclip = shutil.which("xclip")
        if xclip:
            for cmd in (
                [xclip, "-selection", "clipboard", "-t", "UTF8_STRING"],
                [xclip, "-selection", "clipboard"],
            ):
                try:
                    subprocess.run(
                        cmd,
                        input=payload_bytes,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=3,
                        check=True,
                    )
                    return
                except (OSError, subprocess.SubprocessError):
                    continue
        xsel = shutil.which("xsel")
        if xsel:
            try:
                subprocess.run(
                    [xsel, "--clipboard", "--input"],
                    input=payload_bytes,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    check=True,
                )
                return
            except (OSError, subprocess.SubprocessError):
                pass
        # Fallback: X11 owns clipboard data in a live process; clipboard_owner holds
        # both UTF-8 text and optional text/html targets.
        import select

        envelope = json.dumps({"text": text, "html": html}, ensure_ascii=False)
        process = subprocess.Popen(
            [sys.executable, "-m", "ansysem_agent_bridge.clipboard_owner", "--json"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
        try:
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(envelope)
            process.stdin.close()
            ready, _, _ = select.select([process.stdout], [], [], 3)
            if not ready or process.stdout.readline().strip() != "ready":
                raise RuntimeError("The desktop clipboard did not accept the context")
        except Exception:
            process.terminate()
            raise
        finally:
            if process.stdout is not None:
                process.stdout.close()
        return
    raise RuntimeError(
        "No Linux desktop clipboard is available "
        "(DISPLAY/WAYLAND_DISPLAY unset or clipboard tool failed)"
    )


def _is_windows() -> bool:
    return os.name == "nt"


def _copy_text(text: str) -> None:
    html = build_copy_html(text)
    if not _is_windows():
        _copy_posix_clipboard(text, html=html)
        return

    if _copy_windows_clipboard(text, html=html):
        return
    raise RuntimeError(
        f"Failed to acquire Windows clipboard after {_WIN_CLIPBOARD_RETRIES} attempts; "
        "another application may be locking it"
    )


def capture_context(
    *,
    copy_to_clipboard: bool = True,
    scope: str = "auto",
    host_tag: str | None = None,
    snapshot_file: str | Path | None = None,
) -> dict[str, Any]:
    """Capture active AEDT selection/design/branch, save context-ref/v1, and copy link."""
    started = time.perf_counter()
    identity = _desktop_identity(scope=scope, snapshot_file=snapshot_file)
    record = store_context(identity, host_tag=host_tag)
    stored = time.perf_counter()
    _COPY_STAGES["store_ms"] = round((stored - started) * 1000.0, 1)
    if copy_to_clipboard:
        link = format_copy_link(record["id"], record["label"])
        try:
            _copy_text(link)
        except Exception as exc:
            raise RuntimeError(
                f"Saved context {record['uri']} to disk, but clipboard update failed ({exc}); "
                "your clipboard may still contain previous content."
            ) from exc
        finally:
            _COPY_STAGES["clipboard_ms"] = round((time.perf_counter() - stored) * 1000.0, 1)
    else:
        _COPY_STAGES["clipboard_ms"] = 0.0
    return record


_COPY_STAGES: dict[str, Any] = {}


def _log_copy_outcome(error: BaseException | None = None) -> None:
    """Append one line per Copy for AI click: where the time went, or why it failed.

    AEDT no longer waits for this process, so this log is where a failed click shows up.
    """
    raw_t0 = os.environ.get("ANSYSEM_COPY_T0")
    if not raw_t0:
        return
    with suppress(Exception):
        t0 = float(raw_t0)
        entry: dict[str, Any] = {"at": _utc_now(), "ok": error is None}
        capture_ms = os.environ.get("ANSYSEM_COPY_CAPTURE_MS")
        if capture_ms:
            entry["aedt_capture_ms"] = float(capture_ms)
        entry["process_start_ms"] = round((_PROCESS_STARTED_AT - t0) * 1000.0, 1)
        entry.update(_COPY_STAGES)
        entry["total_ms"] = round((time.time() - t0) * 1000.0, 1)
        if error is not None:
            entry["phase"] = "clipboard" if "clipboard_ms" in _COPY_STAGES else "store"
            entry["error"] = f"{type(error).__name__}: {error}"
        logs = agent_home(ensure=True) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        with (logs / "copy-for-ai.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _prepare_button_process(
    action: str,
    *,
    snapshot_file: str | Path | None = None,
    delete_snapshot: bool = False,
) -> None:
    """Use the registered Python profile when invoked via PyAEDT's fallback launcher."""
    if os.environ.get("ANSYSEM_CONTEXT_BOOTSTRAPPED") == "1":
        if os.environ.get("ANSYSEM_CONTEXT_DISPLAY"):
            os.environ["DISPLAY"] = os.environ["ANSYSEM_CONTEXT_DISPLAY"]
        return
    resolved_snapshot = (
        Path(snapshot_file).expanduser().resolve() if snapshot_file is not None else None
    )
    forwarded = [action]
    if resolved_snapshot is not None:
        forwarded.extend(["--snapshot-file", str(resolved_snapshot)])
    if delete_snapshot:
        forwarded.append("--delete-snapshot")
    config = load_config()
    personal_lib = os.environ.get("PYAEDT_PERSONAL_LIB")
    records = [
        record
        for record in config.get("context_addins", [])
        if personal_lib and Path(record["personal_lib"]).resolve() == Path(personal_lib).resolve()
    ]
    profile = records[0].get("profile") if len(records) == 1 else config.get("default_profile")
    if os.name != "nt":
        avoid_home_cwd_for_pyaedt()
        if os.environ.get("DISPLAY"):
            os.environ["ANSYSEM_CONTEXT_DISPLAY"] = os.environ["DISPLAY"]
        for name in ("TCL_LIBRARY", "TK_LIBRARY", "TKPATH"):
            os.environ.pop(name, None)
        library = str(Path(sys.base_prefix) / "lib")
        existing = os.environ.get("LD_LIBRARY_PATH", "")
        os.environ["LD_LIBRARY_PATH"] = library + (os.pathsep + existing if existing else "")
    os.environ["ANSYSEM_CONTEXT_BOOTSTRAPPED"] = "1"
    if profile:
        from .profiles import ensure_profile_process

        os.environ["ANSYSEM_CONTEXT_PROFILE"] = profile
        os.environ.pop("ANSYSEM_ACTIVE_PROFILE", None)
        ensure_profile_process(profile, forwarded, module="ansysem_agent_bridge.aedt_context_tool")
    else:
        arguments = [sys.executable, "-m", "ansysem_agent_bridge.aedt_context_tool", *forwarded]
        if os.name == "nt":
            raise SystemExit(subprocess.call(arguments, creationflags=subprocess.CREATE_NO_WINDOW))
        os.execve(sys.executable, arguments, os.environ.copy())


def main(
    action: str = "copy",
    *,
    snapshot_file: str | Path | None = None,
    bootstrapped: bool = False,
    delete_snapshot: bool = False,
) -> dict[str, Any]:
    _COPY_STAGES.clear()
    resolved_snapshot = (
        Path(snapshot_file).expanduser().resolve() if snapshot_file is not None else None
    )
    if bootstrapped:
        os.environ["ANSYSEM_CONTEXT_BOOTSTRAPPED"] = "1"
    try:
        _prepare_button_process(
            action,
            snapshot_file=resolved_snapshot,
            delete_snapshot=delete_snapshot,
        )
        if action != "copy":
            raise ValueError(f"unsupported context action: {action}")
        try:
            record = capture_context(snapshot_file=resolved_snapshot)
        finally:
            if delete_snapshot and resolved_snapshot is not None:
                with suppress(OSError):
                    resolved_snapshot.unlink(missing_ok=True)
    except BaseException as exc:
        _log_copy_outcome(exc)
        raise
    _log_copy_outcome()
    print(format_copy_link(record["id"], record["label"]))
    return record


def _cli_main(argv: list[str] | None = None) -> dict[str, Any]:
    import argparse

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with suppress(Exception):
                reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="aedt_context_tool")
    parser.add_argument("action", nargs="?", default="copy")
    parser.add_argument("--snapshot-file", type=Path, default=None)
    parser.add_argument("--bootstrapped", action="store_true")
    parser.add_argument("--delete-snapshot", action="store_true")
    args = parser.parse_args(argv)
    return main(
        args.action,
        snapshot_file=args.snapshot_file,
        bootstrapped=args.bootstrapped,
        delete_snapshot=args.delete_snapshot,
    )


if __name__ == "__main__":
    _cli_main(sys.argv[1:])
