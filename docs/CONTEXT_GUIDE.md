# Ansys Electronics Desktop Context Guide (`v0.6.0a1`)

## Single-Action `Copy for AI` Workflow

1. **Canvas objects / sub-objects (`Face`, `Edge`, `Vertex`, `CS`)**: select them in the 3D Modeler, Layout, or Schematic canvas and use **`EDA Agent → Copy for AI`** on the HFSS 3D Modeler menu bar, press **`Ctrl+Shift+C`**, or click **`Copy for AI`** on the **Automation** tab (AEDT exposes no API for the graphics-canvas right-click menu; read-only capture never switches your active editor).
2. **Project Manager tree nodes**: right-click a project, design, or tree branch/item (HFSS, HFSS 3D Layout, Circuit, Maxwell, Q3D, Icepak) and click **`Copy for AI`**.
   - Runs IronPython-first in **~15–50 ms** with zero cold `ansys.aedt.core` import, stat-only revision binding, UTF-8 temp-file snapshot handoff (no 24 KB/32 KB env limit), and zero popups/modals, then returns control at once. A detached Python process stores the context and writes the clipboard shortly after.
   - Each click appends where its time went (`aedt_capture_ms`, `process_start_ms`, `store_ms`, `clipboard_ms`, `total_ms`) or why it failed to `~/.ansysem-agent/logs/copy-for-ai.jsonl`.
   - Atomically writes a full `eda.context-ref/v1` JSON record (including exact `session {pid, port, transport, display}`, `eda_version`, `hostname`, and `branch_items[]` for tree `/Item` clicks — resolving the focused `/Item` via Windows UI Automation when available, or setting `branch_item_unresolved: true` when AEDT does not expose the clicked leaf) to `~/.ansysem-agent/contexts/<id>.json`.
   - Copies one short, human-readable Markdown link to your clipboard (default `EDA_COPY_LINK_FORMAT=mcp-resource`; also supports `eda` or `at`):

```markdown
[HFSS 3D@lab-gpu · PatchAnt · Port1](mcp-resource://eda-bridge-runtime/eda%3A%2F%2Fc%2F9b4e10)
```

3. Paste one or more links — even mixing remote SSH HFSS with local Keysight ADS — directly into your AI agent chat box:

![Mixing local ADS and remote HFSS as native inline capsules in DeepSeek Harness](assets/readme/v05-dsh-inline-chips.png)

4. Or trigger native **`@`** pickers in **Codex Desktop App** (`@` → `EDA Bridge Runtime`), **DeepSeek Harness** (`@`), **Claude Code CLI** / **Gemini CLI** / **OpenCode CLI** (`@`), or **VS Code Native Chat** (`Add Context → MCP Resources`) to pick recent captures (`eda://c/<id>`) and active live sessions (`eda://live/<conn>`):

| Codex Desktop App (`@` → `EDA Bridge Runtime`) | DeepSeek Harness (`@`) |
| :---: | :---: |
| ![Codex Desktop App two-step @ picker](assets/readme/v05-codex-at-picker.png) | ![DeepSeek Harness @ picker](assets/readme/v05-dsh-at-picker.png) |

> **2-line daily rule (`v0.6.0a1`, Windows / macOS / Linux controllers):**
> - **DeepSeek Harness (`DSH`)**: both `@` and `Ctrl+V` paste collapse immediately into blue inline chips everywhere (local or over `mstsc`/RDP/VNC).
> - **Codex Desktop App & Codex VS Code**: local AEDT `Ctrl+V` (`CF_HTML`, opt-out `EDA_COPY_HTML=0`), `/ui` `COPY`, `--mirror-remote-clipboard`, and **`@` → `EDA Bridge Runtime`** insert native clickable `resourceMention` cards; over remote desktop (`mstsc`/RDP/VNC), plain `Ctrl+V` still resolves cleanly via `eda.context`, or type **`@` → `EDA Bridge Runtime`** (newest capture on top) for a card.

## Add-in Maintenance

```bash
ansysem-agent context-addin install --personal-lib /path/to/PersonalLib
ansysem-agent context-addin status
```

Upgrading over v0.4/v0.3 automatically prunes legacy popover files (`popover_daemon.py`, `grpc_selection_helper.py`) and old extra Automation-tab buttons while preserving the 100-entry `RightClickMenu.xml` safety guard.
