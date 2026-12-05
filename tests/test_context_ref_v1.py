"""Anti-regression tests for fast zero-popup Copy for AI and eda.context-ref/v1."""

from __future__ import annotations

import builtins
import json
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

from ansysem_agent_bridge import aedt_context_tool
from ansysem_agent_bridge.aedt_addin_assets.native_selection import capture
from ansysem_agent_bridge.runtime_adapter import DurableAnsysService, RequestV2

MARKDOWN_LINK_RE = re.compile(r"^\[([^\]\n]+)\]\((eda://c/([a-z0-9]{6,16}))\)$")


def test_fast_capture_never_imports_pyaedt_or_hashes_aedb(tmp_path: Path, monkeypatch) -> None:
    aedt = tmp_path / "LargeBoard.aedt"
    aedt.write_text("$begin 'AnsoftProject'\n", encoding="utf-8")
    aedb = tmp_path / "LargeBoard.aedb"
    aedb.mkdir()
    (aedb / "edb.def").write_text("x" * 10000, encoding="utf-8")

    snapshot = {
        "project": str(aedt),
        "project_name": "LargeBoard",
        "design": "HFSSDesign1",
        "design_type": "HFSS",
        "version": "2026.1",
        "hostname": "lab-gpu",
        "scope": "selection",
        "editor": "3D Modeler",
        "session": {"pid": 2002, "port": 50051, "display": ":10", "session_id": "aedt-2002-50051"},
        "selection": {"source": "canvas", "objects": ["Patch1", "Feed1", "Via1", "Via2"]},
        "branch_items": [],
        "captured_at": "2026-12-05T08:01:00Z",
    }
    monkeypatch.setenv("ANSYSEM_CONTEXT_CAPTURE", json.dumps(snapshot))
    monkeypatch.setenv("ANSYSEM_AGENT_HOST_TAG", "lab-gpu")

    real_import = builtins.__import__

    def forbid_pyaedt_and_bundle_hash(name, *args, **kwargs):
        if name.startswith("ansys") or name.endswith("project_bundle"):
            raise AssertionError(f"Fast capture must not import {name!r}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", forbid_pyaedt_and_bundle_hash)

    copied: list[str] = []
    monkeypatch.setattr(aedt_context_tool, "_copy_text", copied.append)

    t0 = time.monotonic()
    record = aedt_context_tool.capture_context(copy_to_clipboard=True)
    elapsed_ms = (time.monotonic() - t0) * 1000

    assert elapsed_ms < 500
    assert record["schema"] == "eda.context-ref/v1"
    assert re.fullmatch(r"[a-z0-9]{6}", record["id"])
    assert record["uri"] == f"eda://c/{record['id']}"
    assert record["label"] == "HFSS@lab-gpu · HFSSDesign1 · Patch1,Feed1 +2"
    assert record["markdown"] == f"[{record['label']}]({record['uri']})"
    assert MARKDOWN_LINK_RE.fullmatch(record["markdown"])
    assert copied == [aedt_context_tool.format_copy_link(record["id"], record["label"])]
    assert copied[0] == (
        f"[{record['label']}](mcp-resource://eda-bridge-runtime/eda%3A%2F%2Fc%2F{record['id']})"
    )
    assert aedt_context_tool.normalize_context_id(copied[0]) == record["id"]
    assert (
        aedt_context_tool.normalize_context_id(f"@eda-bridge-runtime:eda://c/{record['id']}")
        == record["id"]
    )
    assert (
        aedt_context_tool.format_copy_link(record["id"], record["label"], fmt="eda")
        == record["markdown"]
    )
    assert aedt_context_tool.format_copy_link(record["id"], record["label"], fmt="at") == (
        f"@eda-bridge-runtime:eda://c/{record['id']}"
    )
    assert record["revision"]["kind"] == "stat_revision"
    assert record["revision"]["value"].startswith("mtime:")
    assert record["session"] == {
        "pid": 2002,
        "port": 50051,
        "display": ":10",
        "session_id": "aedt-2002-50051",
    }

    stored_path = tmp_path / "ansys-agent" / "contexts" / f"{record['id']}.json"
    assert stored_path.is_file()
    assert not list(stored_path.parent.glob("*.tmp.*"))


