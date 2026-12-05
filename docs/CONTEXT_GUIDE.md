# Ansys Electronics Desktop Context Guide (`v0.5.0a1`)

## Single-Action `Copy for AI` Workflow

1. Select objects in the 3D Modeler / Layout canvas, or right-click a project, design, or Project Manager tree branch inside Ansys Electronics Desktop (HFSS / HFSS 3D Layout).
2. Click **`Copy for AI`** (right-click context menu or the single Automation-tab button).
   - Runs IronPython-first in **~15–50 ms** with zero cold `ansys.aedt.core` import, stat-only revision binding, and zero popups/modals.
   - Atomically writes a full `eda.context-ref/v1` JSON record (including exact `session {pid, port, display}`, `eda_version`, `hostname`, and `branch_items[]` for tree `/Item` clicks) to `~/.ansysem-agent/contexts/<id>.json`.
   - Copies one short, human-readable Markdown link to your clipboard:

```markdown
[HFSS@lab-gpu · PatchAnt · Port1](eda://c/9b4e10)
```

3. Paste one or more links — even mixing remote SSH HFSS with local Keysight ADS — directly into your AI agent chat box:

![Mixing local ADS and remote HFSS as native inline capsules in DeepSeek Harness](assets/readme/v05-dsh-inline-chips.png)

4. Or type **`@`** in DeepSeek Harness / Claude Code (or **`#`** in VS Code Copilot) to pick directly from recent captures via MCP Resources (`eda://c/<id>`):

![Native @ autocomplete picking recent EDA captures](assets/readme/v05-dsh-at-picker.png)

## Add-in Maintenance

```bash
ansysem-agent context-addin install --personal-lib /path/to/PersonalLib
ansysem-agent context-addin status
```

Upgrading over v0.4/v0.3 automatically prunes legacy popover files (`popover_daemon.py`, `grpc_selection_helper.py`) and old extra Automation-tab buttons while preserving the 100-entry `RightClickMenu.xml` safety guard.
