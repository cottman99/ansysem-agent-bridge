"""Read native selection at the instant an AEDT menu command is invoked.

This file is also loaded by AEDT's IronPython interpreter. Keep it stdlib-only
and Python 2 compatible; persistence and clipboard handling stay in the Bridge.
"""

import os
import re
import socket
from datetime import datetime

try:
    _TEXT_TYPE = unicode  # noqa: F821 -- AEDT IronPython 2
except NameError:
    _TEXT_TYPE = str


def _to_text(value):
    """Convert value to text safely in both AEDT IronPython 2.7 and CPython 3.

    In IronPython 2.7, calling ``str`` or an alias of ``unicode`` on a non-ASCII
    string invokes ASCII encoding and raises ``UnicodeEncodeError``. Returning
    existing text instances directly avoids that IronPython runtime bug.
    """
    if value is None:
        return ""
    if isinstance(value, _TEXT_TYPE):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    try:
        return "%s" % (value,)
    except Exception:
        return repr(value)


_NON_SELECTION_EDITOR_TOKENS = (
    "xy plot",
    "polar plot",
    "smith chart",
    "data table",
    "rectangular plot",
    "radiation pattern",
    "eye diagram",
)
_REPORT_WORD_RE = re.compile(r"(?<![a-z])reports?(?![a-z])")


def _names(values):
    return [_to_text(value) for value in (values or [])]


def _safe_child_names(node):
    if node is None or "GetChildNames" not in dir(node):
        return []
    try:
        return _names(node.GetChildNames())
    except Exception:
        return []


def _safe_child_object(node, name):
    if node is None or "GetChildObject" not in dir(node):
        return None
    try:
        return node.GetChildObject(name)
    except Exception:
        return None


def _descendants(node, depth, prefix):
    if depth == 0:
        return [{"name": prefix[-1], "path": prefix}]
    result = []
    for name in _safe_child_names(node):
        path = prefix + [name]
        if depth == 1:
            result.append({"name": name, "path": path})
        else:
            child = _safe_child_object(node, name)
            if child is not None:
                result.extend(_descendants(child, depth - 1, path))
    return result


def _strip_tree_label(label):
    text = _to_text(label).strip()
    if text.endswith("*"):
        text = text[:-1].rstrip()
    return text


def _tree_label_exact(tree_label, candidate):
    cleaned = _strip_tree_label(tree_label)
    target = _to_text(candidate).strip()
    return bool(cleaned and target and cleaned == target)


def _tree_label_matches(tree_label, candidate):
    cleaned = _strip_tree_label(tree_label)
    target = _to_text(candidate).strip()
    if not cleaned or not target:
        return False
    if cleaned == target:
        return True
    return any(cleaned.startswith(target + sep) for sep in (" (", " :", " ["))


def _match_best_candidate(label, named_candidates):
    """Two-pass match: exact name across all candidates first, then longest decorated match."""
    for cand, cand_name in named_candidates:
        if _tree_label_exact(label, cand_name):
            return cand
    best_cand = None
    best_len = -1
    for cand, cand_name in named_candidates:
        if _tree_label_matches(label, cand_name):
            name_len = len(_to_text(cand_name).strip())
            if name_len > best_len:
                best_cand = cand
                best_len = name_len
    return best_cand


