"""Anti-regression guard: zero popover, hotkey daemon, zenity, or legacy token references."""

from __future__ import annotations

from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "ansysem_agent_bridge"
TEXT_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".json", ".txt"}


def test_zero_popover_hotkey_or_legacy_token_references_in_src() -> None:
    forbidden = (
        "popover_daemon",
        "XGrabKey",
        "zenity",
        "EDA_CONTEXT",
        "[@eda:S",
    )
    findings: list[tuple[str, str]] = []
    for path in sorted(SRC_ROOT.rglob("*")):
        if not path.is_file() or path.suffix.casefold() not in TEXT_SUFFIXES:
            continue
        if "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for token in forbidden:
            if token in text:
                findings.append((path.relative_to(SRC_ROOT).as_posix(), token))
    assert findings == []


def test_deleted_legacy_modules_and_private_imports_are_absent() -> None:
    deleted_files = (
        "popover_daemon.py",
        "grpc_selection_helper.py",
        "workspace.py",
        "hfss3dlayout_pyedb_adapter.py",
        "transaction.py",
        "live_patch.py",
        "experience_recipes.py",
        "layout_build.py",
        "hfss3dlayout_adapter.py",
        "capabilities.py",
        "layout_solve.py",
        "live_probe.py",
        "experience_shortcuts.py",
        "project_create.py",
        "operations.py",
        "runtime.py",
        "session_lifecycle.py",
        "aedt_addin_assets/stage_agent_selection.py",
        "aedt_addin_assets/use_current_design.py",
        "aedt_addin_assets/agent_connection_status.py",
    )
    for rel in deleted_files:
        assert not (SRC_ROOT / rel).exists(), f"Legacy file should be deleted: {rel}"
    assert not (SRC_ROOT / "experience_assets").exists()

    # No private _pid_is_alive import from eda_bridge_runtime anywhere in src/
    for path in sorted(SRC_ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "from eda_bridge_runtime.jobs import _pid_is_alive" not in text
        if path.name == "runtime_adapter.py":
            assert 'Path.home() / ".ansysem-agent"' not in text
