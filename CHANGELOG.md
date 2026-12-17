# Changelog

## 0.6.0a8 - 2026-12-17

- Select a 3D object with the Automation button or use the project tree menu. The Windows and Linux setup guides now install Runtime 0.6.0a8.

## 0.6.0a7 - 2026-12-15

- Read the selected HFSS object using the interpreter with PyAEDT. The connection probe reports package availability separately from the active AEDT session. Isolated SSH sessions skip the login directory during module discovery.

## 0.6.0a6 - 2026-12-12

- Include the PyAEDT dependency setup and Windows pipx instructions alongside the HFSS 2026 R1 Modeler fix.

## 0.6.0a5 - 2026-12-12

- Copy selected HFSS objects from the active 3D Modeler in AEDT 2026 R1. Linux clipboard handling now locates bundled Tcl/Tk, and a conflicting report path stays unresolved.

## 0.6.0a4 - 2026-12-10

- **Bilingual README alignment & stale benchmark removal**: Align `README.md` and `README.zh-CN.md` with `v0.6.0a4` (`save_policy`, persistent live worker, cached inverted docs index, retired programmatic `eda.rollback`, streamlined `/ui`), remove outdated pre-v0.6.0a4 live-edit latency numbers pending re-benchmarking, and bump `eda-bridge-runtime>=0.6.0a4,<0.7`.

## 0.6.0a3 - 2026-12-10

- **Persistent session-keyed live worker**: Reuse Python + PyAEDT + Desktop across warm `eda.inspect` / `eda.live_patch` calls with strict session isolation, idle TTL eviction, and `atexit` cleanup.
- **Inverted docs index & O(1) `V2JobStore`**: Eliminate full-directory scans and `.md` corpus sweeps on warm docs queries; add `(job_id, cursor)` index, denormalized progress/PID columns, durable `live_patch` idempotency with `redact()`, and honest `cancellation_requested` status; depend on `eda-bridge-runtime>=0.6.0a3,<0.7`.

## 0.6.0a2 - 2026-12-09

- **Retire fragile in-place programmatic rollback**: Return explicit `unsupported_operation` on `eda.rollback` and preserve live state with `partial_mutation_possible=True` on validation failure instead of implicit single-step `odesign.Undo()`.
- **3-mode `save_policy` with project-wide save scope guard**: Guard against silent `save_project()` on project-wide scopes, reporting `source_disk_state`, `target_dirty`, and `save_result`.
- **Two-stage honest cancellation & `branch_name` conflict guard**: Distinguish `cancellation_requested` vs confirmed `cancelled`, protect terminal job states, conflict-fail on existing `branch_name`, and depend on `eda-bridge-runtime>=0.6.0a2,<0.7`.

## 0.6.0a1 - 2026-12-06