def _probe_uia_context(pid):
    """Best-effort Windows UI Automation probe for the active AEDT focus/tree chain.

    Runs only on Windows inside IronPython/.NET when UIAutomationClient is available.
    Never shows dialogs, never mutates AEDT state, and fails gracefully to None.
    """
    if os.name != "nt" or not pid:
        return None
    try:
        import clr  # type: ignore[import-not-found]

        clr.AddReference("UIAutomationClient")
        clr.AddReference("UIAutomationTypes")
        import System.Windows.Automation as uia  # type: ignore[import-not-found]

        el = uia.AutomationElement.FocusedElement
        if el is None:
            return None
        if int(el.Current.ProcessId) != int(pid):
            return None
        focused_name = _to_text(el.Current.Name).strip()
        focused_type = _to_text(el.Current.ControlType.ProgrammaticName)
        walker = uia.TreeWalker.ControlViewWalker
        tree_chain = []
        ancestors = []
        cur = el
        steps = 0
        while cur is not None and steps < 16:
            steps += 1
            try:
                cur_pid = int(cur.Current.ProcessId)
            except Exception:
                break
            if cur_pid != int(pid):
                break
            ctype = _to_text(cur.Current.ControlType.ProgrammaticName)
            cname = _to_text(cur.Current.Name).strip()
            ancestors.append({"name": cname, "type": ctype})
            if ctype == "ControlType.TreeItem" and cname:
                tree_chain.append(cname)
            try:
                cur = walker.GetParent(cur)
            except Exception:
                break
        tree_chain.reverse()
        ancestors.reverse()
        return {
            "focused_name": focused_name,
            "focused_type": focused_type,
            "tree_chain": tree_chain,
            "ancestors": ancestors,
        }
    except Exception:
        return None


def _open_projects(odesktop, active_project):
    projects = []
    if "GetProjects" in dir(odesktop):
        try:
            raw = odesktop.GetProjects()
            if raw:
                projects = list(raw)
        except Exception:
            projects = []
    if active_project is not None and active_project not in projects:
        projects.insert(0, active_project)
    return projects


def _project_designs(project, active_design=None):
    designs = []
    if project is not None and "GetDesigns" in dir(project):
        try:
            raw = project.GetDesigns()
            if raw:
                designs = list(raw)
        except Exception:
            designs = []
    if active_design is not None and active_design not in designs:
        designs.insert(0, active_design)
    return designs


def _clean_design_name(design):
    if design is None:
        return None
    return _to_text(design.GetName()).split(";")[-1]


