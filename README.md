# AnsysEM Agent Bridge

<p align="center">
  <img src="docs/assets/readme/logo.png" width="150" alt="AnsysEM Agent Bridge logo">
</p>

<p align="center"><strong>From stackup, geometry, and ports to a solved native report—without using the original AEDT project as a scratchpad.</strong></p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> ·
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="PyPI" src="https://img.shields.io/pypi/v/ansysem-agent-bridge"></a>
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="Python" src="https://img.shields.io/pypi/pyversions/ansysem-agent-bridge"></a>
  <a href="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/cottman99/ansysem-agent-bridge"></a>
</p>

**AnsysEM Agent Bridge** is an open-source **MCP-ready Python automation bridge for Ansys Electronics Desktop (AEDT)** (**HFSS**, **HFSS 3D Layout**, **PyAEDT**, and **PyEDB**) on **Windows and Linux**. Together with [EDA Bridge Runtime](https://github.com/cottman99/eda-bridge-runtime) (`>=0.3.0a1,<0.4`), it enables **Codex**, **Antigravity**, **Claude Code**, **Cursor**, **Pi**, and **DeepSeek Harness** to capture tree/canvas selections as Point-and-Ask `[@eda:Sn ...]` handles, inspect TTL-cached live AEDT manifests, perform `aedt_undo` / `branch_name` reversible edits, and execute detached `copy_solve` EM simulations with live solver progress tracking.

![An RF engineer goes from substrate stackup and ports through an EM solve to an S-parameter result](docs/assets/readme/ansysem-engineer-workflow-v3.png)

---

## vNext Execution Architecture (`0.4.0a1`)

AnsysEM Agent Bridge `0.4.0a1` separates SDK choice (PyAEDT, PyEDB, or native gRPC) from execution safety mode:

![AnsysEM Agent Bridge v0.4.0a1 three execution modes inspect, live_patch, and copy_solve](docs/assets/readme/ansysem-vnext-execution-modes.png)

| Mode | What Happens in AEDT / PyEDB | Mutability & Rollback |
| --- | --- | --- |
| **`inspect`** | Surfaces TTL-cached live `design_manifest` (setups, sweeps, excitations, variables) in `eda.context` and indexes `helpers.py` inside `sdk_docs` | **Read-only** (zero writes to `.aedt`/`.aedb`) |
| **`live_patch`** | Attaches to the exact bound AEDT session (`version`, `port`, `pid`, `project`, `design`) with `aedt_undo` and atomic `branch_name` rollback | **Reversible in-place** (no implicit save) |
| **`copy_solve`** | Clones the full `.aedt` + `.aedb` bundle to a protected candidate workspace, runs detached EM solves with progress streaming, and passes fresh reopen checks | **Isolated copy** (original project protected) |

---

## Point-and-Ask Add-In (`popover_daemon` & Tree Menus)

Select any project-tree setup, boundary, report, or canvas geometry inside **HFSS** or **HFSS 3D Layout**, annotate your intent in the pre-warmed GTK3/Tk `popover_daemon`, and paste immutable `[@eda:Sn ...]` handles straight into your AI conversation.

![Four-step Point-and-Ask workflow from AEDT tree/canvas selection to verified solve](docs/assets/readme/vnext-point-and-ask-flow.png)

- **One-keystroke staging**: Press `Enter` (`single` copy), `+ Stage` (`none`, queue silently in the 50-item ring buffer), or `Ctrl+Enter` (`batch` copy across tools and SSH hosts).
- **Add-in surfaces in AEDT**:
  - **Project tree right-click (`Copy Agent Context...` / `StageSelectionforAgent`)**: Multi-item selection with complete hierarchy path resolution.
  - **Automation tab**: **Stage Selection for Agent**, **Use Current Design with Agent**, **Copy Agent Context**, and **Agent Connection Status**.
  - **Backward compatibility**: Classic `EDA_CONTEXT:v2:` readable JSON + checksum and Base64 contexts remain 100% supported.

See the [execution context contract](docs/EXECUTION_CONTEXT_CONTRACT.md), [illustrated context guide](docs/CONTEXT_GUIDE.md), or download [Linux-Ansys-Guide.pdf](https://github.com/cottman99/ansysem-agent-bridge/releases/download/v0.4.0a1/Linux-Ansys-Guide.pdf) / [EDA-Context-Guide.pdf](https://github.com/cottman99/ansysem-agent-bridge/releases/download/v0.4.0a1/EDA-Context-Guide.pdf).

---

## 10-Second Quick Start

### 1. Install on the AEDT Host

```console
pipx install ansysem-agent-bridge
ansysem-agent --pretty doctor
```

Installing `ansysem-agent-bridge 0.4.0a1` automatically installs compatible `eda-bridge-runtime>=0.3.0a1,<0.4`. Pin an exact AEDT installation instead of guessing the newest release:

```console
ansysem-agent --pretty setup \
  --aedt-root /path/to/AnsysEM/v261 \
  --version 2026.1 \
  --personal-lib /path/to/your/AEDT/PersonalLib \
  --docs-root /path/to/private/local/docs
```

To install or refresh the interactive add-in inside a running AEDT session (use `--skip-context-addin` during `setup` for headless servers):

```console
ansysem-agent --profile <profile> context-addin install --version <version> --port <port> --process-id <pid>
```

### 2. Connect Your AI Client (Copy-Ready MCP Config)

Add the vNext MCP server to **Antigravity**, **Claude Code**, **Cursor**, or any standard MCP client (`mcpServers`):

```json
{
  "mcpServers": {
    "eda-bridge-runtime": {
      "command": "eda-runtime",
      "args": ["mcp", "serve", "--surface", "vnext"]
    }
  }
}
```

Or expose the Bridge cleanly to Runtime on local/SSH AEDT workstations:

```console
ansysem-agent runtime serve
```

---

## Real Native AEDT Results & Performance Baselines

> **Scope note:** All metrics below are bounded observations from synthetic public testbenches, not general statistical solver guarantees. A screenshot alone never proves convergence or EM accuracy; acceptance gates verify bundle integrity, finite frequencies, exported CSV/Touchstone files, and fresh reopen.

### HFSS 3D Layout Build-to-Report Acceptance (Real AEDT Windows)

| Model built and freshly reopened in AEDT | Native S-parameter report persisted in AEDT |
| --- | --- |
| ![Native AEDT layout window showing the project, TOP SUB GND stackup, trace and edge ports](docs/assets/readme/ansys-native-layout-stackup.png) | ![Native AEDT S-parameter report from the solved public two-port acceptance](docs/assets/readme/ansys-native-s-parameters.png) |

The public AEDT 2026 R1 acceptance completed the end-to-end journey on Linux & Windows:

- Created a blank HFSS 3D Layout project, defined two materials + `GND / SUB / TOP` stackup, built ground plane, signal trace, `P1` / `P2` edge ports, and `Setup1`;
- Solved five explicit frequencies from 1 to 5 GHz, exported finite S-parameter data to CSV, created and saved the native AEDT report;
- Closed and freshly reopened the project cleanly before acceptance ([Linux AEDT 2026 R1 acceptance](docs/VALIDATION_AEDT_2026R1_LINUX.md) · [build-to-report evidence](docs/VALIDATION_2026-08-30_HFSS3DLAYOUT_WORKFLOW.md)).

### Sub-Second Supervised Live-Edit Latency (`0.2.0a12` / `0.3.0a1` Baseline)

![Observed supervised live-edit latency in ADS and AEDT](docs/assets/readme/supervised-live-edit-latency.png)

| Supervised live operation (AEDT 2026 R1) | Observed time | Guarantee |
| --- | ---: | --- |
| Warm live-edit call | **296–453 ms** | Reuses bound live AEDT gRPC process |
| Create `2 mm × 1 mm` rectangle on `TOP` + readback | **937 ms** | Reads back exact geometry properties |
| Exact idempotent replay | **12 ms** | Zero duplicate objects |
| Fingerprint-checked patch rollback | **204 ms** | Confirms only the named object was removed |

Both Codex and Pi Agent independently passed the create, replay, and rollback contract ([live-edit evidence](docs/VALIDATION_2026-08-31_LIVE_EDIT.md)).

---

## Protected Candidate Workflow (`copy_solve` & Checkpoints)

1. Capture or resolve the exact AEDT target (`[@eda:Sn ...]` or `EDA_CONTEXT:v2:`).
2. Inspect live `design_manifest` read-only via `eda.inspect`.
3. For small supervised tweaks in an open GUI, run `live_patch` with `aedt_undo` / `branch_name` rollback.
4. For unattended edits or EM sweeps, clone `.aedt` + `.aedb` to a protected candidate workspace via `copy_solve`, monitor solver progress in `eda.job`, verify after fresh reopen, and promote only when requested ([candidate workspace lifecycle](docs/WORKSPACE_LIFECYCLE.md)).

For deterministic CLI plan execution:

```console
ansysem-agent --pretty --profile <profile-id> \
  model apply --plan /path/to/operation-plan.json --redact-paths
```

---

## What You Can Ask Your Agent

| Natural-language request | What AnsysEM Agent Bridge checks |
| --- | --- |
| *"Which AEDT version, project, and design am I bound to?"* | Verifies explicit version, project, design, editor, PID, display, and runtime profile |
| *"Inspect `[@eda:S1 Port1]` setups and variables read-only."* | Returns TTL-cached `design_manifest`, bundle checks, and parameter values cleanly |
| *"Find the PyAEDT / PyEDB API for this AEDT version."* | Searches private local vendor documentation + indexed `helpers.py` without launching AEDT |
| *"Adjust this trace/variable in the live AEDT window without saving."* | Runs `live_patch` inside the bound GUI process with readback and undo/branch rollback |
| *"Clone and solve 1–5 GHz, export S11/S21, and stream progress."* | Runs detached `copy_solve` on a candidate bundle with live `eda.job` progress & cancel support |
| *"The SSH connection dropped—did HFSS finish?"* | Reads durable job receipt and solver events without restarting the solve |

See the [capability matrix](docs/CAPABILITY_MATRIX.md) for every stop rule.

---

## Safety & Privacy Boundaries

- No implicit newest-version or unverified foreground-window guessing.
- Never judges an HFSS 3D Layout bundle from a standalone `.aedt` file alone.
- Original projects never act as solver scratchpads during `copy_solve`; live GUI edits never implicitly save or force-kill user windows.
- Official PyAEDT / PyEDB / gRPC runs through governed transactions even when optional Markdown packs are absent ([native execution](docs/NATIVE_EXECUTION.md)).
- Customer models, `.aedt`/`.aedb` files, private paths, and vendor docs never leave the AEDT host.

---

## FAQ

<details>
<summary><strong>1. Can AI edits or EM solves overwrite my original <code>.aedt</code> / <code>.aedb</code> project?</strong></summary>
<p>No by default. Solves run inside detached <code>copy_solve</code> candidate bundles so the original project stays untouched, and supervised GUI tweaks use <code>aedt_undo</code> or atomic <code>branch_name</code> rollback without implicit save.</p>
</details>

<details>
<summary><strong>2. What does <code>v0.4.0a1</code> add on top of <code>0.3.x</code>?</strong></summary>
<p><code>0.4.0a1</code> adds the pre-warmed GTK3/Tk Point-and-Ask popover emitting immutable <code>[@eda:Sn ...]</code> handles, TTL-cached live AEDT <code>design_manifest</code> in <code>eda.context</code>, <code>helpers.py</code> indexing in <code>sdk_docs</code>, atomic <code>branch_name</code> / <code>aedt_undo</code> rollback, and detached <code>copy_solve</code> with live solver progress tracking.</p>
</details>

<details>
<summary><strong>3. Does PyEDB work offline without opening the full AEDT GUI?</strong></summary>
<p>Yes. AnsysEM Agent Bridge separates SDK choice from execution mode so offline PyEDB inspection/edits, background AEDT, and bound GUI AEDT sessions share one contract.</p>
</details>

<details>
<summary><strong>4. How do I stop a long HFSS sweep started by an Agent?</strong></summary>
<p>Call <code>eda.job</code> cancellation (or click cancel in DeepSeek Harness / Environment Center UI) using the durable job ID; the detached worker terminates cleanly without corrupting the original project.</p>
</details>

---

## Documentation Index

- [Capability & evidence matrix](docs/CAPABILITY_MATRIX.md) · [Operation classification](docs/OPERATION_CLASSIFICATION.md)
- [Candidate workspace lifecycle](docs/WORKSPACE_LIFECYCLE.md) · [Execution context contract](docs/EXECUTION_CONTEXT_CONTRACT.md)
- [Architecture](docs/ARCHITECTURE.md) · [Native execution and migration](docs/NATIVE_EXECUTION.md)
- [Illustrated context guide](docs/CONTEXT_GUIDE.md) · [Release contract](docs/RELEASE_CONTRACT.md) · [Security policy](SECURITY.md)
- [Sanitized Linux acceptance](docs/VALIDATION_AEDT_2026R1_LINUX.md) · [Build-to-report acceptance](docs/VALIDATION_2026-08-30_HFSS3DLAYOUT_WORKFLOW.md) · [Live-edit evidence](docs/VALIDATION_2026-08-31_LIVE_EDIT.md)
