"""Install and reconcile the single Copy for AI AEDT Automation action and right-click menus."""
# ruff: noqa: E501

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import shutil
import sys
import uuid
import xml.etree.ElementTree as ET
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import avoid_home_cwd_for_pyaedt as _avoid_home_cwd_for_pyaedt

PANEL = "Panel_PyAEDT_Installer"
LEGACY_PANEL = "Panel_EDA_Agent"
LEGACY_SHARED_PANEL = "Panel_PyAEDT_Extensions"

TOOL_LABEL = "Copy for AI"
TOOL_DIRECTORY = "CopyAgentContext"
TOOLS = {
    TOOL_LABEL: "copy_agent_context.py",
}
TOOL_DIRECTORIES = {
    TOOL_LABEL: TOOL_DIRECTORY,
}
LEGACY_DIRECTORIES = (
    "StageSelectionforAgent",
    "StageAgentSelection",
    "Stage Selection for Agent",
    "UseCurrentDesignwithAgent",
    "UseCurrentDesign",
    "Use Current Design with Agent",
    "AgentConnectionStatus",
    "Agent Connection Status",
    "Copy Agent Context",
    "Copy for AI",
    "EDA Agent Menus",
)
LEGACY_BUTTON_NAMES = (
    "Stage Selection for Agent",
    "StageSelectionforAgent",
    "StageAgentSelection",
    "Use Current Design with Agent",
    "UseCurrentDesignwithAgent",
    "UseCurrentDesign",
    "Agent Connection Status",
    "AgentConnectionStatus",
    "Copy Agent Context",
    "CopyAgentContext",
    TOOL_LABEL,
)
MANIFEST = ".ansysem-agent-context.json"
OWNED_DIRECTORIES = (TOOL_DIRECTORY,)
_EXPECTED_ROOT_PY = frozenset({"run_pyaedt_toolkit_script.py"})
_EXPECTED_LIB_PY = frozenset({"copy_agent_context.py", "native_selection.py"})


def _configured_personal_lib(profile_id: str | None = None) -> Path:
    from .config import load_config

    config = load_config()
    profile_id = profile_id or config.get("default_profile")
    roots = {
        Path(record["personal_lib"]).expanduser().resolve()
        for record in config.get("context_addins", [])
        if not profile_id or record.get("profile") in (None, profile_id)
    }
    if len(roots) == 1:
        return roots.pop()
    raise ValueError(
        "Select the actual AEDT PersonalLib with --personal-lib, or provide "
        "--version, --port and --process-id from the exact live session."
    )


def _runtime_version() -> str:
    try:
        return importlib.metadata.version("eda-bridge-runtime")
    except importlib.metadata.PackageNotFoundError:
        try:
            import eda_bridge_runtime

            return str(getattr(eda_bridge_runtime, "__version__", "dev"))
        except ImportError:
            return "unknown"


def _signature() -> dict[str, Any]:
    from . import __version__

    sources = [
        Path(__file__),
        Path(__file__).with_name("aedt_context_tool.py"),
        Path(__file__).with_name("clipboard_owner.py"),
        Path(__file__).with_name("profiles.py"),
        Path(__file__).with_name("context_menu.py"),
    ]
    sources.extend(sorted(_assets_root().glob("*.py")))
    return {
        "bridge_version": __version__,
        "runtime_version": _runtime_version(),
        "python": os.path.abspath(sys.executable),
        "source_sha256": hashlib.sha256(b"".join(p.read_bytes() for p in sources)).hexdigest(),
    }


def _backup(root: Path) -> Path:
    from .config import agent_home

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    destination = agent_home(ensure=True) / "addin-backups" / stamp
    destination.mkdir(parents=True)
    project = root / "Toolkits" / "Project"
    for name in ("TabConfig.xml", MANIFEST, *OWNED_DIRECTORIES, *LEGACY_DIRECTORIES):
        path = project / name
        if path.is_dir():
            shutil.copytree(path, destination / name)
        elif path.is_file():
            shutil.copy2(path, destination / name)
    return destination


