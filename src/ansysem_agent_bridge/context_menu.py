"""Own one additive AEDT menu set, preserving the user's previous menu set."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from contextlib import suppress
from pathlib import Path
from typing import Any

from .context_addin import _fast_copy_launcher_source

NS = "http://www.ansys.com/uiConfigMenu"
MARKER = ".eda-agent-menu.json"
MENU_LABEL = "Copy for AI"
# AEDT exposes no API for the 3D Modeler canvas right-click menu. Its documented
# per-product top menus do accept a "3d modeler" context and an accelerator, which
# gives canvas selections the same one-action copy as the project tree.
TOP_MENU_FILE = "HFSS.xml"
TOP_MENU_CONTEXT = "3d modeler"
TOP_MENU_LABEL = "EDA Agent"
TOP_MENU_ACCELERATOR = "Ctrl+Shift+C"
_OWNED_SCRIPT_TAGS = ("/EDA Agent Menus/", "/CopyAgentContext/Lib/menus/")
# AEDT accepts at most 100 custom menu entries across the active menu set.
# Keep per-design branches accurate (no dead Circuit/DRC slots on 3D HFSS)
# while covering core EM, Circuit, Maxwell, Q3D, and Icepak designs with
# headroom for pre-existing user custom menus.
DESIGN_BRANCHES: dict[str, tuple[str, ...]] = {
    "HFSS": (
        "Analysis",
        "Optimetrics",
        "Boundaries",
        "Excitations",
        "Mesh",
        "Radiation",
        "Field Overlays",
        "Results",
    ),
    "HFSS 3D Layout Design": (
        "Analysis",
        "Optimetrics",
        "Boundaries",
        "Excitations",
        "Mesh",
        "Radiation",
        "Field Overlays",
        "Results",
        "Circuit Elements",
        "Design Verification",
    ),
}
COMPACT_DESIGN_BRANCHES: dict[str, tuple[str, ...]] = {
    "Circuit Design": ("Analysis", "Optimetrics", "Results"),
    "Maxwell 3D": ("Analysis", "Boundaries", "Excitations", "Results"),
    "Maxwell 2D": ("Analysis", "Results"),
    "Q3D Extractor": ("Analysis", "Results"),
    "Icepak": ("Analysis", "Results"),
}
DESIGNS = tuple(DESIGN_BRANCHES) + tuple(COMPACT_DESIGN_BRANCHES)
DEFINITIONS = ("Materials", "Surface Materials", "Components", "Symbols", "Models", "Scripts")


def contexts():
    yield "Project", "project"
    yield "Definitions", "definitions"
    for branch in DEFINITIONS:
        yield "Definitions/" + branch, "definitions:" + branch
        yield "Definitions/" + branch + "/Item", "definitions:" + branch + "/Item"
    for design, branches in DESIGN_BRANCHES.items():
        yield design, "design"
        for branch in branches:
            yield design + "/" + branch, "tree:" + branch
            suffix = "/Report" if branch == "Results" else "/Item"
            yield design + "/" + branch + suffix, "tree:" + branch + "/Item"
            if branch == "Analysis":
                yield design + "/Analysis/Item/Item", "tree:Analysis/Item/Item"
            if branch == "Results":
                yield design + "/Results/Report/Trace", "tree:Results/Item/Item"
    for design, branches in COMPACT_DESIGN_BRANCHES.items():
        yield design, "design"
        for branch in branches:
            yield design + "/" + branch, "tree:" + branch
            if design == "Circuit Design" and branch in ("Analysis", "Results"):
                suffix = "/Report" if branch == "Results" else "/Item"
                yield design + "/" + branch + suffix, "tree:" + branch + "/Item"


def _launcher(scope: str) -> str:
    return _fast_copy_launcher_source(bridge_python=sys.executable, scope=scope)


def _owned(menu) -> bool:
    script = menu.findtext(f"{{{NS}}}ScriptPath", "")
    return any(tag in script for tag in _OWNED_SCRIPT_TAGS)


def _remove_owned_top_menu(root) -> None:
    for context in root:
        for top in list(context.findall(f"{{{NS}}}TopMenu")):
            owned = [menu for menu in top.findall(f"{{{NS}}}CustomMenu") if _owned(menu)]
            for menu in owned:
                top.remove(menu)
            if owned and len(top) == 1 and top.findtext(f"{{{NS}}}MenuName") == TOP_MENU_LABEL:
                context.remove(top)


def _install_top_menu(destination: Path, script: str) -> dict[str, Any] | None:
    """Add EDA Agent > Copy for AI (with accelerator) to the HFSS 3D Modeler menu bar."""
    path = destination / TOP_MENU_FILE
    root = (
        ET.parse(path).getroot()
        if path.exists()
        else ET.Element(f"{{{NS}}}DesignerMenu", action="useDefault")
    )
    if root.get("action") != "useDefault":
        return None  # A replacing menu set is the user's choice; leave it untouched.
    _remove_owned_top_menu(root)
    context = next((c for c in root if c.get("name") == TOP_MENU_CONTEXT), None)
    if context is None:
        context = ET.SubElement(root, f"{{{NS}}}Context", name=TOP_MENU_CONTEXT)
    top = next(
        (
            m
            for m in context.findall(f"{{{NS}}}TopMenu")
            if m.findtext(f"{{{NS}}}MenuName") == TOP_MENU_LABEL
        ),
        None,
    )
    if top is None:
        top = ET.SubElement(context, f"{{{NS}}}TopMenu", action="add")
        ET.SubElement(top, f"{{{NS}}}MenuName").text = TOP_MENU_LABEL
    menu = ET.SubElement(top, f"{{{NS}}}CustomMenu", action="add")
    ET.SubElement(menu, f"{{{NS}}}MenuName").text = MENU_LABEL
    ET.SubElement(menu, f"{{{NS}}}ScriptPath").text = script
    ET.SubElement(menu, f"{{{NS}}}ShowBitMap").text = "No"
    ET.SubElement(menu, f"{{{NS}}}Accelerator").text = TOP_MENU_ACCELERATOR
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return {
        "file": TOP_MENU_FILE,
        "context": TOP_MENU_CONTEXT,
        "menu": TOP_MENU_LABEL,
        "label": MENU_LABEL,
        "accelerator": TOP_MENU_ACCELERATOR,
        "script": script,
    }


def _resolve_ui_parent(aedt_root: Path) -> Path | None:
    root = aedt_root.expanduser().resolve()
    candidates = (
        root / "config" / "UI" / "ElectronicsDesktop",
        root / "Win64" / "config" / "UI" / "ElectronicsDesktop",
        root / "Linux64" / "config" / "UI" / "ElectronicsDesktop",
        root / "AnsysEM" / "config" / "UI" / "ElectronicsDesktop",
    )
    for cand in candidates:
        if cand.is_dir():
            return cand
    for exe_dir in (root, root / "Win64", root / "Linux64", root / "AnsysEM"):
        if (exe_dir / "ansysedt.exe").is_file() or (exe_dir / "ansysedt").is_file():
            return exe_dir / "config" / "UI" / "ElectronicsDesktop"
    return root / "config" / "UI" / "ElectronicsDesktop" if root.is_dir() else None


def _ensure_project_window_selection_context(root: ET.Element) -> None:
    """Ensure <UseProjectWindowSelectionContext>true</...> is the first child per XSD."""
    tag = f"{{{NS}}}UseProjectWindowSelectionContext"
    existing = [child for child in list(root) if child.tag == tag]
    for node in existing:
        root.remove(node)
    flag = ET.Element(tag)
    flag.text = "true"
    root.insert(0, flag)


def _prune_empty_contexts(root: ET.Element) -> None:
    ctx_tag = f"{{{NS}}}Context"
    for child in list(root):
        if child.tag == ctx_tag and len(list(child)) == 0:
            root.remove(child)


def _write_atomic_bytes(path: Path, data: bytes) -> None:
    tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        with suppress(OSError):
            if tmp.exists():
                tmp.unlink()


def _restore_menu_set(desktop: Any, previous: str) -> None:
    with suppress(Exception):
        desktop.odesktop.SetCustomMenuSet(previous)


def install(
    personal_lib: Path,
    *,
    desktop=None,
    registration=None,
    backup: Path,
    aedt_root: str | Path | None = None,
) -> dict[str, Any]:
    registration = registration or {}
    if desktop:
        parent = Path(desktop.odesktop.GetExeDir()) / "config" / "UI" / "ElectronicsDesktop"
        current = str(desktop.odesktop.GetCustomMenuSet())
    elif aedt_root is not None:
        resolved = _resolve_ui_parent(Path(aedt_root))
        if resolved is None:
            return {"status": "requires_live_session"}
        parent = resolved
        if (
            registration.get("directory")
            and Path(registration["directory"]).parent.resolve() == parent.resolve()
        ):
            current = str(registration.get("previous") or "Default")
        else:
            current = "Default"
    elif registration.get("directory"):
        parent = Path(registration["directory"]).parent
        current = str(registration.get("previous") or "Default")
    else:
        return {"status": "requires_live_session"}

    name = "EDA Agent-" + hashlib.sha256(str(personal_lib).encode()).hexdigest()[:8]
    destination = parent / name
    marker = destination / MARKER
    same_parent = bool(
        registration.get("directory")
        and Path(registration["directory"]).parent.resolve() == parent.resolve()
    )
    previous = str(registration.get("previous") or current) if same_parent else current
    dest_existed = destination.exists()
    clone_base = not dest_existed or (desktop is not None and current != name)
    saved: dict[str, Any] = {}

    if dest_existed:
        if not marker.is_file():
            raise ValueError("The Agent menu directory exists without an ownership record")
        saved = json.loads(marker.read_text(encoding="utf-8"))
        if saved.get("personal_lib") != str(personal_lib):
            raise ValueError("The Agent menu directory belongs to a different PersonalLib")
        previous = str(saved["previous"]) if current == name else current
        shutil.copytree(destination, backup / "right-click-menu", dirs_exist_ok=True)

    # Stage everything in a temporary directory first so validation failures
    # (action != useDefault, >100 entries) or PermissionError NEVER leave behind
    # an unowned directory without MARKER.
    with tempfile.TemporaryDirectory(prefix="eda-menu-stage-") as stage_str:
        stage = Path(stage_str)
        if dest_existed:
            for path in destination.glob("*.xml"):
                shutil.copy2(path, stage / path.name)
        base = parent / previous
        if clone_base and previous not in ("Default", name) and base.is_dir():
            for path in base.glob("*.xml"):
                shutil.copy2(path, stage / path.name)

        xml_path = stage / "RightClickMenu.xml"
        ET.register_namespace("", NS)
        root = (
            ET.parse(xml_path).getroot()
            if xml_path.exists()
            else ET.Element(f"{{{NS}}}DesignerMenu", action="useDefault")
        )
        if root.get("action") != "useDefault":
            raise ValueError("The existing menu set does not use additive menus; keep it unchanged")
        for parent_node in root.iter():
            for child in list(parent_node):
                script = child.find(f"{{{NS}}}ScriptPath")
                if script is not None and any(
                    tag in (script.text or "")
                    for tag in ("/EDA Agent Menus/", "/CopyAgentContext/Lib/menus/")
                ):
                    parent_node.remove(child)
        _prune_empty_contexts(root)
        _ensure_project_window_selection_context(root)

        owned: list[dict[str, str]] = []
        staged_scripts: dict[str, str] = {}
        ctx_tag = f"{{{NS}}}Context"
        for context_name, scope in contexts():
            context = next(
                (c for c in root if c.tag == ctx_tag and c.get("name") == context_name),
                None,
            )
            if context is None:
                context = ET.SubElement(root, ctx_tag, name=context_name)
            filename = hashlib.sha256(scope.encode()).hexdigest()[:16] + ".py"
            staged_scripts[filename] = _launcher(scope)
            menu = ET.SubElement(context, f"{{{NS}}}CustomMenu", action="add")
            ET.SubElement(menu, f"{{{NS}}}MenuName").text = MENU_LABEL
            script = "$PERSONALLIB/Toolkits/Project/CopyAgentContext/Lib/menus/" + filename
            ET.SubElement(menu, f"{{{NS}}}ScriptPath").text = script
            owned.append({"context": context_name, "label": MENU_LABEL, "script": script})

        top_file = hashlib.sha256(b"top:auto").hexdigest()[:16] + ".py"
        staged_scripts[top_file] = _launcher("auto")
        top_menu = _install_top_menu(
            stage, "$PERSONALLIB/Toolkits/Project/CopyAgentContext/Lib/menus/" + top_file
        )

        ET.indent(root)
        custom_count = len(list(root.iter(f"{{{NS}}}CustomMenu")))
        for path in stage.glob("*.xml"):
            if path.name != "RightClickMenu.xml":
                custom_count += len(list(ET.parse(path).iter(f"{{{NS}}}CustomMenu")))
        if custom_count > 100:
            raise ValueError("The selected AEDT menu set exceeds the 100 custom-menu limit")

        ET.ElementTree(root).write(xml_path, encoding="utf-8", xml_declaration=True)
        record = {
            "directory": str(destination),
            "name": name,
            "previous": previous,
            "personal_lib": str(personal_lib),
            "entries": owned,
            "top_menu": top_menu,
        }
        (stage / MARKER).write_text(json.dumps(record, indent=2), encoding="utf-8")

        # Commit staged XML + MARKER into destination (handling read-only install dirs cleanly).
        staged_files = sorted(
            (p for p in stage.iterdir() if p.is_file()),
            key=lambda p: (p.name == MARKER, p.name),
        )
        prior_files: dict[str, bytes | None] = {}
        written_files: list[str] = []
        if dest_existed:
            for staged_file in staged_files:
                dest_file = destination / staged_file.name
                prior_files[staged_file.name] = (
                    dest_file.read_bytes() if dest_file.is_file() else None
                )

        def _rollback_partial_commit() -> None:
            if not dest_existed:
                with suppress(OSError):
                    shutil.rmtree(destination)
                return
            for fname in reversed(written_files):
                dest_file = destination / fname
                prev_bytes = prior_files.get(fname)
                if prev_bytes is not None:
                    try:
                        _write_atomic_bytes(dest_file, prev_bytes)
                    except OSError:
                        with suppress(OSError):
                            dest_file.write_bytes(prev_bytes)
                else:
                    with suppress(OSError):
                        dest_file.unlink(missing_ok=True)

        try:
            destination.mkdir(parents=True, exist_ok=True)
            for staged_file in staged_files:
                _write_atomic_bytes(destination / staged_file.name, staged_file.read_bytes())
                written_files.append(staged_file.name)
        except PermissionError as exc:
            _rollback_partial_commit()
            preserved = (
                {
                    k: saved[k]
                    for k in ("directory", "name", "previous", "personal_lib", "entries")
                    if k in saved
                }
                if dest_existed
                else {}
            )
            denied: dict[str, Any] = {
                **preserved,
                "status": "permission_denied",
                "directory": str(destination),
                "name": name,
                "previous": previous,
                "personal_lib": str(personal_lib),
                "error": str(exc),
                "remediation": (
                    f"AEDT UI menu directory {parent} is not writable. "
                    "Grant write access (or run setup elevated once) to enable Project Manager "
                    "right-click Copy for AI; the Automation tab Copy for AI button is ready."
                ),
            }
            if dest_existed:
                denied["existing_installation_preserved"] = True
            return denied
        except Exception:
            _rollback_partial_commit()
            raise

    # Write PersonalLib menu scripts only after destination commit succeeded.
    scripts = personal_lib / "Toolkits" / "Project" / "CopyAgentContext" / "Lib" / "menus"
    scripts.mkdir(parents=True, exist_ok=True)
    for filename, content in staged_scripts.items():
        (scripts / filename).write_text(content, encoding="utf-8")
    for stale in list(scripts.glob("*.py")):
        if stale.name not in staged_scripts:
            stale.unlink(missing_ok=True)

    if desktop:
        before = list(desktop.odesktop.GetMessages("", "", 0))
        try:
            desktop.odesktop.SetCustomMenuSet("Default")
            desktop.odesktop.SetCustomMenuSet(name)
        except Exception:
            _restore_menu_set(desktop, previous)
            raise
        if str(desktop.odesktop.GetCustomMenuSet()) != name:
            _restore_menu_set(desktop, previous)
            raise RuntimeError("AEDT did not activate the Agent context menu")
        messages = list(desktop.odesktop.GetMessages("", "", 0))[len(before) :]
        if any("maximum number of custom menus" in str(m).lower() for m in messages):
            _restore_menu_set(desktop, previous)
            raise RuntimeError("AEDT rejected menu entries because its custom-menu table is full")
        rejected = next(
            (
                str(m)
                for m in messages
                if name in str(m) and "error found when processing ui config file" in str(m).lower()
            ),
            None,
        )
        if rejected:
            desktop.odesktop.SetCustomMenuSet(previous)
            raise RuntimeError(f"AEDT rejected the Agent menu XML: {rejected}")
    return {"status": "ready", **record, "activation_required": desktop is None}


def status(registration: dict[str, Any] | None) -> dict[str, Any]:
    if not registration:
        return {"status": "requires_live_session"}
    if registration.get("status") == "permission_denied":
        return {
            "status": "permission_denied",
            "name": registration.get("name"),
            "directory": registration.get("directory"),
            "remediation": registration.get("remediation"),
        }
    if not registration.get("directory"):
        return {"status": "requires_live_session"}
    try:
        directory = Path(registration["directory"])
        marker = json.loads((directory / MARKER).read_text(encoding="utf-8"))
        root = ET.parse(directory / "RightClickMenu.xml").getroot()
        children = list(root)
        has_selection_ctx = (
            bool(children)
            and children[0].tag == f"{{{NS}}}UseProjectWindowSelectionContext"
            and (children[0].text or "").strip().lower() == "true"
        )
        ctx_tag = f"{{{NS}}}Context"
        actual = [
            (c.get("name"), m.findtext(f"{{{NS}}}MenuName"), m.findtext(f"{{{NS}}}ScriptPath"))
            for c in root
            if c.tag == ctx_tag
            for m in c.findall(f"{{{NS}}}CustomMenu")
            if m.get("action") == "add"
        ]
        top = marker.get("top_menu")
        top_ready = (
            top is None
            or [
                m.findtext(f"{{{NS}}}ScriptPath")
                for m in ET.parse(directory / top["file"]).getroot().iter(f"{{{NS}}}CustomMenu")
            ].count(top["script"])
            == 1
        )
        ready = (
            top_ready
            and root.get("action") == "useDefault"
            and has_selection_ctx
            and marker == {k: registration[k] for k in marker}
            and all(
                actual.count((e["context"], e["label"], e["script"])) == 1
                for e in registration["entries"]
            )
        )
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError):
        ready = False
    return {"status": "ready" if ready else "repair_required", "name": registration.get("name")}


def uninstall(registration: dict[str, Any] | None, *, backup: Path, desktop=None) -> None:
    if not registration or not registration.get("directory"):
        return
    directory = Path(registration["directory"]).resolve()
    marker = directory / MARKER
    if not marker.is_file():
        return
    saved = json.loads(marker.read_text(encoding="utf-8"))
    if saved.get("personal_lib") != registration.get("personal_lib"):
        raise ValueError("The menu ownership record does not match this installation")
    if desktop is not None:
        with suppress(Exception):
            if str(desktop.odesktop.GetCustomMenuSet()) == saved.get("name"):
                desktop.odesktop.SetCustomMenuSet(saved.get("previous") or "Default")
    shutil.copytree(directory, backup / "right-click-menu", dirs_exist_ok=True)
    # Keep a valid named menu set for open AEDT sessions until their next UI
    # switch. Remove only our entries and prune empty <Context> shells.
    ET.register_namespace("", NS)
    ctx_tag = f"{{{NS}}}Context"
    top_path = directory / TOP_MENU_FILE
    if top_path.is_file():
        top_root = ET.parse(top_path).getroot()
        _remove_owned_top_menu(top_root)
        _prune_empty_contexts(top_root)
        if any(c.tag == ctx_tag for c in top_root):
            ET.indent(top_root)
            top_bytes = ET.tostring(top_root, encoding="utf-8", xml_declaration=True)
            _write_atomic_bytes(top_path, top_bytes)
        else:
            top_path.unlink(missing_ok=True)
    xml_path = directory / "RightClickMenu.xml"
    if not xml_path.is_file():
        return
    root = ET.parse(xml_path).getroot()
    for context in list(root):
        if context.tag != ctx_tag:
            continue
        for menu in list(context):
            script = menu.findtext(f"{{{NS}}}ScriptPath", "")
            if any(tag in script for tag in ("/EDA Agent Menus/", "/CopyAgentContext/Lib/menus/")):
                context.remove(menu)
    _prune_empty_contexts(root)
    remaining_contexts = [c for c in root if c.tag == ctx_tag]
    if not remaining_contexts:
        xml_path.unlink(missing_ok=True)
        other_entries = [p for p in directory.iterdir() if p.name != MARKER]
        if not other_entries:
            marker.unlink(missing_ok=True)
            with suppress(OSError):
                directory.rmdir()
        return
    ET.indent(root)
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    _write_atomic_bytes(xml_path, xml_bytes)
    # Retain the ownership marker so a subsequent explicit install can safely
    # reuse this directory. The installer registration is removed separately.
