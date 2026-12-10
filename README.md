# AnsysEM Agent Bridge

<p align="center">
  <img src="docs/assets/readme/logo.png" width="136" alt="AnsysEM Agent Bridge logo">
</p>

<p align="center">
  <strong>Click <em>Copy for AI</em> in Ansys AEDT (Project Manager right-click or Automation tab, ~15–50 ms, zero popups), paste one short <code>eda://c/…</code> link, and inspect, live-patch with Undo, or run standalone 3D HFSS &amp; HFSS 3D Layout solves directly in-place or on an opt-in isolated copy.</strong>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> ·
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="PyPI" src="https://img.shields.io/pypi/v/ansysem-agent-bridge"></a>
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="Python" src="https://img.shields.io/pypi/pyversions/ansysem-agent-bridge"></a>
  <a href="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/cottman99/ansysem-agent-bridge"></a>
</p>

<p align="center">
  <img src="docs/assets/readme/v05-dsh-inline-chips.png" alt="DeepSeek Harness composer mixing local Keysight ADS and remote SSH HFSS as native inline chips" width="820">
</p>

**AnsysEM Agent Bridge (`v0.6.0a1`)** is an open-source **MCP-ready Python automation bridge for Ansys Electronics Desktop (AEDT)**—delivering first-class support for **standalone 3D HFSS (`.aedt`)**, **HFSS 3D Layout (`.aedt` + `.aedb`)**, **PyAEDT**, and **PyEDB** on **Windows and Linux** AEDT hosts.

