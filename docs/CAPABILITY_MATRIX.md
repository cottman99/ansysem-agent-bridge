# AnsysEM Agent Bridge — Capability, Version & Boundary Matrix (`v0.6.0a6`)

This document is the single source of truth for **Ansys Electronics Desktop (AEDT)** capabilities, version/OS coverage, `Copy for AI` surface precision, and confirmed vendor API boundaries. It is updated as AEDT versions and bridge capabilities evolve.

## Status Legend

- **`✅ Verified`**: Exercised and confirmed against a real AEDT installation on the listed version and OS.
- **`🟡 Partial / Degraded`**: Works with an explicit, honest degradation or narrower scope.
- **`🧪 Day-0 / Unverified`**: Implemented against official SDK/API specs, pending live verification on that target version/OS.
- **`⛔ Vendor Limit`**: Confirmed upstream Ansys AEDT API / XSD / UI boundary (with exact technical evidence below).
- **`➖ N/A`**: Not applicable to this version or platform.

---

## 1. AEDT Version × OS Support

| AEDT Version | Windows | Linux | Notes |
| :--- | :---: | :---: | :--- |
| **AEDT 2026 R1 (`v261`)** | ✅ Verified | ✅ Verified | Full standalone 3D HFSS (`.aedt`), HFSS 3D Layout (`.aedt`+`.aedb`), PyAEDT, PyEDB, persistent live worker, and cached inverted docs index |
| **AEDT 2025 R1 / R2** | 🧪 Day-0 / Unverified | 🧪 Day-0 / Unverified | Compatible via explicit `--aedt-root` / `--version` pinning |

---

## 2. `Copy for AI` Surface, Entry Point & Selection Precision

| AEDT Window / Surface | Supported Entry Points | Windows Precision | Linux Precision | Notes |
| :--- | :--- | :---: | :---: | :--- |
| **3D Modeler Canvas (HFSS, Maxwell, Q3D, Icepak)** | **Automation tab `Copy for AI` button** | ✅ Verified | ✅ Verified | HFSS 2026 R1 uses a read-only Modeler child when GetActiveEditor is unavailable. Linux requires /usr/bin/xprop and an active X11 window for this fallback. The verified Linux case is a selected solid; canvas native right-click is a Vendor Limit (see Section 4) |
| **HFSS 3D Layout Canvas** | **Automation tab `Copy for AI` button** | ✅ Verified | ✅ Verified | Captures selected primitives/vias/ports/components |
| **Project Manager Tree — Project / Design / Folder Nodes** | **Tree right-click `Copy for AI`** | ✅ Verified | ✅ Verified | Exact project, design, and branch binding |
| **Project Manager Tree — Leaf `/Item` Nodes (Port, Setup, Report, Trace)** | **Tree right-click `Copy for AI`** | ✅ Verified | 🟡 Partial / Degraded | Windows resolves exact clicked leaf via `.NET UIAutomationClient`; Linux returns sibling `branch_items[]` with `branch_item_unresolved: true` |
| **Report / XY Plot / Smith Chart Window** | Automation tab (focus guard) / Tree `Results` right-click | 🟡 Partial / Degraded | ⛔ Vendor Limit | Windows UIA detects focused Report title and blocks stale 3D selection; neither OS exposes selected curves/markers inside a Report window |
| **Non-HFSS Solvers in `RightClickMenu.xml` (Circuit, Maxwell 3D/2D, Q3D, Icepak)** | Tree right-click (76/100 menu budget) | 🟡 Partial / Degraded | 🟡 Partial / Degraded | Folder-level coverage (`Analysis`, `Results`, etc.) within AEDT's 100-entry custom menu cap; 24-entry headroom reserved for user menus |

---

## 3. Execution, `save_policy`, Solvers & Docs (`Protocol v2`)

| Capability | Mechanism | Status | Boundary / Contract |
| :--- | :--- | :---: | :--- |
| **Read-Only Inspect (`eda.inspect`)** | Persistent session-keyed PyAEDT worker bound to exact `(pid, port)` | ✅ Verified | Strictly read-only; refuses to guess unbound windows or auto-open projects |
| **Live Edit (`eda.run mode="live"`)** | Synchronous PyAEDT live edit on exact `(pid, port)` + optional conflict-guarded `branch_name` | ✅ Verified | Governed by persistent 3-mode `save_policy`: `user_approval` (default, never auto-saves), `agent_decided`, or `auto_save` (project-wide save scope guard enforced) |
| **Programmatic Rollback (`eda.rollback`)** | Retired | ⛔ Vendor Limit | Explicitly returns `unsupported_operation`; engineers use native AEDT Undo or explicit `branch_name` / `copy_solve` |
| **Background / Isolated Solve (`eda.run`)** | Standalone 3D `.aedt` (`ansys.pyaedt.hfss`), `.aedt`+`.aedb` (`hfss3dlayout`), generic `desktop`, offline `ansys.pyedb` | ✅ Verified | Live `.prof`/`profile.txt` progress, zero-copy `mode="background"` or opt-in bounded `mode="copy_solve"` (max 3 copies); cancel reaps solver PID tree |
| **Local Version-Matched Docs (`eda.docs`)** | Cached inverted index + AST SDK symbol lookup (`pyaedt`, `pyedb`, `AnsysCopySolveHelpers`) | ✅ Verified | Private docs and `.aedt`/`.aedb` models stay strictly on the AEDT host |

---

## 4. Confirmed Vendor Hard Limits

| Boundary | Status | Official Evidence |
| :--- | :---: | :--- |
| **3D Modeler / Layout Canvas Native Right-Click** | ⛔ Vendor Limit | Official `config/UI/uiConfigMenuRCM.xsd` and `config/UI/ElectronicsDesktop/EM/RightClickMenu.xml` only expose `<DesignerMenu>` `<Context>` entries for the Project Manager tree—no graphics canvas right-click hook exists. |
| **Linux Project Manager Tree Leaf Resolution** | ⛔ Vendor Limit | `<UseProjectWindowSelectionContext>true</UseProjectWindowSelectionContext>` does not pass the clicked leaf item name into IronPython (`ScriptArgument` / `oDesktop`). Windows recovers it via `.NET UIAutomationClient`; Linux has no equivalent IronPython API and honestly reports `branch_item_unresolved: true` + `branch_items[]`. |
| **Active Report Window Trace / Marker Selection** | ⛔ Vendor Limit | AEDT IronPython has no public API to query selected curves or markers inside an open XY Plot / Smith Chart window, nor active MDI report tab focus on Linux. |
| **100-Entry Custom Menu Hard Cap** | ⛔ Vendor Limit | AEDT enforces a strict 100-entry total limit across `RightClickMenu*.xml`; the bridge uses 76/100 entries and guards against exceeding 100. |