def _remember(root: Path, profile_id: str | None) -> None:
    from .config import load_config, save_config

    config = load_config()
    records = [r for r in config.get("context_addins", []) if r["personal_lib"] != str(root)]
    records.append(
        {"personal_lib": str(root), "profile": profile_id or config.get("default_profile")}
    )
    config["context_addins"] = records
    save_config(config)


def _connect_desktop(*, version: str, port: int, process_id: int):
    _avoid_home_cwd_for_pyaedt()
    import ansys.aedt.core

    return ansys.aedt.core.Desktop(
        new_desktop=False,
        version=version,
        port=port,
        aedt_process_id=process_id,
        close_on_exit=False,
    )


def _live_personal_lib(desktop: Any) -> Path:
    value = getattr(desktop, "personallib", None)
    if not value:
        raise RuntimeError("The live AEDT session did not report its PersonalLib path")
    return Path(value).expanduser().resolve()


def _assets_root() -> Path:
    return Path(__file__).parent / "aedt_addin_assets"


def _release_desktop(desktop: Any) -> None:
    if desktop is None:
        return
    release = getattr(desktop, "release_desktop", None)
    if callable(release):
        with suppress(Exception):
            release(close_projects=False, close_on_exit=False)


def _fast_copy_launcher_source(*, bridge_python: str, scope: str = "auto") -> str:
    """Embed a self-contained IronPython callback for the ribbon or one menu scope.

    AEDT only captures the selection; a detached CPython process stores the context and
    writes the clipboard. AEDT never waits for it, so the window does not freeze while
    that process starts. Stage timings and any failure go to ``logs/copy-for-ai.jsonl``.
    """
    source = (_assets_root() / "copy_launcher.py").read_text(encoding="utf-8")
    return source + f"\nrun_copy_for_ai(oDesktop, {bridge_python!r}, {scope!r})\n"


def _pyaedt_icon() -> Path:
    _avoid_home_cwd_for_pyaedt()
    import ansys.aedt.core.extensions

    icon = Path(ansys.aedt.core.extensions.__file__).parent / "images" / "large" / "pyansys.png"
    if not icon.is_file():
        raise RuntimeError(f"PyAEDT Automation icon is missing: {icon}")
    return icon


def _prune_stale_artifacts(project: Path) -> list[str]:
    """Delete stale legacy toolkit directories and removed helper scripts."""
    pruned: list[str] = []
    for legacy in LEGACY_DIRECTORIES:
        old = project / legacy
        if old.is_dir():
            shutil.rmtree(old)
            pruned.append(legacy)
    tool_dir = project / TOOL_DIRECTORY
    if tool_dir.is_dir():
        for py_file in list(tool_dir.glob("*.py")):
            if py_file.name not in _EXPECTED_ROOT_PY:
                py_file.unlink(missing_ok=True)
                pruned.append(str(py_file.relative_to(project)))
        lib_dir = tool_dir / "Lib"
        if lib_dir.is_dir():
            for py_file in list(lib_dir.glob("*.py")):
                if py_file.name not in _EXPECTED_LIB_PY:
                    py_file.unlink(missing_ok=True)
                    pruned.append(str(py_file.relative_to(project)))
    return pruned