def _resolve_tree_project_and_design(odesktop, project, design, scope, uia_info):
    """Prevent inactive project/design traps using the UIA tree chain."""
    if not uia_info or scope == "canvas":
        return project, design
    chain = [_to_text(x).strip() for x in (uia_info.get("tree_chain") or []) if x]
    if not chain:
        return project, design
    if scope == "auto" and _to_text(uia_info.get("focused_type")) != "ControlType.TreeItem":
        return project, design

    # Match clicked project against open projects without mutating AEDT active state.
    orig_project = project
    open_projs = _open_projects(odesktop, project)
    named_projs = []
    for cand in open_projs:
        try:
            named_projs.append((cand, _to_text(cand.GetName())))
        except Exception:
            continue
    matched_proj = None
    proj_idx = -1
    for idx, label in enumerate(chain):
        cand = _match_best_candidate(label, named_projs)
        if cand is not None:
            matched_proj = cand
            proj_idx = idx
            break
    if matched_proj is not None:
        project = matched_proj
    elif scope in ("project", "design") or scope.startswith(("tree:", "definitions")):
        # If the UIA tree root clearly identifies another project name not in GetProjects,
        # refuse to silently copy the wrong active project.
        active_proj_name = _to_text(project.GetName())
        top_label = _strip_tree_label(chain[0])
        if (
            scope == "project"
            and top_label
            and not _tree_label_matches(top_label, active_proj_name)
        ):
            raise RuntimeError(
                "Right-clicked project '%s' does not match active project '%s'. "
                "Activate the target project first and retry Copy for AI."
                % (top_label, active_proj_name)
            )
        if (
            len(chain) >= 2
            and top_label
            and not _tree_label_matches(top_label, active_proj_name)
            and (
                scope == "design"
                or (
                    scope.startswith("definitions")
                    and any(_tree_label_matches(lbl, "Definitions") for lbl in chain[1:])
                )
                or (
                    scope.startswith("tree:")
                    and any(
                        _tree_label_matches(lbl, scope[len("tree:") :].split("/")[0])
                        for lbl in chain[1:]
                    )
                )
            )
        ):
            raise RuntimeError(
                "Right-clicked project '%s' does not match active project '%s'. "
                "Activate the target project first and retry Copy for AI."
                % (top_label, active_proj_name)
            )

    if scope == "project" or scope.startswith("definitions"):
        return project, design

    # Match clicked design against designs in the resolved project (read-only).
    same_project = matched_proj is None or matched_proj is orig_project
    try:
        proj_active_design = project.GetActiveDesign()
    except Exception:
        proj_active_design = design if same_project else None
    designs = _project_designs(project, proj_active_design)
    named_designs = []
    for cand in designs:
        try:
            named_designs.append((cand, _clean_design_name(cand)))
        except Exception:
            continue
    search_slice = chain[proj_idx + 1 :] if proj_idx >= 0 else chain
    matched_design = None
    for label in search_slice:
        cand = _match_best_candidate(label, named_designs)
        if cand is not None:
            matched_design = cand
            break
    if matched_design is not None:
        return project, matched_design

    active_design_name = _clean_design_name(proj_active_design)
    if scope == "design" and search_slice:
        clicked_design = _strip_tree_label(search_slice[-1])
        if (
            clicked_design
            and active_design_name
            and not _tree_label_matches(clicked_design, active_design_name)
        ):
            raise RuntimeError(
                "Right-clicked design '%s' does not match active design '%s'. "
                "Activate the target design first and retry Copy for AI."
                % (clicked_design, active_design_name)
            )
    elif scope.startswith("tree:") and search_slice:
        branch = scope[len("tree:") :].split("/")[0]
        branch_idx = -1
        for idx, label in enumerate(search_slice):
            if _tree_label_matches(label, branch):
                branch_idx = idx
                break
        if branch_idx >= 1:
            clicked_design = _strip_tree_label(search_slice[branch_idx - 1])
            if (
                clicked_design
                and active_design_name
                and not _tree_label_matches(clicked_design, active_design_name)
            ):
                raise RuntimeError(
                    "Right-clicked design '%s' does not match active design '%s'. "
                    "Activate the target design first and retry Copy for AI."
                    % (clicked_design, active_design_name)
                )
    return project, proj_active_design


def _match_clicked_branch_item(branch, depth, choices, uia_info, base_depth):
    """Match a Windows UIA focused tree item against known descendants of a branch."""
    if not uia_info or not branch or depth <= 0 or not choices:
        return None
    chain = [_to_text(x).strip() for x in (uia_info.get("tree_chain") or []) if x]
    if not chain:
        return None
    branch_idx = -1
    for idx in range(len(chain) - 1, -1, -1):
        if _tree_label_matches(chain[idx], branch):
            branch_idx = idx
            break
    if branch_idx < 0:
        return None
    tail = chain[branch_idx + 1 :]
    if not tail:
        return None
    exact_matches = []
    decorated_matches = []
    for item in choices:
        rel_segments = item["path"][base_depth:]
        if len(rel_segments) != len(tail):
            continue
        if all(_tree_label_exact(tail[i], rel_segments[i]) for i in range(len(tail))):
            exact_matches.append(rel_segments)
        elif all(_tree_label_matches(tail[i], rel_segments[i]) for i in range(len(tail))):
            decorated_matches.append(rel_segments)
    if len(exact_matches) == 1:
        return exact_matches[0]
    if not exact_matches and len(decorated_matches) == 1:
        return decorated_matches[0]
    if not exact_matches and not decorated_matches and len(tail) == 1:
        # Fallback: some AEDT tree items collapse intermediate labels; match leaf uniquely.
        leaf = tail[-1]
        exact_leaf = [
            item["path"][base_depth:]
            for item in choices
            if item["path"][base_depth:] and _tree_label_exact(leaf, item["path"][-1])
        ]
        if len(exact_leaf) == 1:
            return exact_leaf[0]
        if not exact_leaf:
            leaf_matches = [
                item["path"][base_depth:]
                for item in choices
                if item["path"][base_depth:] and _tree_label_matches(leaf, item["path"][-1])
            ]
            if len(leaf_matches) == 1:
                return leaf_matches[0]
    return None


