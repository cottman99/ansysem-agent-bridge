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
   - `mode="live_patch"`: fast synchronous live AEDT edit with optional `validate_code` and `branch_name` (duplicates design for atomic rollback; in-place edits roll back via single-step `odesign.Undo()`).
   - `mode="copy_solve"`: detached isolated copy-and-solve on a fresh staged copy of the `.aedt` (standalone 3D HFSS or `.aedt` + `.aedb` 3D Layout) or `.aedb` database. Returns `job_id`, `patch_id`, and `stage_dir` immediately.
5. `eda.job`: check progress (`action="status"`), wait (`action="wait"`), cancel (`action="cancel"`), or roll back a live patch (`action="rollback"`).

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

In `eda.copy_solve`, use `context["helpers"].configure_discrete_sweep(...)` and `context["helpers"].solve_and_extract_sparams(...)` so sweeps, multi-core solve, real/imag matrix indexing, `sparams.json`, and Touchstone `.sNp` promote cleanly to `artifact_root` (`summary.json`).

## Setup & Administration CLI

Use `ansysem-agent` CLI only for host setup, diagnostics, and add-in maintenance:

- `ansysem-agent doctor [--repair --personal-lib <PersonalLib>]`
- `ansysem-agent setup --aedt-root <root> --version <ver> [--personal-lib <PersonalLib>]`
- `ansysem-agent context-addin install|status|refresh|uninstall`
- `ansysem-agent profiles list|show|set|remove`
- `ansysem-agent docs status|ensure|query|get|symbol`
- `ansysem-agent skill status|install|uninstall`

Use `$ansysem-kb-docs` for documentation-only questions without launching AEDT. Never claim GUI visibility or documentation search as solver or electrical validation proof.
