# Point-and-Ask & Ansys Context Guide

## Recommended: Point-and-Ask Selection Popover (`0.4.0a1`)

1. Select geometry, ports, setups, or boundaries inside **HFSS** or **HFSS 3D Layout** and launch the selection popover (hotkey or **Stage Selection for Agent**).
2. Type a short instruction and choose one keystroke:
   - **`Enter`**: Copies a single compact handle (`[@eda:S2 ...]`) to your clipboard.
   - **`+ 暂存 / Stage`**: Adds the selection quietly to the persistent queue (mix across AEDT and ADS).
   - **`Ctrl+Enter`**: Copies the entire staged batch together.
3. Paste `[@eda:Sn ...]` straight into **Codex**, **Antigravity**, **Claude Code**, **Cursor**, **Pi**, or **DeepSeek Harness**.

![Ansys AEDT 2026 R1 HFSS 3D Layout with Point-and-Ask popover](assets/readme/showcase-aedt-popover.png)

---

## Legacy Copy Mode (`EDA_CONTEXT:v2:`, Backward Compatible)

In HFSS and HFSS 3D Layout, right-click the tree and choose **Copy Agent Context...** to select multiple items (clicking rows, **Select all**, **Clear**, then **Copy**):

![Project-tree multi-selection](images/context-tree-multiselect.png)

To share canvas objects, select them and click **Copy Agent Context** on the **Automation** tab:

![Canvas selection](images/context-canvas.png)

Paste the complete copied `EDA_CONTEXT:v2:` text into your Agent input and add your request:

![Agent input illustration](images/context-agent-input.png)

Legacy illustrated PDFs: [Linux-Ansys-Guide.pdf](https://github.com/cottman99/ansysem-agent-bridge/releases/download/v0.4.0a1/Linux-Ansys-Guide.pdf) · [EDA-Context-Guide.pdf](https://github.com/cottman99/ansysem-agent-bridge/releases/download/v0.4.0a1/EDA-Context-Guide.pdf).

Verified in Linux AEDT 2026 R1: both selected Setup paths were copied and independently read back through MCP.