def _is_non_selection_editor(name):
    lowered = _to_text(name).strip().lower()
    if not lowered:
        return False
    if _REPORT_WORD_RE.search(lowered):
        return True
    return any(tok in lowered for tok in _NON_SELECTION_EDITOR_TOKENS)


def _is_top_level_aedt_window(name, ctype, is_root_ancestor=False):
    lowered = _to_text(name).strip().lower()
    if "ansys electronics desktop" in lowered:
        return True
    return bool(is_root_ancestor and ctype == "ControlType.Window")


def _strip_owner_prefix(title, project_name, design_name):
    """Strip leading `<project> - <design> - ` MDI title prefixes before editor checks."""
    text = _to_text(title).strip()
    if " - " not in text:
        return text
    segments = [seg.strip() for seg in text.split(" - ") if seg.strip()]
    owners = [o for o in (project_name, design_name) if o]
    while len(segments) > 1 and owners:
        if any(_tree_label_matches(segments[0], owner) for owner in owners):
            segments.pop(0)
        else:
            break
    return " - ".join(segments)


def _detect_non_canvas_focus(design, uia_info, project_name=None):
    """Detect when focus is on the Project Manager tree or a Report/Plot window."""
    if not uia_info:
        return None, None
    focused_type = _to_text(uia_info.get("focused_type"))
    tree_chain = uia_info.get("tree_chain") or []
    if focused_type == "ControlType.TreeItem" and tree_chain:
        return "project-tree", None

    report_names = []
    results_node = _safe_child_object(design, "Results")
    if results_node is not None:
        report_names = _safe_child_names(results_node)

    design_name = _clean_design_name(design)
    candidates = []
    focused_name = _to_text(uia_info.get("focused_name")).strip()
    if focused_name and not _is_top_level_aedt_window(focused_name, focused_type, False):
        candidates.append((focused_name, focused_type))
    ancestors = uia_info.get("ancestors") or []
    for idx in range(len(ancestors) - 1, -1, -1):
        anc = ancestors[idx]
        aname = _to_text(anc.get("name")).strip()
        atype = _to_text(anc.get("type"))
        if not aname:
            continue
        is_root = idx == 0 and len(ancestors) > 1
        if _is_top_level_aedt_window(aname, atype, is_root):
            continue
        if atype in (
            "ControlType.Document",
            "ControlType.Pane",
            "ControlType.TabItem",
            "ControlType.Window",
        ):
            candidates.append((aname, atype))
            if atype in ("ControlType.Document", "ControlType.Window"):
                break

    for cname, _ in candidates:
        effective = _strip_owner_prefix(cname, project_name, design_name)
        last_seg = cname.rsplit(" - ", 1)[-1].strip() if " - " in cname else cname
        for rname in report_names:
            if (
                _tree_label_matches(cname, rname)
                or _tree_label_matches(effective, rname)
                or _tree_label_matches(last_seg, rname)
            ):
                return "report", rname
        if _is_non_selection_editor(effective):
            return "report", effective
    return None, None


def _editor_name(design, editor=None):
    if editor is not None and "GetEditorName" in dir(editor):
        try:
            name = _to_text(editor.GetEditorName())
            if name:
                return name
        except Exception:
            pass
    if design is None:
        return None
    dtype = _to_text(design.GetDesignType())
    if "Layout" in dtype:
        return "Layout"
    if "Circuit" in dtype or "Twin Builder" in dtype or "Simplorer" in dtype:
        return "SchematicEditor"
    if (
        "HFSS" in dtype
        or "Maxwell" in dtype
        or "Q3D" in dtype
        or "2D Extractor" in dtype
        or "Icepak" in dtype
        or "Mechanical" in dtype
    ):
        return "3D Modeler"
    return dtype


