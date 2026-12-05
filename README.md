# AnsysEM Agent Bridge

<p align="center">
  <img src="docs/assets/readme/logo.png" width="150" alt="AnsysEM Agent Bridge logo">
</p>

<p align="center"><strong>Select geometry, ports, or setups in Ansys AEDT—then inspect, tune with undo, or solve on a protected copy without ever turning your original project into a scratchpad.</strong></p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> ·
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="PyPI" src="https://img.shields.io/pypi/v/ansysem-agent-bridge"></a>
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="Python" src="https://img.shields.io/pypi/pyversions/ansysem-agent-bridge"></a>
  <a href="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/cottman99/ansysem-agent-bridge"></a>
</p>

**AnsysEM Agent Bridge** is an open-source **MCP-ready Python automation bridge for Ansys Electronics Desktop (AEDT)** (**HFSS**, **HFSS 3D Layout**, **PyAEDT**, and **PyEDB**) on **Windows and Linux**. Paired with [EDA Bridge Runtime](https://github.com/cottman99/eda-bridge-runtime) (`>=0.3.0a1,<0.4`), it enables **Codex**, **Antigravity**, **Claude Code**, **Cursor**, **Pi**, and **DeepSeek Harness** to capture tree/canvas objects as `[@eda:Sn ...]` handles, apply undoable live tweaks, and run detached EM solves with live progress monitoring.

![An RF engineer goes from substrate stackup and ports through an EM solve to an S-parameter result](docs/assets/readme/ansysem-engineer-workflow-v3.png)

---

## Live Showcase: Point-and-Ask & Real Native AEDT Windows

### 1. Fast Point-and-Ask Popover Right Over AEDT (`Enter` / `+ 暂存` / `Ctrl+Enter`)

Select any geometry, port, setup, or boundary inside **HFSS** or **HFSS 3D Layout**, add a concise note in the instant popup bar, and press `Enter` (copy handle `[@eda:S2 ...]`), `+ 暂存 / Stage` (queue silently), or `Ctrl+Enter` (copy the full queued batch):

![Real Ansys AEDT 2026 R1 HFSS 3D Layout window with the Point-and-Ask annotation popover queuing S1 and S2](docs/assets/readme/showcase-aedt-popover.png)

> **Real conversation turn:**
> ```text
> You:  Clone [@eda:S2 HFSS_TwoPort_Demo:MicrostripDemo] to a protected copy,
>       solve 1–5 GHz, export S11/S21 CSV, and leave the S-parameter report open in AEDT.
> Agent: Inspects stackup, ports & Setup1 → copies complete .aedt + .aedb bundle →
>        streams solve progress → verifies finite S-parameters & fresh-reopened Report.
> ```

### 2. Real Native AEDT Stackup, Multi-Item Tree Menus & S-Parameter Reports

| Model Built & Freshly Reopened in AEDT | Native S-Parameter Report Left in Project |
| --- | --- |
| ![Native AEDT layout window showing the project, TOP SUB GND stackup, trace and edge ports](docs/assets/readme/ansys-native-layout-stackup.png) | ![Native AEDT S-parameter report from the solved public two-port acceptance](docs/assets/readme/ansys-native-s-parameters.png) |

You can also multi-select setups/boundaries from the project-tree right-click menu (**Copy Agent Context...**) or copy canvas selections from the **Automation** tab (**Stage Selection for Agent**, **Use Current Design with Agent**, **Copy Agent Context**, **Agent Connection Status**):

| Project-Tree Multi-Selection Menu | Automation Tab Canvas Capture |
| --- | --- |
| ![Project-tree multi-selection](docs/images/context-tree-multiselect.png) | ![Canvas selection](docs/images/context-canvas.png) |

See the updated [Context & Point-and-Ask Guide](docs/CONTEXT_GUIDE.md), or download the legacy guides: [Linux-Ansys-Guide.pdf](https://github.com/cottman99/ansysem-agent-bridge/releases/download/v0.4.0a1/Linux-Ansys-Guide.pdf) · [EDA-Context-Guide.pdf](https://github.com/cottman99/ansysem-agent-bridge/releases/download/v0.4.0a1/EDA-Context-Guide.pdf).

---

## 3-Minute Quick Start

### Scenario A — Single PC (AI Client + AEDT on One Machine)

```console
# 1. Install ansysem-agent-bridge + eda-runtime CLI together
pipx install --include-deps ansysem-agent-bridge

# 2. Pin your exact AEDT installation (never silently picks an unintended version)
ansysem-agent --pretty setup \
  --aedt-root /path/to/AnsysEM/v261 \
  --version 2026.1 \
  --personal-lib /path/to/your/AEDT/PersonalLib \
  --docs-root /path/to/private/local/docs

# 3. Auto-discover and register with EDA Bridge Runtime
eda-runtime connect --local
ansysem-agent --pretty doctor
```

### Scenario B — Laptop AI Client + Remote Linux AEDT Server (SSH)

1. **On the remote Linux AEDT server**: `pipx install ansysem-agent-bridge` and run `ansysem-agent --pretty setup ...` (pass `--skip-context-addin` for deliberately headless servers).
2. **On your laptop**: install `eda-bridge-runtime==0.3.0a1` and register the SSH server in one command: `eda-runtime connect --ssh user@aedt-server` (`eda-runtime ui` enables automatic X11/Xvfb selection sync to your laptop clipboard).

To install or refresh the menus directly inside an active AEDT session:

```console
ansysem-agent --profile <profile> context-addin install --version <version> --port <port> --process-id <pid>
```

### Connect Any MCP Client

Add to **Antigravity**, **Claude Code**, **Cursor**, or any MCP client (`mcpServers` — your client launches stdio MCP automatically):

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

Or install the isolated Codex vNext profile via `eda-runtime agent-profile codex install --surface vnext`.

---

## How Operations Stay Safe (3 Execution Tiers)

| Mode | What Happens in AEDT / PyEDB | File Safety |
| --- | --- | --- |
| **`inspect`** | Returns current setups, sweeps, excitations, variables, and local version-matched PyAEDT/PyEDB API references | **Read-only** (zero writes to `.aedt`/`.aedb`) |
| **`live_patch`** | Attaches to your exact open AEDT session (`version`, `port`, `pid`, `project`, `design`) with native AEDT undo & atomic branch rollback | **Reversible in-place** (never saves implicitly) |
| **`copy_solve`** | Clones the complete `.aedt` + `.aedb` bundle to a protected candidate workspace, runs detached EM solves with live progress & cancel, and verifies fresh reopen | **Isolated copy** (original project untouched) |

For deterministic CLI batch runs:

```console
ansysem-agent --pretty --profile <profile-id> \
  model apply --plan /path/to/operation-plan.json --redact-paths
```

---

## Real AEDT Evidence & Observed Performance

> **Scope note:** Metrics below come from bounded public synthetic acceptance tests, not general solver speed guarantees. A screenshot alone never proves EM mesh convergence; acceptance gates verify bundle completeness, finite frequency points, CSV/Touchstone exports, and fresh reopen.

### HFSS 3D Layout Build-to-Report Acceptance

- Started from a blank HFSS 3D Layout project, built two materials, `GND / SUB / TOP` stackup, ground plane, signal trace, `P1` / `P2` edge ports, and `Setup1`, solved 5 frequencies (1–5 GHz), exported finite S-parameters to CSV, and persisted & fresh-reopened the native Report ([Linux AEDT 2026 R1 acceptance](docs/VALIDATION_AEDT_2026R1_LINUX.md) · [build-to-report evidence](docs/VALIDATION_2026-08-30_HFSS3DLAYOUT_WORKFLOW.md)).

### Sub-Second Supervised Live Edits (`0.2.0a12` / `0.3.0a1` Baseline)

![Observed supervised live-edit latency in ADS and AEDT](docs/assets/readme/supervised-live-edit-latency.png)

| Supervised live operation (AEDT 2026 R1) | Observed time | Guarantee |
| --- | ---: | --- |
| Warm live-edit call | **296–453 ms** | Reuses bound live AEDT session |
| Create `2 mm × 1 mm` rectangle on `TOP` + readback | **937 ms** | Verifies exact geometry properties |
| Exact idempotent replay | **12 ms** | Zero duplicate objects |
| Fingerprint-checked patch rollback | **204 ms** | Confirms only the named rectangle was removed |

Both Codex and Pi Agent independently passed the create, replay, and rollback contract ([live-edit evidence](docs/VALIDATION_2026-08-31_LIVE_EDIT.md)).

---

## Safety & Privacy Boundaries

- Never guesses an unverified foreground AEDT window or silently upgrades to a different AEDT version.
- Never judges an HFSS 3D Layout project from a lone `.aedt` file without its `.aedb` bundle.
- Original projects never act as solver scratchpads; live GUI tweaks never auto-save or force-kill AEDT.
- Customer models, `.aedt`/`.aedb` bundles, private paths, and vendor docs stay strictly on the AEDT host.

---

## FAQ & Documentation Index

<details>
<summary><strong>1. Can AI edits or HFSS solves corrupt my original <code>.aedt</code> / <code>.aedb</code> project?</strong></summary>
<p>No by default. Long solves clone a complete candidate bundle via <code>copy_solve</code>, and supervised GUI edits support instant AEDT undo / branch rollback with zero implicit disk save.</p>
</details>

<details>
<summary><strong>2. Does it support offline PyEDB without launching the full AEDT GUI?</strong></summary>
<p>Yes. You can inspect and modify layout EDBs offline with PyEDB, run background AEDT jobs, or attach to an open GUI session through the same unified contract.</p>
</details>

<details>
<summary><strong>3. What if I ran <code>pipx install ansysem-agent-bridge</code> without <code>--include-deps</code>?</strong></summary>
<p><code>eda-runtime</code> won't be on your <code>PATH</code>. Reinstall with <code>pipx install --include-deps --force ansysem-agent-bridge</code> or <code>python -m pip install "eda-bridge-runtime==0.3.0a1"</code>.</p>
</details>

<details>
<summary><strong>4. How do I stop a long HFSS sweep?</strong></summary>
<p>Ask your Agent to cancel via <code>eda.job</code>, or click cancel in the Environment Center Web UI / DeepSeek Harness dock—the detached solver exits cleanly without harming your original project.</p>
</details>

- [Capability & evidence matrix](docs/CAPABILITY_MATRIX.md) · [Operation classification](docs/OPERATION_CLASSIFICATION.md)
- [Candidate workspace lifecycle](docs/WORKSPACE_LIFECYCLE.md) · [Execution context contract](docs/EXECUTION_CONTEXT_CONTRACT.md)
- [Architecture](docs/ARCHITECTURE.md) · [Native execution](docs/NATIVE_EXECUTION.md) · [Illustrated context guide](docs/CONTEXT_GUIDE.md)
- [Release contract](docs/RELEASE_CONTRACT.md) · [Security policy](SECURITY.md) · [Changelog](CHANGELOG.md)
- [Linux AEDT 2026 R1 acceptance](docs/VALIDATION_AEDT_2026R1_LINUX.md) · [HFSS 3D Layout workflow](docs/VALIDATION_2026-08-30_HFSS3DLAYOUT_WORKFLOW.md) · [Live-edit evidence](docs/VALIDATION_2026-08-31_LIVE_EDIT.md)
