---
name: ansysem-agent-bridge
description: Operate exact Ansys Electronics Desktop or EDB targets through official PyAEDT/PyEDB using EDA Runtime; use for live sessions, isolated projects, offline databases, setup and native validation.
---

# AnsysEM Agent Bridge

## Unified MCP Surface

Use the 5 unified MCP tools exposed by `eda-bridge-runtime` directly (do not shell out to legacy CLI workers):

1. `eda.context`: resolve pasted `eda://c/<id>` references (`action="resolve"`), list recent captures (`action="recent"`), or inspect connections (`action="connections"`, optional `include_manifest=true`).
2. `eda.docs`: query version-matched docs (`action="query"`), inspect installed PyAEDT/PyEDB source signatures (`action="symbol"`), read a doc excerpt (`action="get"`), or check readiness (`action="status"`).
3. `eda.inspect`: run read-only official Python (`def run(api, ctx): ...` or `result = {...}`) against the exact live AEDT session pinned by the context ref.
4. `eda.run`:
   - `mode="live"` (default; alias `"live_patch"`): direct synchronous live AEDT edit against the active project with `save_policy="user_approval"` by default. Programmatic rollback is retired; use native AEDT Undo or explicit isolation. Failed validation preserves the scene and reports `partial_mutation_possible=true`. Only pass `branch_name` when explicitly asked by the user.
   - `mode="background"`: detached zero-copy in-place solve directly against the active `.aedt` / `.aedb` with exported artifacts under `<agent_home>/runs/<patch_id>/artifacts` (note: native AEDT `Analyze` saves the project and updates `.aedtresults` on disk). Returns `job_id` and `patch_id` immediately.
   - `mode="copy_solve"`: explicit opt-in detached solve on a bounded isolated copy under `<agent_home>/isolated_runs/<patch_id>/` (auto-pruned max 3 copies unless explicit `stage_dir` is supplied; skips double AEDT launch when `validate_code` is omitted). Never auto-guess project/design branching—backup/isolation choices (including `$project_vars` and solved `.aedtresults`) belong to the user.
5. `eda.job`: check progress (`action="status"`), wait (`action="wait"`), cancel (`action="cancel"`). Queued cancellation returns `status="cancelled", cancelled=true`. Running cancellation returns `status="cancellation_requested", cancelled=false, cancellation_requested=true`; job status remains `running` until the worker confirms stopping. Terminal results remain final. `action="rollback"` returns `unsupported_operation`.

## Live save policy and observations

- `user_approval` (default) and `agent_decided`: the wrapper never saves automatically.
- `auto_save`: save only a confirmed single-design project without branching. AEDT `save_project()` saves the entire project, including source designs and other unsaved changes. A branch, multiple designs, or unknown save scope returns `save_result="not_saved"` and `save_warning`.
- Existing `branch_name` is a conflict; choose a new name. Branching does not isolate project variables or project-level saving; use `copy_solve` for project isolation.
- Read the independent fields: `source_disk_state` (`changed`, `unchanged`, `unknown`) compares `.aedt` mtime/hash; `target_dirty=null` means no reliable dirty-state observation; `save_result` (`saved`, `not_saved`, `failed`, `unknown`) reports wrapper saving. Native code and Analyze may write disk even when the wrapper does not save.

## Copy for AI Context Workflow

AEDT exposes a single **`Copy for AI`** action in the Automation tab and on HFSS / HFSS 3D Layout project-tree right-click menus (zero modal popups).

Clicking **`Copy for AI`** writes an `eda.context-ref/v1` record under `<agent_home>/contexts/<id>.json` and copies a Markdown reference to the clipboard:

- Canvas selection: `[HFSS · <Design> · <Selection>](eda://c/<id>)` (or `HFSS 3D` / `AEDT`)
- Whole design or project: `[HFSS · <Design>](eda://c/<id>)`
- Remote SSH host: `[HFSS@<host> · <Design> · <Selection>](eda://c/<id>)`
- Project-tree branch / item right-click: captures `scope="branch"` with `branch_items` directly without popups.

Resolve `eda://c/<id>` via `eda.context` or MCP resource `eda://c/{id}` before mutating anything. Preserve the exact host, version, `(pid, port)` session coordinates, project path, design name, and selection scope.

## Supported Official SDK Backends

| Runtime | Modes | Official object |
| --- | --- | --- |
| `ansys.pyaedt.hfss` | live, background | PyAEDT `Hfss` (standalone 3D `.aedt`) |
| `ansys.pyaedt.hfss3dlayout` | live, background | PyAEDT `Hfss3dLayout` (`.aedt` + `.aedb`) |
| `ansys.pyaedt.desktop` | live, background | PyAEDT `Desktop` + `get_pyaedt_app` |
| `ansys.pyedb` | offline | PyEDB `Edb` (`.aedb`) |

In `eda.run(mode="copy_solve")`, use `context["helpers"].configure_discrete_sweep(...)` and `context["helpers"].solve_and_extract_sparams(...)` so sweeps, multi-core solve, real/imag matrix indexing, `sparams.json`, and Touchstone `.sNp` promote cleanly to `artifact_root` (`summary.json`).

## Setup & Administration CLI

Use `ansysem-agent` CLI only for host setup, diagnostics, and add-in maintenance:

- `ansysem-agent doctor [--repair --personal-lib <PersonalLib>]`
- `ansysem-agent setup --aedt-root <root> --version <ver> [--personal-lib <PersonalLib>]`
- `ansysem-agent context-addin install|status|refresh|uninstall`
- `ansysem-agent profiles list|show|set|remove`
- `ansysem-agent docs status|ensure|query|get|symbol`
- `ansysem-agent skill status|install|uninstall`

Use `$ansysem-kb-docs` for documentation-only questions without launching AEDT. Never claim GUI visibility or documentation search as solver or electrical validation proof.