def _xprop(args):
    """Read bounded X11 properties from AEDT IronPython without a shell."""
    from System.Diagnostics import Process, ProcessStartInfo

    info = ProcessStartInfo("/usr/bin/xprop", "-len 2048 " + args)
    info.UseShellExecute = False
    info.RedirectStandardOutput = True
    info.EnvironmentVariables.Remove("LD_LIBRARY_PATH")
    proc = Process.Start(info)
    try:
        if not proc.WaitForExit(500):
            proc.Kill()
            return ""
        return _to_text(proc.StandardOutput.ReadToEnd()) if proc.ExitCode == 0 else ""
    finally:
        proc.Dispose()


def _x11_aedt_title(pid):
    # MainWin reports a literal "null" for MainWindowTitle on Linux.
    active = re.search(r"# (0x[0-9a-fA-F]+)\b", _xprop("-root _NET_ACTIVE_WINDOW"))
    if not active or not int(active.group(1), 16):
        return ""
    props = _xprop("-id " + active.group(1) + " WM_CLASS WM_NAME _NET_WM_PID")
    if not re.search(r'^WM_CLASS\(STRING\) = "ansysedt",', props, re.M):
        return ""
    # MainWin 2026 R1 omits this optional property. Never follow another
    # process's window to fetch data: the object comes from the invoking design.
    owner = re.search(r"^_NET_WM_PID\(CARDINAL\) = (\d+)", props, re.M)
    if owner and int(owner.group(1)) != int(pid):
        return ""
    title = re.search(r'^WM_NAME\(\w+\) = "(.+)"$', props, re.M)
    return title.group(1) if title else ""


def _modeler_is_active(pid, project_name, design_name):
    """Only reuse an already active HFSS Modeler, never activate it from a report."""
    if not pid or not project_name or not design_name:
        return False
    try:
        from System.Diagnostics import Process

        title = _to_text(Process.GetProcessById(int(pid)).MainWindowTitle)
        if title in ("", "null") and os.name == "posix" and os.environ.get("DISPLAY"):
            title = _x11_aedt_title(pid)
    except Exception:
        return False
    owner = project_name + " - " + design_name
    # AEDT 2026 R1 appends the active MDI child title in brackets.
    suffix = " - " + owner + " - 3D Modeler"
    return title.endswith(suffix + " - [" + owner + " - Modeler]") or title.endswith(suffix)


def _selection_editor(design, pid, project_name, design_name):
    try:
        if "GetActiveEditor" in dir(design):
            return design.GetActiveEditor()
        # The 2026 R1 HFSS child exposes GetSelections without switching views.
        if _to_text(design.GetDesignType()) == "HFSS" and _modeler_is_active(
            pid, project_name, design_name
        ):
            return _safe_child_object(design, "3D Modeler")
    except Exception:
        return None
    return None


def _read_grpc_port(odesktop):
    if "GetGrpcServerPort" not in dir(odesktop):
        return None
    try:
        raw_port = int(odesktop.GetGrpcServerPort())
        return raw_port if raw_port > 0 else None
    except Exception:
        return None