- **Compatible with `eda-bridge-runtime` v0.6 (`>=0.5.0a5,<0.7`)**: Relax upper dependency bound from `<0.6` to `<0.7` so `ansysem-agent-bridge`, `ads-agent-bridge`, and `virtuoso-agent-bridge` co-install cleanly in one environment alongside `eda-bridge-runtime==0.6.0a1`.
- **Ecosystem cross-links**: Added [Virtuoso Agent Bridge](https://github.com/cottman99/virtuoso-agent-bridge) across bilingual `README.md` / `README.zh-CN.md`.

## 0.5.0a6 - 2026-12-06

- **Honest execution & user-owned isolation across `README.md`, `README.zh-CN.md`, `docs/CONTEXT_GUIDE.md`, `ansysem-agent-bridge` Skill, and `runtime_adapter.py`**:
  - Fix stale FAQ #1 and hero tagline to accurately state that default execution is direct in-place (`mode="live"` pure edits do not auto-save; `mode="background"` runs in-place and follows native AEDT `Analyze` save/`.aedtresults` behavior).
  - Clarify that the bridge never auto-guesses AEDT branching (project `$variables`, dynamic links, multi-hour `.aedtresults` solutions)—users decide when/how to copy in AEDT and click `Copy for AI`, or explicitly request `branch_name` / `mode="copy_solve"`.
  - Soften `rollback_warning` in `runtime_adapter.py` so it stops pushing automatic `branch_name` creation on every live edit.
- **Single-source-of-truth README & decoupled runtime baseline**: Deduplicate the full 5-scenario Codex matrix into a concise 2-line daily rule linking to `eda-bridge-runtime`, and keep the Protocol v2 dependency at `eda-bridge-runtime>=0.5.0a5,<0.6` so future runtime updates no longer force lockstep bridge releases.

## 0.5.0a5 - 2026-12-06

- Clarify bilingual `README.md`, `README.zh-CN.md`, and `docs/CONTEXT_GUIDE.md` with the 5-scenario Codex card table, 2-line daily rule (local vs `/ui` vs remote desktop `mstsc`/RDP/VNC plain-text forwarding), and Windows / macOS / Linux controller support.
- Require `eda-bridge-runtime>=0.5.0a5,<0.6` (which adds Linux Wayland `wl-copy` support alongside Windows, macOS `pbcopy`, and Linux X11 `xclip`/`xsel`).

## 0.5.0a4 - 2026-12-06

- **Dual-format fallback-preserving clipboard in AEDT `Copy for AI` (`aedt_context_tool.py`)**: Write both UTF-16 `CF_UNICODETEXT` and companion Microsoft `CF_HTML` (`<span resource-mention-resource-uri="eda://c/<id>" resource-mention-server="..." resource-mention-title="...">[Label](mcp-resource://…)</span>`) on Windows (`opt-out` via `EDA_COPY_HTML=0`).
  - `Ctrl+V` pasting into **Codex Desktop App & Codex VS Code** now collapses directly into native clickable `resourceMention` cards, with zero side effects on DeepSeek Harness (`DSH`), Claude Desktop, ZCode, WorkBuddy, or CLIs.
- Require `eda-bridge-runtime>=0.5.0a4,<0.6`.

## 0.5.0a3 - 2026-12-06

- Fix live `validate_code` rejecting normal return dicts lacking a magic `"status": "passed"` key (preventing false rollback in live AEDT sessions).
- Eliminate redundant 2nd AEDT cold start (`fresh_reopen`) when `validate_code` is omitted, and skip full `.aedb`/`.aedt` SHA-256 hashing when `source_fingerprints` is not required.
- Support Plan A lean execution lanes:
  - `eda.run(mode="live")` (default; alias `"live_patch"`): direct live AEDT edits with single `Undo` or `branch_name` rollback and zero implicit save.
  - `eda.run(mode="background")` (`isolate_copy=False`, `strategy="in_place"`): detached zero-copy in-place solve with artifacts isolated under `<agent_home>/runs/<patch_id>/artifacts`.
  - `eda.run(mode="copy_solve")` (`isolate_copy=True`): explicit opt-in bounded isolated copy under `<agent_home>/isolated_runs/<patch_id>/` (auto-pruned to at most 3 runs unless `stage_dir` is set).
- Skip Worker admission ticket checks when `leases` is empty.
- Require `eda-bridge-runtime>=0.5.0a3,<0.6` (which also adds `hfss3dlayout` and Ansys product aliases to `normalize_eda_name`).

## 0.5.0a2 - 2026-12-05

- Emit native capsule-ready copy links by default from **`Copy for AI`** (`[HFSS@host · <Design> · <Selection>](mcp-resource://eda-bridge-runtime/eda%3A%2F%2Fc%2F<id>)`, configurable via `EDA_COPY_LINK_FORMAT=mcp-resource|eda|at` and `EDA_MCP_SERVER_NAME`) while preserving canonical `eda.context-ref/v1` JSON (`uri: "eda://c/<id>"`).
- Extend `normalize_context_id()` to parse `mcp-resource://<server>/eda%3A%2F%2Fc%2F<id>`, `@<server>:eda://c/<id>`, and Markdown links alongside `eda://c/<id>` and bare IDs.
- Require `eda-bridge-runtime>=0.5.0a2,<0.6` for native Codex `openai/mentions`, live `eda://live/<connection>` resources, and real-time `notifications/resources/list_changed` push.

## 0.5.0a1 - 2026-12-05

- Upgrade to Protocol v2 (`eda-bridge.protocol/v2`, `eda-runtime.handshake/v2`) with the 13 canonical bridge operations (`bridge.info`, `context.list`, `context.get`, `docs.status`, `docs.query`, `docs.get`, `docs.symbol`, `job.status`, `job.cancel`, `eda.inspect`, `eda.live_patch`, `eda.copy_solve`, `eda.rollback`) and flat response payloads.
- Replace the multi-button desktop UI with a single IronPython-first **`Copy for AI`** action (~15–50 ms, zero `ansys.aedt.core` cold import, stat-only revision, zero modal popups, direct tree `/Item` `branch_items` JSON capture) persisting atomic `eda.context-ref/v1` records (`~/.ansysem-agent/contexts/<id>.json`, 200-entry ring buffer) and copying short Markdown links (`[HFSS@host · Design · Object](eda://c/<id>)`).
- Harden additive `RightClickMenu.xml` installation with AEDT's 100-entry custom-menu guard and automatic upgrade pruning of stale Automation tab buttons, legacy toolkit directories, and removed helper scripts.
- Add first-class standalone 3D HFSS `.aedt` (`ansys.pyaedt.hfss`) and generic AEDT (`ansys.pyaedt.desktop`) `copy_solve` parity alongside `.aedt` + `.aedb` HFSS 3D Layout (`ansys.pyaedt.hfss3dlayout`) and offline `.aedb` (`ansys.pyedb`), with `.prof`/`profile.txt` + `progress.json` progress tailing, clean cancel & isolated PID-tree reaping, and exact captured `(pid, port)` live session targeting.
- Expose version-matched local documentation search and AST SDK symbol lookup across installed `pyaedt`, `pyedb`, and built-in `AnsysCopySolveHelpers`.
- Remove deprecated pre-v0.5 desktop popovers, hotkey daemons, multi-button staging workflows, and legacy pre-v2 operation/workspace/experience modules.
- Require `eda-bridge-runtime>=0.5.0a1,<0.6`; upgrade Runtime and Bridge packages together.

## 0.4.0a1 - 2026-12-04

- Add vNext `inspect`, `live_patch` (with `aedt_undo` and atomic `branch_name` rollback), and detached `copy_solve` execution with solver progress tracking.
- Expose TTL-cached live AEDT `design_manifest` inspection (setups, sweeps, excitations, variables) in `eda.context` and index `helpers.py` inside `sdk_docs`.
- Update the pre-warmed GTK3/Tk `popover_daemon` and `StageSelectionforAgent` add-in to emit immutable `[@eda:Sn ...]` handles and explicit `single` / `batch` / `none` (`Enter` / `Ctrl+Enter` / `+ Stage`) copy intents.
- Require `eda-bridge-runtime>=0.3.0a1,<0.4`; upgrade Runtime and Bridge packages together.

## 0.3.0a3 - 2026-10-24

- Select multiple project-tree items and copy their complete paths in one plaintext Context.
- Toggle items with a click, or use Select all and Clear; retain single-item compatibility.
- Verify every selected item in one AEDT connection before changing the clipboard.
- Include illustrated Ansys, ADS, and Agent-input instructions with Linux native evidence.

## 0.3.0a2 - 2026-10-23

- Copy readable project/design Context JSON from the AEDT Automation tab.
- Add HFSS and HFSS 3D Layout project-tree context menus, canvas selections, and explicit branch-local item selection.
- Capture menu targets before launching the Bridge and preserve the previous menu configuration during installation and repair.
- Install and verify the Context buttons during setup in the actual configured PersonalLib.
- Back up and repair registered add-ins after package or Python environment upgrades.
- Launch button actions through their registered Python profile and retain Linux clipboard ownership after the dialog closes.
- Remove the repair registration when the add-in is uninstalled.
- Use whitespace-free toolkit paths so Linux AEDT displays and launches the buttons; migrate old paths during upgrade.
- Keep project-tree menus focused on nodes; copy canvas selections from Automation.

## 0.3.0a1 - 2026-10-23

- Use official Python through one `native.execute` contract with independent live/background/offline modes and observe/mutate effects.
- Share Worker resource admission, idempotency, cancellation, structured errors and durable evidence across retained entry points.
- Prepare private versioned knowledge automatically; missing Markdown or experience does not disable execution.
- Preserve Runtime protocol pipes when launching a configured Windows Python environment.
- Remove the old native protocol and raw unsafe execution paths. Upgrade selected Bridges and Runtime together.

- Verify source fingerprints for relative source paths before opening the SDK.