def test_tree_item_capture_returns_branch_scope_with_zero_popup(
    tmp_path: Path, monkeypatch
) -> None:
    class _Node:
        def __init__(self, children=None):
            self.children = children or {}

        def GetChildNames(self):
            return list(self.children)

        def GetChildObject(self, name):
            return self.children[name]

    design = _Node({"Excitations": _Node({"Port1": _Node(), "Port2": _Node()})})
    design.GetName = lambda: "0;HFSSDesign1"
    design.GetDesignType = lambda: "HFSS"
    design.GetActiveEditor = lambda: SimpleNamespace(GetEditorName=lambda: "3D Modeler")
    project = SimpleNamespace(
        GetName=lambda: "PatchAnt",
        GetPath=lambda: str(tmp_path),
        GetActiveDesign=lambda: design,
        GetDesigns=lambda: [design],
    )
    odesktop = SimpleNamespace(
        GetActiveProject=lambda: project,
        GetVersion=lambda: "2026.1.0",
        GetProcessID=lambda: 2002,
        GetGrpcServerPort=lambda: 50051,
    )

    real_import = builtins.__import__

    def forbid_tkinter(name, *args, **kwargs):
        if name.startswith("tkinter"):
            raise AssertionError("Modal tkinter popup must never be imported")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", forbid_tkinter)
    monkeypatch.delenv("ANSYSEM_AGENT_HOST_TAG", raising=False)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_CLIENT", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)

    snap = capture(odesktop, "tree:Excitations/Item")
    assert snap["scope"] == "branch"
    assert snap["branch_items"] == ["Port1", "Port2"]
    assert "pending_tree_choices" not in snap

    record = aedt_context_tool.store_context(snap)
    assert record["scope"] == "branch"
    assert record["branch_items"] == ["Port1", "Port2"]
    assert record["selection"] == []
    assert record["label"] == "HFSS · HFSSDesign1 · Excitations"
    assert MARKDOWN_LINK_RE.fullmatch(record["markdown"])


def test_atomic_write_ring_prune_and_v2_context_list_get(tmp_path: Path) -> None:
    ctx_dir = aedt_context_tool.contexts_dir(ensure=True)
    base_ns = 1_700_000_000_000_000_000
    for idx in range(225):
        cid = f"{idx:06x}"
        path = ctx_dir / f"{cid}.json"
        rec = aedt_context_tool.build_context_ref(
            {
                "project": str(tmp_path / "Demo.aedt"),
                "project_name": "Demo",
                "design": "D1",
                "design_type": "HFSS",
                "version": "2026.1",
                "scope": "design",
                "captured_at": f"2026-12-05T08:00:{idx % 60:02d}Z",
                "session": {"pid": 100, "port": 50051, "display": None},
            },
            ref_id=cid,
        )
        path.write_text(json.dumps(rec), encoding="utf-8")
        ts_ns = base_ns + idx * 1_000_000
        os.utime(path, ns=(ts_ns, ts_ns))

    # Next store triggers lazy prune (>220 -> keeps latest 200)
    newest = aedt_context_tool.store_context(
        {
            "project": str(tmp_path / "Demo.aedt"),
            "project_name": "Demo",
            "design": "D1",
            "design_type": "HFSS",
            "version": "2026.1",
            "scope": "design",
            "captured_at": "2026-12-05T09:00:00Z",
            "session": {"pid": 100, "port": 50051, "display": None},
        }
    )
    remaining = sorted(ctx_dir.glob("*.json"))
    assert len(remaining) == aedt_context_tool.CONTEXT_RETENTION_KEEP
    assert (ctx_dir / f"{newest['id']}.json").is_file()
    assert not (ctx_dir / "000000.json").exists()

    service = DurableAnsysService(tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3")
    listed = service.handle(RequestV2(operation="context.list", payload={"limit": 5}))
    assert listed.ok is True
    assert listed.data["latest_id"] == newest["id"]
    assert len(listed.data["contexts"]) == 5

    fetched = service.handle(
        RequestV2(operation="context.get", payload={"ids": [f"eda://c/{newest['id']}", "ffffff"]})
    )
    assert fetched.ok is True
    assert newest["id"] in fetched.data["contexts"]
    assert fetched.data["missing"] == ["ffffff"]