def capture(odesktop, scope="auto", _uia_probe=None):
    """Return an immediate selection or branch snapshot without modal pickers."""
    project = odesktop.GetActiveProject()
    if project is None:
        raise RuntimeError("Select an AEDT project first.")
    pid = int(odesktop.GetProcessID())
    port = _read_grpc_port(odesktop)
    transport = "grpc" if port else "com"
    display = os.environ.get("DISPLAY")
    probe_fn = _uia_probe if _uia_probe is not None else _probe_uia_context
    try:
        uia_info = probe_fn(pid)
    except Exception:
        uia_info = None

    try:
        design = project.GetActiveDesign()
    except Exception:
        design = None

    project, design = _resolve_tree_project_and_design(odesktop, project, design, scope, uia_info)

    project_name = _to_text(project.GetName())
    design_name = _clean_design_name(design)
    raw_proj_dir = ""
    if "GetPath" in dir(project):
        try:
            raw_proj_dir = _to_text(project.GetPath()).strip()
        except Exception:
            raw_proj_dir = ""
    project_path = os.path.join(raw_proj_dir, project_name + ".aedt") if raw_proj_dir else ""
    try:
        version = _to_text(odesktop.GetVersion()).split()[0][:6]
    except Exception:
        version = ""
    session_id = ("aedt-%d-%d" % (pid, port)) if port else ("aedt-%d-com" % pid)
    identity = {
        "project": project_path,
        "project_name": project_name,
        "design": design_name,
        "version": version,
        "hostname": _to_text(socket.gethostname()),
        "process_id": pid,
        "port": port,
        "transport": transport,
        "display": display,
        "session": {
            "pid": pid,
            "port": port,
            "transport": transport,
            "display": display,
            "session_id": session_id,
        },
        "captured_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "branch_items": [],
    }
    path = [project_name]
    if (
        scope == "auto"
        and design is None
        and uia_info
        and _to_text(uia_info.get("focused_type")) == "ControlType.TreeItem"
        and (uia_info.get("tree_chain") or [])
    ):
        scope = "project"
    if scope == "project" or scope.startswith("definitions"):
        identity["design"] = None
        identity["designs"] = [_clean_design_name(d) for d in _project_designs(project)]
        identity["editor"] = None
    elif design is None:
        raise RuntimeError("Select an AEDT design first.")
    else:
        path.append(design_name)
        identity["design_type"] = _to_text(design.GetDesignType())
        identity["editor"] = _editor_name(design)
    if scope in ("auto", "canvas"):
        # Check focus before looking up an editor. A stale selection may remain
        # in the 3D window while the user is working on a report or tree.
        non_canvas_source, non_canvas_name = (
            _detect_non_canvas_focus(design, uia_info, project_name=project_name)
            if scope == "auto"
            else (None, None)
        )
        if non_canvas_source is not None:
            if non_canvas_name:
                identity["editor"] = non_canvas_name
            identity["focus_source"] = non_canvas_source
            scope = "design"
        else:
            editor = _selection_editor(design, pid, project_name, design_name)
            active_ed_name = _editor_name(design, editor) if editor is not None else None
            if (
                editor is None
                or "GetSelections" not in dir(editor)
                or _is_non_selection_editor(active_ed_name)
            ):
                if active_ed_name:
                    identity["editor"] = active_ed_name
                if scope == "canvas":
                    raise RuntimeError("The active editor does not expose a selection API.")
                scope = "design"
            else:
                identity["editor"] = active_ed_name
                try:
                    names = _names(editor.GetSelections())
                except Exception:
                    names = []
                hierarchy = names
                if "GetSelectionsInHierarchy" in dir(editor):
                    try:
                        raw_hier = _names(editor.GetSelectionsInHierarchy())
                        if raw_hier:
                            hierarchy = raw_hier
                    except Exception:
                        hierarchy = names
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
    choices = []
    base_depth = len(path)
    if branch:
        node = _safe_child_object(owner, branch)
        if node is not None:
            if depth:
                choices = _descendants(node, depth, path)
                branch_items = [" / ".join(item["path"][base_depth:]) for item in choices[:200]]
            else:
                branch_items = _safe_child_names(node)[:200]
    identity["branch_items"] = branch_items
    if depth:
        matched_segments = _match_clicked_branch_item(branch, depth, choices, uia_info, base_depth)
        if matched_segments:
            resolved_label = " / ".join(matched_segments)
            full_path = path + matched_segments
            identity["branch_item_unresolved"] = False
            identity["resolved_item"] = resolved_label
            identity["selection"] = {
                "source": "project-tree",
                "path": full_path,
                "items": [
                    {
                        "name": resolved_label,
                        "kind": "tree-item",
                        "hierarchy": "/".join(full_path),
                    }
                ],
            }
        else:
            identity["branch_item_unresolved"] = True
            identity["selection"]["branch_item_unresolved"] = True
    return identity