def install(
    personal_lib: str | Path | None = None,
    *,
    version: str | None = None,
    port: int | None = None,
    process_id: int | None = None,
    profile_id: str | None = None,
    aedt_root: str | Path | None = None,
) -> dict[str, Any]:
    live_args = (version, port, process_id)
    if any(value is not None for value in live_args) and not all(
        value is not None for value in live_args
    ):
        raise ValueError("version, port, and process_id must be provided together")
    resolved_personal_lib = Path(personal_lib).expanduser().resolve() if personal_lib else None
    resolved_aedt_root = Path(aedt_root).expanduser().resolve() if aedt_root is not None else None
    _avoid_home_cwd_for_pyaedt()
    try:
        from ansys.aedt.core.extensions.customize_automation_tab import add_script_to_menu
    except ImportError as exc:
        raise RuntimeError("PyAEDT is required to install the AEDT Context Add-in") from exc
    desktop = None
    if all(value is not None for value in live_args):
        desktop = _connect_desktop(version=str(version), port=int(port), process_id=int(process_id))
    try:
        root = (
            resolved_personal_lib
            if resolved_personal_lib is not None
            else _live_personal_lib(desktop)
            if desktop
            else _configured_personal_lib(profile_id)
        )
        if desktop and resolved_personal_lib is not None and root != _live_personal_lib(desktop):
            raise ValueError(
                f"Explicit PersonalLib {root} does not match live AEDT PersonalLib "
                f"{_live_personal_lib(desktop)}"
            )
        backup = _backup(root)
        project = root / "Toolkits" / "Project"
        previous_manifest: dict[str, Any] = {}
        with suppress(OSError, ValueError):
            previous_manifest = json.loads((project / MANIFEST).read_text(encoding="utf-8"))
        _remove_owned_buttons(root, panels=(PANEL, LEGACY_PANEL, LEGACY_SHARED_PANEL))
        installed = []
        for name, asset in TOOLS.items():
            ok = add_script_to_menu(
                TOOL_DIRECTORIES[name],
                script_file=str(_assets_root() / asset),
                icon_file=str(_pyaedt_icon()),
                product="Project",
                copy_to_personal_lib=True,
                panel=PANEL,
                personal_lib=str(root),
                odesktop=desktop.odesktop if desktop else None,
            )
            if not ok:
                raise RuntimeError(f"PyAEDT did not install Context Add-in action: {name}")
            installed.append(name)
        # Linux AEDT treats spaces in toolkit script paths as argument separators:
        # keep the whitespace-free directory (CopyAgentContext) and display "Copy for AI".
        tab_config = project / "TabConfig.xml"
        tree = ET.parse(tab_config)
        for button in tree.iter("button"):
            for label, directory in TOOL_DIRECTORIES.items():
                if button.get("label") == directory:
                    button.set("label", label)
        tree.write(tab_config, encoding="utf-8", xml_declaration=True)

        tool_dir = project / TOOL_DIRECTORY
        lib_dir = tool_dir / "Lib"
        lib_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_assets_root() / "native_selection.py", lib_dir / "native_selection.py")
        (tool_dir / "run_pyaedt_toolkit_script.py").write_text(
            _fast_copy_launcher_source(bridge_python=os.path.abspath(sys.executable)),
            encoding="utf-8",
        )

        from . import context_menu

        menu = context_menu.install(
            root,
            desktop=desktop,
            registration=previous_manifest.get("right_click"),
            backup=backup,
            aedt_root=resolved_aedt_root,
        )
        pruned = _prune_stale_artifacts(project)
        if desktop:
            desktop.odesktop.RefreshToolkitUI()
        checksums = {
            str(path.relative_to(project)): hashlib.sha256(path.read_bytes()).hexdigest()
            for name in OWNED_DIRECTORIES
            for path in sorted((project / name).rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
        }
        manifest = {"schema_version": 2, **_signature(), "files": checksums, "right_click": menu}
        (project / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        _remember(root, profile_id)
        verified = status(root)
        if verified["automation_status"] != "ready":
            raise RuntimeError(
                f"Context Add-in registration failed verification: {verified['actions']}"
            )
        return {
            "status": verified["status"],
            "personal_lib": str(root),
            "installed": installed,
            "pruned": pruned,
            "refresh_required": desktop is None,
            "live_session": bool(desktop),
            "backup": str(backup),
            "verification": verified,
            "right_click": verified["right_click"],
        }
    finally:
        _release_desktop(desktop)


def status(personal_lib: str | Path | None = None) -> dict[str, Any]:
    if personal_lib is None:
        try:
            personal_lib = _configured_personal_lib()
        except ValueError:
            return {"status": "not_configured", "personal_lib": None, "actions": {}}
    root = Path(personal_lib).expanduser().resolve()
    project_root = root / "Toolkits" / "Project"
    tab_config = project_root / "TabConfig.xml"
    buttons: list[ET.Element] = []
    with suppress(OSError, ET.ParseError):
        buttons = list(ET.parse(tab_config).iter("button"))
    actions = {
        name: {
            "directory_present": (project_root / TOOL_DIRECTORIES[name]).is_dir(),
            "menu_registered": sum(node.get("label") == name for node in buttons) == 1
            and any(
                node.get("label") == name
                and node.get("script") == f"{TOOL_DIRECTORIES[name]}/run_pyaedt_toolkit_script"
                for node in buttons
            ),
            "script_present": (project_root / TOOL_DIRECTORIES[name] / "Lib" / asset).is_file(),
            "launcher_present": (
                project_root / TOOL_DIRECTORIES[name] / "run_pyaedt_toolkit_script.py"
            ).is_file(),
        }
        for name, asset in TOOLS.items()
    }
    manifest: dict[str, Any] = {}
    with suppress(OSError, ValueError):
        loaded = json.loads((project_root / MANIFEST).read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            manifest = loaded
    current = bool(manifest) and all(manifest.get(k) == v for k, v in _signature().items())
    intact = _files_intact(project_root, manifest.get("files"))
    stale_dirs_present = any((project_root / d).exists() for d in LEGACY_DIRECTORIES)
    ready = (
        all(all(checks.values()) for checks in actions.values())
        and current
        and intact
        and not stale_dirs_present
    )
    from . import context_menu

    menu = context_menu.status(manifest.get("right_click"))
    automation_status = "ready" if ready else "repair_required" if manifest else "not_installed"
    return {
        "status": automation_status
        if not ready or menu["status"] == "ready"
        else "attention_required",
        "automation_status": automation_status,
        "verification_scope": "installation_files",
        "ui_visibility": "not_checked",
        "right_click": menu,
        "personal_lib": str(root),
        "tab_config_present": tab_config.is_file(),
        "actions": actions,
        "runtime_current": current,
        "files_intact": intact,
    }


def _files_intact(project: Path, files: Any) -> bool:
    if not isinstance(files, dict) or not files:
        return False
    for name, digest in files.items():
        if not isinstance(name, str) or not name:
            return False
        relative = Path(name)
        if (
            relative.is_absolute()
            or not relative.parts
            or ".." in relative.parts
            or relative.parts[0] not in OWNED_DIRECTORIES
        ):
            return False
        path = project / relative
        try:
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                return False
        except OSError:
            return False
    return True


def configured_status(profile_id: str | None = None) -> dict[str, Any]:
    from .config import load_config

    records = [
        r
        for r in load_config().get("context_addins", [])
        if not profile_id or r.get("profile") in (None, profile_id)
    ]
    installations = [status(r["personal_lib"]) for r in records]
    return {
        "status": "ready"
        if installations and all(i["status"] == "ready" for i in installations)
        else "attention_required",
        "installations": installations,
        "repair_command": (
            "ansysem-agent --profile <profile> doctor --repair --personal-lib <PersonalLib>"
        ),
    }


def reconcile_configured(profile_id: str | None = None) -> dict[str, Any]:
    """Refresh only previously configured add-ins after a package/environment upgrade."""
    from .config import load_config

    results = []
    for record in load_config().get("context_addins", []):
        if profile_id and record.get("profile") not in (None, profile_id):
            continue
        observed = status(record["personal_lib"])
        if (
            observed.get("automation_status") != "ready"
            or observed.get("right_click", {}).get("status") == "repair_required"
        ):
            observed = install(record["personal_lib"], profile_id=record.get("profile"))
        results.append(observed)
    return {
        "status": "ready"
        if results and all(r["status"] == "ready" for r in results)
        else "attention_required"
        if results
        else "not_configured",
        "installations": results,
    }


def refresh(*, version: str, port: int, process_id: int) -> dict[str, Any]:
    desktop = _connect_desktop(version=version, port=port, process_id=process_id)
    try:
        desktop.odesktop.RefreshToolkitUI()
        root = _live_personal_lib(desktop)
        manifest_path = root / "Toolkits" / "Project" / MANIFEST
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            menu = manifest.get("right_click", {})
            if menu.get("name") and menu.get("status") != "permission_denied":
                previous = str(desktop.odesktop.GetCustomMenuSet())
                try:
                    desktop.odesktop.SetCustomMenuSet("Default")
                    desktop.odesktop.SetCustomMenuSet(menu["name"])
                except Exception:
                    with suppress(Exception):
                        desktop.odesktop.SetCustomMenuSet(previous)
                    raise
                if str(desktop.odesktop.GetCustomMenuSet()) != menu["name"]:
                    with suppress(Exception):
                        desktop.odesktop.SetCustomMenuSet(previous)
                    raise RuntimeError("AEDT did not reload the Agent context menu")
                menu["activation_required"] = False
                manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return {
            "status": "ready",
            "version": version,
            "port": port,
            "process_id": process_id,
            "personal_lib": str(root),
            "refreshed": True,
        }
    finally:
        _release_desktop(desktop)


def uninstall(
    personal_lib: str | Path | None = None,
    *,
    version: str | None = None,
    port: int | None = None,
    process_id: int | None = None,
) -> dict[str, Any]:
    from .config import load_config, save_config

    live_args = (version, port, process_id)
    if any(value is not None for value in live_args) and not all(
        value is not None for value in live_args
    ):
        raise ValueError("version, port, and process_id must be provided together")
    desktop = None
    if all(value is not None for value in live_args):
        desktop = _connect_desktop(version=str(version), port=int(port), process_id=int(process_id))
    try:
        root = (
            Path(personal_lib).expanduser().resolve()
            if personal_lib
            else _live_personal_lib(desktop)
            if desktop
            else _configured_personal_lib()
        )
        backup = _backup(root)
        project_root = root / "Toolkits" / "Project"
        from . import context_menu

        right_click_warning: str | None = None
        with suppress(FileNotFoundError):
            manifest = json.loads((project_root / MANIFEST).read_text(encoding="utf-8"))
            try:
                context_menu.uninstall(manifest.get("right_click"), backup=backup, desktop=desktop)
            except PermissionError as exc:
                right_click_warning = f"Could not update read-only AEDT menu directory: {exc}"
        removed = []
        _remove_owned_buttons(root, panels=(PANEL, LEGACY_PANEL, LEGACY_SHARED_PANEL))
        for name in (*OWNED_DIRECTORIES, *LEGACY_DIRECTORIES):
            owned = project_root / name
            if owned.is_dir():
                shutil.rmtree(owned)
                removed.append(name)
        (project_root / MANIFEST).unlink(missing_ok=True)
        config = load_config()
        config["context_addins"] = [
            record
            for record in config.get("context_addins", [])
            if Path(record["personal_lib"]).expanduser().resolve() != root
        ]
        save_config(config)
        result: dict[str, Any] = {
            "status": "removed",
            "personal_lib": str(root),
            "removed": removed,
            "backup": str(backup),
        }
        if right_click_warning:
            result["right_click_warning"] = right_click_warning
        return result
    finally:
        _release_desktop(desktop)


def _remove_owned_buttons(root: Path, *, panels: tuple[str, ...]) -> None:
    del panels
    tab_config = root / "Toolkits" / "Project" / "TabConfig.xml"
    if not tab_config.is_file():
        return
    try:
        tree = ET.parse(tab_config)
    except (OSError, ET.ParseError):
        return
    owned_labels = set(LEGACY_BUTTON_NAMES)
    owned_prefixes = tuple(f"{d}/" for d in (*OWNED_DIRECTORIES, *LEGACY_DIRECTORIES))
    xml_root = tree.getroot()
    changed = False
    for parent in xml_root.iter():
        for child in list(parent):
            if child.tag != "button":
                continue
            label = child.get("label") or ""
            script = child.get("script") or ""
            if label in owned_labels or script.startswith(owned_prefixes):
                parent.remove(child)
                changed = True
    if changed:
        tree.write(tab_config, encoding="utf-8", xml_declaration=True)
