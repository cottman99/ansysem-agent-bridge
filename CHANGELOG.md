# Changelog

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
