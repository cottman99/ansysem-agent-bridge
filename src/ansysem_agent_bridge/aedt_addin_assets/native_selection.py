"""Read native selection at the instant an AEDT menu command is invoked.

This file is also loaded by AEDT's IronPython interpreter. Keep it stdlib-only
and Python 2 compatible; persistence and clipboard handling stay in the Bridge.
"""

import os
import socket
from datetime import datetime

try:
    text_type = unicode  # noqa: F821 -- AEDT IronPython 2
except NameError:
    text_type = str


def _names(values):
    return [text_type(value) for value in (values or [])]


def _descendants(node, depth, prefix):
    if depth == 0:
        return [{"name": prefix[-1], "path": prefix}]
    result = []
    for name in _names(node.GetChildNames()):
        path = prefix + [name]
        if depth == 1:
            result.append({"name": name, "path": path})
        else:
            child = node.GetChildObject(name)
            if child is not None:
                result.extend(_descendants(child, depth - 1, path))
    return result


def _editor_name(design, editor=None):
    if editor is not None and "GetEditorName" in dir(editor):
        try:
            name = text_type(editor.GetEditorName())
            if name:
                return name
        except Exception:
            pass
    if design is None:
        return None
    dtype = text_type(design.GetDesignType())
    if "Layout" in dtype:
        return "Layout"
    if "HFSS" in dtype or "Maxwell" in dtype or "Q3D" in dtype:
        return "3D Modeler"
    return dtype


def capture(odesktop, scope="auto"):
    """Return an immediate selection or branch snapshot without modal pickers."""
    project = odesktop.GetActiveProject()
    if project is None:
        raise RuntimeError("Select an AEDT project first.")
    project_name = text_type(project.GetName())
    design = project.GetActiveDesign()
    design_name = text_type(design.GetName()).split(";")[-1] if design else None
    pid = int(odesktop.GetProcessID())
    port = int(odesktop.GetGrpcServerPort())
    display = os.environ.get("DISPLAY")
    identity = {
        "project": os.path.join(text_type(project.GetPath()), project_name + ".aedt"),
        "project_name": project_name,
        "design": design_name,
        "version": str(odesktop.GetVersion()).split()[0][:6],
        "hostname": text_type(socket.gethostname()),
        "process_id": pid,
        "port": port,
        "display": display,
        "session": {
            "pid": pid,
            "port": port,
            "display": display,
            "session_id": "aedt-%d-%d" % (pid, port),
        },
        "captured_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "branch_items": [],
    }
    path = [project_name]
    if scope == "project" or scope.startswith("definitions"):
        identity["design"] = None
        identity["designs"] = [text_type(d.GetName()).split(";")[-1] for d in project.GetDesigns()]
        identity["editor"] = None
    elif design is None:
        raise RuntimeError("Select an AEDT design first.")
    else:
        path.append(design_name)
        identity["design_type"] = text_type(design.GetDesignType())
        identity["editor"] = _editor_name(design)
    if scope in ("auto", "canvas"):
        try:
            editor = design.GetActiveEditor()
        except AttributeError:
            editor = None
        if editor is None or "GetSelections" not in dir(editor):
            dtype = text_type(design.GetDesignType())
            fallback_ed = "Layout" if "Layout" in dtype else "3D Modeler"
            try:
                editor = design.SetActiveEditor(fallback_ed)
            except Exception:
                editor = None
        if editor is None or "GetSelections" not in dir(editor):
            if scope == "canvas":
                raise RuntimeError("The active editor does not expose a selection API.")
        else:
            identity["editor"] = _editor_name(design, editor)
            names = _names(editor.GetSelections())
            hierarchy = (
                _names(editor.GetSelectionsInHierarchy())
                if "GetSelectionsInHierarchy" in dir(editor)
                else names
            ) or names
            if names or hierarchy:
                identity["scope"] = "selection"
                identity["target_kind"] = "selection"
                identity["selection"] = {
                    "source": "canvas",
                    "editor": identity["editor"],
                    "objects": names,
                    "hierarchy": hierarchy,
                    "path": path,
                }
                return identity
            if scope == "canvas":
                raise RuntimeError("Select objects on the canvas before copying the selection.")
        scope = "design"
    if scope in ("project", "design"):
        identity["scope"] = scope
        identity["target_kind"] = scope
        identity["selection"] = {"source": "project-tree", "path": path}
        return identity
    if scope.startswith("tree:"):
        segments = scope[len("tree:") :].split("/")
        branch = segments[0]
        owner = design
    elif scope.startswith("definitions"):
        segments = scope.split(":", 1)[-1].split("/") if ":" in scope else []
        branch = segments[0] if segments else None
        owner = project
        path.append("Definitions")
    else:
        raise ValueError("Unknown context scope: " + scope)
    if branch:
        path.append(branch)
    identity["scope"] = "branch"
    identity["target_kind"] = "branch"
    identity["branch"] = branch or "Definitions"
    identity["selection"] = {"source": "project-tree", "path": path}
    depth = segments.count("Item")
    branch_items = []
    if branch and "GetChildObject" in dir(owner):
        try:
            node = owner.GetChildObject(branch)
        except Exception:
            node = None
        if node is not None:
            if depth:
                choices = _descendants(node, depth, path)
                base_depth = len(path)
                branch_items = [" / ".join(item["path"][base_depth:]) for item in choices[:200]]
            elif "GetChildNames" in dir(node):
                branch_items = _names(node.GetChildNames())[:200]
    identity["branch_items"] = branch_items
    return identity