Paired with [EDA Bridge Runtime](https://github.com/cottman99/eda-bridge-runtime) (`>=0.5.0a5,<0.7`, Protocol v2), it binds **11 verified AI clients** (including **Codex Desktop & VS Code**, **DeepSeek Harness**, **Claude Desktop / Code**, **Gemini CLI**, **OpenCode**, and **VS Code Chat**) on **Windows, macOS, or Linux** controllers strictly to the exact captured `(pid, port)` AEDT session with direct live edits, zero-copy background solves, and opt-in bounded isolated copies.

---

## How It Works in 10 Seconds

```mermaid
flowchart LR
    A["1. Select in HFSS / 3D Layout\nCopy for AI (Automation / Tree, 15-50 ms)"] -->|"IronPython-first JSON +\n[HFSS@host · Design · Port1](eda://c/9b4e10)"| B["2. Paste or @ in Any AI Client\nMix remote HFSS + local ADS freely"]
    B -->|"Protocol v2\nFast Lane + Exec Lane"| C["3. Exact (pid, port) & Copy-Solve\neda.inspect / eda.live_patch / eda.copy_solve"]
    C --> D["Standalone 3D .aedt & .aedt+.aedb\nLive .prof Progress + PID-Tree Cancel\nLocal Version-Matched AEDT Docs"]
```

- **Instant IronPython-first `Copy for AI` (~15–50 ms)**: Zero `ansys.aedt.core` cold import, zero `.aedb` hashing (stat-only `mtime`/`size` revision), zero modal dialogs, and zero view switching. Canvas object/sub-object selections copy from the **Automation tab** button; Project Manager tree right-click resolves the focused `/Item` on Windows when UI Automation focus is available and otherwise returns the parent branch's `branch_items` with explicit `branch_item_unresolved: true`.
- **One Automation button + guarded right-click menu**: Additive `RightClickMenu.xml` cloning (with `<UseProjectWindowSelectionContext>true</UseProjectWindowSelectionContext>`, covering HFSS, HFSS 3D Layout, Circuit, Maxwell, Q3D, and Icepak), AEDT's **100-entry custom-menu safety guard**, offline `--aedt-root` staging, and automatic **stale-artifact pruning** on upgrade.
- **Works cleanly across all 11 AI clients (zero-daemon dual clipboard)**: Copies `[HFSS@host · Design · Object](mcp-resource://eda-bridge-runtime/eda%3A%2F%2Fc%2F<id>)` alongside a fallback-preserving companion `CF_HTML` span on Windows (opt-out via `EDA_COPY_HTML=0`, configurable via `EDA_COPY_LINK_FORMAT=mcp-resource|eda|at`). **Codex Desktop & VS Code** turn local AEDT/`/ui` `Ctrl+V` and **`@` → `EDA Bridge Runtime`** into clickable native cards; **DeepSeek Harness** turns both **`@`** and **`Ctrl+V` paste** into blue inline chips everywhere; **Claude / Gemini / OpenCode / VS Code Chat** discover live **MCP Resources** automatically.

---

## Visual Showcase

### 1. Real Native AEDT 2026 R1 Outputs (28 GHz 3D HFSS Patch Antenna)

| Standalone 3D HFSS Model (`PatchAnt_28GHz.aedt`) | Native HFSS S11 Return-Loss Report (`-19.3 dB @ 28.88 GHz`) |
| :---: | :---: |
| ![Native Ansys 2026 R1 3D HFSS isometric view of a 28 GHz inset-fed patch antenna on Rogers RT/duroid 5880](docs/assets/readme/ansys-native-3d-hfss.png) | ![Native Ansys 2026 R1 HFSS return loss plot showing -19.3 dB resonance near 28.9 GHz](docs/assets/readme/ansys-native-s-parameters.png) |

> **Example engineering turn:**
> ```text
> You:   Sweep [HFSS@lab-gpu · PatchAnt · Port1](eda://c/9b4e10) over 24–32 GHz
>        (in-place or on an isolated copy), export S11 Touchstone + JSON, and verify passivity.
> Agent: Resolves eda://c/9b4e10 → inspects setups, ports & variables read-only (eda.inspect) →
>        runs detached solve (mode="background", or opt-in mode="copy_solve") →
>        streams live .prof / profile.txt progress → promotes sparams.json & .sNp.
> ```

### 2. Native Cards, `@` Pickers & `/ui` Console

<p align="center">
  <img src="docs/assets/readme/v05-codex-paste-cards.png" alt="Codex Desktop composer turning pasted Copy for AI links into native clickable resourceMention cards with zero client plugin" width="800">
</p>

| Codex Desktop App — Two-Step `@` (`@` → `EDA Bridge Runtime`) | DeepSeek Harness (`DSH`) — One-Step `@` + Paste-to-Chip |
| :---: | :---: |
| ![Codex Desktop App two-step @ picker showing red EDA Bridge Runtime scope chip with recent HFSS/ADS captures and live sessions](docs/assets/readme/v05-codex-at-picker.png) | ![DeepSeek Harness @ picker listing recent remote SSH HFSS and local ADS captures with live sessions and green EDA console button](docs/assets/readme/v05-dsh-at-picker.png) |
| *Local AEDT / `/ui` `Ctrl+V` and `@` → `EDA Bridge Runtime` both insert clickable native cards.* | *Type `@` directly for the top `EDA` section, or `Ctrl+V` paste anywhere (local or RDP/VNC) to auto-collapse into blue inline chips.* |

> **2-line daily rule (Windows, macOS & Linux controllers):**
> - **DeepSeek Harness (`DSH`)**: `Ctrl+V` or `@` works identically everywhere (local or over `mstsc`/VNC) and always renders blue inline chips.
> - **Codex Desktop / Codex VS Code**: local AEDT or `/ui` `Ctrl+V` turns straight into a clickable card; over remote desktop (`mstsc`/VNC), plain `Ctrl+V` still resolves cleanly via `eda.context`, or type **`@` → `EDA Bridge Runtime`** (newest capture is always on top) for a card. Full 5-scenario card table, link decoding & 11-client matrix: [EDA Bridge Runtime README](https://github.com/cottman99/eda-bridge-runtime#visual-showcase--how-to-read-cards-links--ui).

<p align="center">
  <img src="docs/assets/readme/v05-runtime-console.png" alt="EDA Bridge Runtime /ui management web console showing Connections, Active Jobs and Patches, and Recent Copies" width="760">
</p>

> **Reading links & `/ui` at a glance:** `[HFSS 3D@lab-gpu · PatchAnt · Port1](mcp-resource://eda-bridge-runtime/eda%3A%2F%2Fc%2F9b4e10)` encodes `<Tool>@<Host> · <Design> · <Selection>` + canonical `eda://c/<id>` (`eda://live/<conn>` binds the active AEDT session directly without clicking `Copy for AI`). In `eda-runtime serve` → `/ui` (or the green **`● EDA`** button in DSH), manage **`CONNECTIONS`** (`COPY LIVE` / `TEST`), track live EM progress in **`ACTIVE JOBS & PATCHES`** (`CANCEL` / `ROLLBACK`), and copy remote **`RECENT COPIES`**.

---

## 3-Minute Quick Start

### Option A — Single Workstation (AI Client + AEDT on One Machine)

```console
# 1. Install ansysem-agent-bridge + eda-runtime CLI together (Protocol v2)
pipx install --include-deps "ansysem-agent-bridge==0.6.0a1"

# 2. Pin your exact AEDT installation (never silently picks an unintended version)
ansysem-agent --pretty setup \
  --aedt-root /opt/ansys/v261 \
  --version 2026.1 \
  --personal-lib /path/to/your/AEDT/PersonalLib \
  --docs-root /path/to/private/local/docs

# 3. Auto-discover, register with EDA Bridge Runtime, and probe Protocol v2
eda-runtime connect --local
eda-runtime doctor --probe
```

Expected green check from `eda-runtime doctor --probe`:

```text
[OK] hfss-local    local · ansysem_agent_bridge 0.6.0a1 · eda-bridge.protocol/v2 (13 ops)
```

### Option B — Laptop AI Client (Windows / macOS / Linux) + Remote Linux AEDT Server (SSH)

1. **On the remote Linux AEDT server**: install `pipx install "ansysem-agent-bridge==0.6.0a1"` and run `ansysem-agent --pretty setup ...` (pass `--skip-context-addin` on headless compute nodes).
2. **On your laptop**: install `eda-bridge-runtime` and `ansysem-agent-bridge` in the same Python environment (so `connect` can bundle the SSH Worker Kernel) and provision in one command:

```console
python -m pip install "eda-bridge-runtime" "ansysem-agent-bridge"
eda-runtime connect --ssh user@aedt-server
# Optional: local /ui console, Streamable HTTP /mcp, and opt-in SSH clipboard mirroring
eda-runtime serve --mirror-remote-clipboard
```

To install or refresh **`Copy for AI`** directly inside a running AEDT session (and prune legacy pre-v0.5 buttons/daemons automatically):

```console
ansysem-agent --profile <profile> context-addin install --version <version> --port <port> --process-id <pid>
```

### Connect Any MCP Client

Add to **Claude Code**, **VS Code Copilot**, **Codex**, **Cursor**, **Antigravity**, or any MCP host:

```json
{
  "mcpServers": {
    "eda-bridge-runtime": {
      "command": "eda-runtime",
      "args": ["mcp", "serve"]
    }
  }
}
```

---

## Execution Tiers, Official Backends & Safety Boundaries

All AI actions run over **Protocol v2** (`eda-bridge.protocol/v2`, 13 canonical ops across Fast Lane + Exec Lane) behind the 5 unified MCP tools (`eda.context`, `eda.docs`, `eda.inspect`, `eda.run`, `eda.job`) and **MCP Resources** (`eda://c/{id}`, `eda://recent`, `eda://connections`):

| Execution Mode | What Happens in AEDT / PyEDB | File Safety Contract |
| :--- | :--- | :--- |
| **`eda.inspect`** | Strictly read-only official Python against the exact captured `(pid, port)` live AEDT session | **Read-only** (zero writes; refuses to guess unbound windows or auto-open projects) |
| **`eda.run` (`live` / `live_patch`)** | Default synchronous live edit bound to the exact `(pid, port)` session with single-step `aedt_undo` or atomic `branch_name` copy rollback (`eda.job` `rollback`) | **Reversible in-place** (never saves implicitly) |
| **`eda.run` (`background` / `copy_solve`)** | Detached background solve on **standalone 3D `.aedt`**, **`.aedt` + `.aedb`**, or **offline `.aedb`** with live `.prof`/`profile.txt` progress & `AnsysCopySolveHelpers` — either **zero-copy in-place** (`mode="background"`, artifacts in `~/.ansysem-agent/runs/<patch_id>/artifacts`) or opt-in **bounded isolated copy** (`mode="copy_solve"`, auto-pruned max 3 in `~/.ansysem-agent/isolated_runs/`) | **Zero project-dir litter** (no redundant 2nd AEDT launch when `validate_code` is omitted; cancel reaps isolated solver PID tree cleanly) |

### Supported Official SDK Backends

| Runtime Backend | Modes | Official SDK Target |
| :--- | :--- | :--- |
| `ansys.pyaedt.hfss` | live, background | PyAEDT `Hfss` (**standalone 3D `.aedt`**, no `.aedb` required) |
| `ansys.pyaedt.hfss3dlayout` | live, background | PyAEDT `Hfss3dLayout` (`.aedt` + `.aedb` bundles) |
| `ansys.pyaedt.desktop` | live, background | PyAEDT `Desktop` + `get_pyaedt_app` |
| `ansys.pyedb` | offline | PyEDB `Edb` (`.aedb` databases) |

- Local version-matched AEDT docs (`eda.docs`) and AST SDK symbol lookup (`pyaedt`, `pyedb`, `AnsysCopySolveHelpers`) never upload vendor docs or customer `.aedt`/`.aedb` models off the host.
- Host admin CLI: `ansysem-agent doctor [--repair]`, `setup`, `context-addin install|status|refresh|uninstall`, `profiles`, `docs status|ensure|query|get|symbol`, `skill`.

---

## Real AEDT Evidence & Observed Performance

> **Scope note:** Metrics below come from bounded public synthetic acceptance tests, not universal solver speed rankings. Acceptance gates verify bundle completeness, finite frequency points, CSV/Touchstone exports, and fresh reopen.

### Sub-Second Supervised Live Edits (AEDT 2026 R1)

![Observed supervised live-edit latency in ADS and AEDT](docs/assets/readme/supervised-live-edit-latency.png)

| Supervised Live Operation (AEDT 2026 R1) | Observed Time | Guarantee |
| :--- | ---: | :--- |
| Warm live-edit call | **296–453 ms** | Reuses bound live AEDT session |
| Create `2 mm × 1 mm` rectangle on `TOP` + readback | **937 ms** | Verifies exact geometry properties |
| Exact idempotent replay | **12 ms** | Zero duplicate objects |
| Fingerprint-checked patch rollback | **204 ms** | Confirms only the named rectangle was removed |

<details>
<summary><strong>HFSS 3D Layout Build-to-Report &amp; Live-Edit Acceptance Records</strong></summary>

- Started from a blank HFSS 3D Layout project, built two materials, `GND / SUB / TOP` stackup, ground plane, signal trace, `P1` / `P2` edge ports, and `Setup1`, solved 5 frequencies (1–5 GHz), exported finite S-parameters to CSV, and persisted & freshly reopened the native Report ([Linux AEDT 2026 R1 acceptance](docs/VALIDATION_AEDT_2026R1_LINUX.md) · [build-to-report evidence](docs/VALIDATION_2026-08-30_HFSS3DLAYOUT_WORKFLOW.md) · [live-edit evidence](docs/VALIDATION_2026-08-31_LIVE_EDIT.md)).

</details>

---

## FAQ & Documentation Index

<details>
<summary><strong>1. Can AI edits or HFSS solves corrupt my original <code>.aedt</code> / <code>.aedb</code> project?</strong></summary>
<p>Pure live edits (<code>eda.run(mode="live")</code> / <code>live_patch</code>) do not auto-save and support native <code>aedt_undo</code>. Default background solves (<code>mode="background"</code>) run in-place without cloning multi-GB projects and follow native AEDT behavior (<code>Analyze</code> saves the <code>.aedt</code> project and updates/invalidates <code>.aedtresults</code> on disk). Because AEDT projects may share project <code>$variables</code>, dynamic links, or expensive multi-hour field solutions, the bridge never auto-guesses branching—when protecting solved results, duplicate/switch in AEDT and click <code>Copy for AI</code>, or explicitly request <code>branch_name</code> / <code>mode="copy_solve"</code>.</p>
</details>

<details>
<summary><strong>2. Does <code>copy_solve</code> work for standalone 3D HFSS <code>.aedt</code> projects without <code>.aedb</code>?</strong></summary>
<p>Yes. In <code>v0.6.0a1</code>, standalone 3D HFSS <code>.aedt</code> (<code>ansys.pyaedt.hfss</code>), generic AEDT (<code>ansys.pyaedt.desktop</code>), HFSS 3D Layout <code>.aedt</code> + <code>.aedb</code> (<code>ansys.pyaedt.hfss3dlayout</code>), and offline <code>.aedb</code> (<code>ansys.pyedb</code>) are all first-class targets.</p>
</details>

<details>
<summary><strong>3. How do I upgrade cleanly from <code>v0.4.0a1</code>?</strong></summary>
<p>Upgrade to <code>ansysem-agent-bridge==0.6.0a1</code> (with <code>--include-deps</code>) and re-run <code>ansysem-agent context-addin install --personal-lib &lt;path&gt;</code>; it automatically removes obsolete pre-v0.5 popover daemons and extra Automation buttons.</p>
</details>

- **Guides**: [AEDT Context Guide (`Copy for AI`)](docs/CONTEXT_GUIDE.md) · [`eda.context-ref/v1` Schema](docs/schemas/eda-context-ref-v1.schema.json) · [Changelog](CHANGELOG.md)
- **Ecosystem**: [EDA Bridge Runtime](https://github.com/cottman99/eda-bridge-runtime) · [Virtuoso Agent Bridge](https://github.com/cottman99/virtuoso-agent-bridge) · [ADS Agent Bridge](https://github.com/cottman99/ads-agent-bridge)
