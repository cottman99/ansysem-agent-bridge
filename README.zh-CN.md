# AnsysEM Agent Bridge

<p align="center">
  <img src="docs/assets/readme/logo.png" width="136" alt="AnsysEM Agent Bridge logo">
</p>

<p align="center">
  <strong>在 Ansys AEDT 内点击 <em>Copy for AI</em>（Project Manager 右键菜单或 Automation 按钮，约 15–50 ms，零弹窗），粘贴一条紧凑 <code>eda://c/…</code> 短链接，即可精确绑定会话只读检查、可撤销微调，或直接原位 / 按需隔离运行独立 3D HFSS 与 HFSS 3D Layout 电磁仿真。</strong>
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> ·
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="PyPI" src="https://img.shields.io/pypi/v/ansysem-agent-bridge"></a>
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="Python" src="https://img.shields.io/pypi/pyversions/ansysem-agent-bridge"></a>
  <a href="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/cottman99/ansysem-agent-bridge"></a>
</p>

<p align="center">
  <img src="docs/assets/readme/v05-dsh-inline-chips.png" alt="DeepSeek Harness 对话框中混用本地 Keysight ADS 与远程 SSH HFSS 原生行内胶囊" width="820">
</p>

**AnsysEM Agent Bridge（`v0.6.0a1`）** 是面向 **Ansys Electronics Desktop（AEDT）** 的开源 **MCP Python 自动化桥接器**，在 **Windows 与 Linux** 宿主机上全面支持**独立 3D HFSS（`.aedt`）**、**HFSS 3D Layout（`.aedt` + `.aedb`）**、**PyAEDT** 与 **PyEDB**。

搭配 [EDA Bridge Runtime](https://github.com/cottman99/eda-bridge-runtime)（`>=0.5.0a5,<0.7`，Protocol v2），将运行在 **Windows、macOS 或 Linux** 主控端上的 **11 款实机核验 AI 客户端**（涵盖 **Codex Desktop & VS Code**、**DeepSeek Harness**、**Claude Desktop / Code**、**Gemini CLI**、**OpenCode**、**VS Code Chat** 等）严格绑定到捕获的 `(pid, port)` 精确 AEDT 实例，支持直连原工程实时修改、零复制原位后台仿真与按需有界隔离副本。

---

## 10 秒看懂核心工作流

```mermaid
flowchart LR
    A["1. 在 HFSS / 3D Layout 中选中目标\n点击 Copy for AI (Automation / 树右键, 15-50 ms)"] -->|"IronPython 极速落盘 JSON +\n[HFSS@host · Design · Port1](eda://c/9b4e10)"| B["2. 在任意 AI 对话框粘贴或 @\n远程 HFSS 与本地 ADS 自由混排"]
    B -->|"Protocol v2\n快通道 + 执行通道"| C["3. 精确 (pid, port) 与副本求解\neda.inspect / eda.live_patch / eda.copy_solve"]
    C --> D["独立 3D .aedt 与 .aedt+.aedb\n实时 .prof 进度 + 进程树取消\n宿主机本地同版本 AEDT 文档"]
```

- **IronPython 优先极速 `Copy for AI`（约 15–50 ms）**：点击时零 `ansys.aedt.core` 冷导入、零 `.aedb` 全量哈希（仅 stat `mtime`/`size` 修订校验）、零模态弹窗且绝不切换当前视图；画布几何/面/边选区通过 **Automation 标签页按钮**复制，右键 Project Manager 树 `/Item` 节点时在 Windows 下可通过 UI Automation 识别聚焦项，否则返回所属分支的 `branch_items` 并显式标记 `branch_item_unresolved: true`。
- **单一 Automation 按钮 + 受保护右键菜单**：增量克隆 `RightClickMenu.xml`（启用 `<UseProjectWindowSelectionContext>true</UseProjectWindowSelectionContext>`，覆盖 HFSS、HFSS 3D Layout、Circuit、Maxwell、Q3D 与 Icepak），内置 AEDT **100 条自定义菜单上限守卫**、支持 `--aedt-root` 离线安装与只读目录优雅降级，升级时自动剪除旧弹窗后台与多余旧按钮。
- **全客户端丝滑兼容（零后台双格式剪贴板）**：默认复制 `[HFSS@host · Design · Object](mcp-resource://eda-bridge-runtime/eda%3A%2F%2Fc%2F<id>)` 并在 Windows 上同步写入安全回退伴随 `CF_HTML`（可用 `EDA_COPY_HTML=0` 关闭，支持 `EDA_COPY_LINK_FORMAT=mcp-resource|eda|at`）。**Codex Desktop & VS Code** 将本机 AEDT/`/ui` `Ctrl+V` 与 **`@` → `EDA Bridge Runtime`** 直接转为可点击原生卡片；**DeepSeek Harness** 将 **`@`** 与 **`Ctrl+V` 粘贴**全场景秒变蓝色胶囊；**Claude / Gemini / OpenCode / VS Code Chat** 自动发现实时 **MCP Resources**。

---

## 实景效果 Showcase

### 1. 原生 AEDT 2026 R1 实拍成果（28 GHz 3D HFSS 微带贴片天线）

| 独立 3D HFSS 模型（`PatchAnt_28GHz.aedt`） | 原生 HFSS S11 回波损耗报告（`-19.3 dB @ 28.88 GHz`） |
| :---: | :---: |
| ![Ansys 2026 R1 原生 3D HFSS 28 GHz 嵌入式微带贴片天线三维模型](docs/assets/readme/ansys-native-3d-hfss.png) | ![Ansys 2026 R1 原生 HFSS S11 报告曲线展示 28.9 GHz 处 -19.3 dB 谐振点](docs/assets/readme/ansys-native-s-parameters.png) |

> **典型工程对话：**
> ```text
> 你：   对 [HFSS@lab-gpu · PatchAnt · Port1](eda://c/9b4e10) 扫频 24–32 GHz
>        （原位运行或按需隔离副本），导出 S11 Touchstone 与 JSON 并验证无源性。
> Agent：解析 eda://c/9b4e10 → 只读检查 Setup/端口/变量 (eda.inspect) →
>        后台求解 (mode="background"，或按需 mode="copy_solve") →
>        实时回传 .prof / profile.txt 进度 → 原子晋升 sparams.json 与 .sNp。
> ```

### 2. 原生粘贴卡片、`@` 选择器与 `/ui` 管理网页

<p align="center">
  <img src="docs/assets/readme/v05-codex-paste-cards.png" alt="Codex Desktop 输入框内 Ctrl+V 粘贴 Copy for AI 链接零插件直出可点击红色 resourceMention 卡片" width="800">
</p>

| Codex Desktop App — 两步 `@`（`@` → `EDA Bridge Runtime`） | DeepSeek Harness（`DSH`）— 一步 `@` + 粘贴即变胶囊 |
| :---: | :---: |
| ![Codex Desktop App 两步 @ 选择器展示红色 EDA Bridge Runtime 范围徽章、近期 HFSS/ADS 捕获与在线会话](docs/assets/readme/v05-codex-at-picker.png) | ![DeepSeek Harness @ 选择器置顶展示最近远程 SSH HFSS 与本地 ADS 捕获记录、在线会话与绿色 EDA 控制台按钮](docs/assets/readme/v05-dsh-at-picker.png) |
| *本机 AEDT / `/ui` 的 `Ctrl+V` 与 `@` → `EDA Bridge Runtime` 均直出可点击原生卡片。* | *直接输入 `@` 弹出顶部 `EDA` 分组，或任意场景 `Ctrl+V` 粘贴（含远程桌面）立即折叠为蓝色行内胶囊。* |

> **日常使用记住这 2 句（Windows / macOS / Linux 主控全适用）：**
> - **在 DeepSeek Harness（`DSH`）里**：无论本机还是远程桌面，随便 **`Ctrl+V`** 或 **`@`**，全部自动变蓝色胶囊。
> - **在 Codex Desktop / Codex VS Code 里**：本机 AEDT 或 `/ui` 复制直接 **`Ctrl+V`** 变卡片；连远程桌面（`mstsc`/VNC）时直接 **`Ctrl+V`** 也能正常解析，想要卡片就打 **`@` → `EDA Bridge Runtime`** 选第一条。完整 5 场景速查表、链接解剖与 11 客户端实测矩阵见 [EDA Bridge Runtime 中文文档](https://github.com/cottman99/eda-bridge-runtime/blob/main/README.zh-CN.md#实景效果与卡片--链接--ui-解读指南)。

<p align="center">
  <img src="docs/assets/readme/v05-runtime-console.png" alt="EDA Bridge Runtime /ui 管理网页展示 Connections 连接管理、Active Jobs & Patches 活跃任务与 Recent Copies 最近复制" width="760">
</p>

> **链接与 `/ui` 速读：** `[HFSS 3D@lab-gpu · PatchAnt · Port1](mcp-resource://eda-bridge-runtime/eda%3A%2F%2Fc%2F9b4e10)` 表示 `<工具>@<主机> · <设计> · <选区>` 与规范快照 `eda://c/<id>`（`eda://live/<conn>` 则无需先点 `Copy for AI`，直接绑定当前在线 AEDT 会话）。运行 `eda-runtime serve` 打开 `/ui`（或点 DSH 绿色 **`● EDA`** 按钮）即可管理 **`CONNECTIONS`**（`COPY LIVE` / `TEST`）、实时跟踪 **`ACTIVE JOBS & PATCHES`** 求解进度（`CANCEL` / `ROLLBACK`）并一键复制远端 **`RECENT COPIES`**。

---

## 3 分钟快速上手

### 场景 A — 本机单机模式（AI 客户端与 AEDT 在同一台电脑）

```console
# 1. 连带依赖安装 ansysem-agent-bridge 与 eda-runtime（Protocol v2）
pipx install --include-deps "ansysem-agent-bridge==0.6.0a1"

# 2. 显式绑定目标 AEDT 安装路径（绝不静默误选其他版本）
ansysem-agent --pretty setup \
  --aedt-root /opt/ansys/v261 \
  --version 2026.1 \
  --personal-lib /path/to/your/AEDT/PersonalLib \
  --docs-root /path/to/private/local/docs

# 3. 自动发现、注册到 EDA Bridge Runtime 并探测 Protocol v2
eda-runtime connect --local
eda-runtime doctor --probe
```

正常就绪时 `eda-runtime doctor --probe` 输出如下：

```text
[OK] hfss-local    local · ansysem_agent_bridge 0.6.0a1 · eda-bridge.protocol/v2 (13 ops)
```

### 场景 B — 本地主控端（Windows / macOS / Linux）+ 远程 Linux AEDT 服务器（SSH）

1. **在远程 Linux AEDT 服务器上**：执行 `pipx install "ansysem-agent-bridge==0.6.0a1"` 与 `ansysem-agent --pretty setup ...`（纯无头计算节点可加 `--skip-context-addin`）。
2. **在本地主控电脑上**：安装 `eda-bridge-runtime==0.6.0a1`，一条命令完成 SSH Worker Kernel 分发与注册：

```console
python -m pip install "eda-bridge-runtime==0.6.0a1"
eda-runtime connect --ssh user@aedt-server
# 可选：启动本机 /ui 控制台、Streamable HTTP /mcp 及按需 SSH 剪贴板镜像
eda-runtime serve --mirror-remote-clipboard
```

若需直接针对运行中的 AEDT 会话安装/刷新 **`Copy for AI`**（并自动清理旧版本多余按钮与后台脚本）：

```console
ansysem-agent --profile <profile> context-addin install --version <version> --port <port> --process-id <pid>
```

### 接入任意 MCP 客户端

添加到 **Claude Code**、**VS Code Copilot**、**Codex**、**Cursor**、**Antigravity** 或任意 MCP 宿主：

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

## 执行层级、官方后端与安全边界

所有 AI 操作均通过 **Protocol v2**（`eda-bridge.protocol/v2`，快通道 + 执行通道共 13 个规范操作）承载在 5 个统一 MCP 工具（`eda.context`、`eda.docs`、`eda.inspect`、`eda.run`、`eda.job`）与 **MCP Resources**（`eda://c/{id}`、`eda://recent`、`eda://connections`）之后：

| 执行模式 | AEDT / PyEDB 内实际行为 | 文件安全契约 |
| :--- | :--- | :--- |
| **`eda.inspect`** | 针对捕获的精确 `(pid, port)` 实时会话执行严格只读官方 Python | **严格只读**（零写入；拒绝猜测未绑定窗口或自动打开工程） |
| **`eda.run`（`live` / `live_patch`）** | 默认在精确 `(pid, port)` 会话上执行同步实时修改，支持单步 `aedt_undo` 或原子 `branch_name` 分支回滚（`eda.job` `rollback`） | **原位可逆**（绝不隐式存盘） |
| **`eda.run`（`background` / `copy_solve`）** | 在**独立 3D `.aedt`**、**`.aedt` + `.aedb`** 或**离线 `.aedb`** 上后台求解，支持 `.prof`/`profile.txt` 实时进度与 `AnsysCopySolveHelpers`——提供**零复制原位运行**（`mode="background"`，产物隔离在 `~/.ansysem-agent/runs/<patch_id>/artifacts`）与按需**有界隔离副本**（`mode="copy_solve"`，自动保留最多 3 份于 `~/.ansysem-agent/isolated_runs/`） | **零工程目录垃圾**（未传 `validate_code` 时不再二次冷启 AEDT；取消时完整回收求解器进程树） |

### 支持的官方 SDK 后端

| 运行时后端 | 支持模式 | 官方 SDK 目标 |
| :--- | :--- | :--- |
| `ansys.pyaedt.hfss` | live, background | PyAEDT `Hfss`（**独立 3D `.aedt`**，无需 `.aedb`） |
| `ansys.pyaedt.hfss3dlayout` | live, background | PyAEDT `Hfss3dLayout`（`.aedt` + `.aedb` 工程包） |
| `ansys.pyaedt.desktop` | live, background | PyAEDT `Desktop` + `get_pyaedt_app` |
| `ansys.pyedb` | offline | PyEDB `Edb`（离线 `.aedb` 数据库） |

- 本地同版本 AEDT 文档（`eda.docs`）与 AST SDK 符号查询（`pyaedt`、`pyedb`、`AnsysCopySolveHelpers`）始终在宿主机完成，厂商文档与客户 `.aedt`/`.aedb` 模型绝不出主机。
- 宿主机管理 CLI：`ansysem-agent doctor [--repair]`、`setup`、`context-addin install|status|refresh|uninstall`、`profiles`、`docs status|ensure|query|get|symbol`、`skill`。

---

## 真实 AEDT 验证与实测性能

> **范围说明：** 以下数据均来自公开有界合成验收工程，不构成通用求解速度承诺。截图本身不能证明网格收敛；验收门禁校验工程包完整性、有限频点、CSV/Touchstone 导出与重新打开一致性。

### 亚秒级受监管实时修改（AEDT 2026 R1）

![ADS 与 AEDT 受监管实时修改延迟实测](docs/assets/readme/supervised-live-edit-latency.png)

| 受监管实时操作（AEDT 2026 R1） | 实测耗时 | 安全保障 |
| :--- | ---: | :--- |
| 热态实时修改调用 | **296–453 ms** | 复用已绑定实时 AEDT 会话 |
| 在 `TOP` 层新建 `2 mm × 1 mm` 矩形 + 回读 | **937 ms** | 校验精确几何属性 |
| 精确幂等重放 | **12 ms** | 零重复对象 |
| 带指纹校验的局部回滚 | **204 ms** | 确认仅移除指定矩形 |

<details>
<summary><strong>HFSS 3D Layout 建模到报告验收 &amp; 实时修改证据记录</strong></summary>

- 从空白 HFSS 3D Layout 工程起步，创建双材料、`GND / SUB / TOP` 叠层、地平面、微带走线、`P1` / `P2` 边缘端口与 `Setup1`，求解 5 频点（1–5 GHz），导出有限 S 参数 CSV 并持久化后重新打开原生 Report（[Linux AEDT 2026 R1 验收](docs/VALIDATION_AEDT_2026R1_LINUX.md) · [建模到报告证据](docs/VALIDATION_2026-08-30_HFSS3DLAYOUT_WORKFLOW.md) · [实时修改证据](docs/VALIDATION_2026-08-31_LIVE_EDIT.md)）。

</details>

---

## 常见问题（FAQ）与文档索引

<details>
<summary><strong>1. AI 修改或 HFSS 求解会损坏我的原始 <code>.aedt</code> / <code>.aedb</code> 工程吗？</strong></summary>
<p>纯编辑修改（<code>eda.run(mode="live")</code> / <code>live_patch</code>）桥接层绝不隐式存盘，并支持原生 <code>aedt_undo</code>。默认后台求解（<code>mode="background"</code>）在原工程上运行而不拷贝数 GB 大工程，并遵循 AEDT 原生行为（<code>Analyze</code> 会保存 <code>.aedt</code> 并更新或清失效磁盘上的 <code>.aedtresults</code>）。由于 AEDT 工程可能包含共享工程级 <code>$var</code>、动态链接或耗时数小时的既有场解，桥接层绝不替你自动猜分支——需要保护既有求解结果时，请在 AEDT 内自行复制/切换目标再点 <code>Copy for AI</code>，或明确指定 <code>branch_name</code> / <code>mode="copy_solve"</code>。</p>
</details>

<details>
<summary><strong>2. 没有 <code>.aedb</code> 的独立 3D HFSS <code>.aedt</code> 工程也支持 <code>copy_solve</code> 吗？</strong></summary>
<p>支持。在 <code>v0.6.0a1</code> 中，独立 3D HFSS <code>.aedt</code>（<code>ansys.pyaedt.hfss</code>）、通用 AEDT（<code>ansys.pyaedt.desktop</code>）、HFSS 3D Layout <code>.aedt</code> + <code>.aedb</code>（<code>ansys.pyaedt.hfss3dlayout</code>）与离线 <code>.aedb</code>（<code>ansys.pyedb</code>）均为一等公民。</p>
</details>

<details>
<summary><strong>3. 如何从 <code>v0.4.0a1</code> 干净升级？</strong></summary>
<p>升级至 <code>ansysem-agent-bridge==0.6.0a1</code>（建议带 <code>--include-deps</code>）并重新执行 <code>ansysem-agent context-addin install --personal-lib &lt;路径&gt;</code>，安装器会自动剪除旧版弹窗后台与多余的 Automation 按钮。</p>
</details>

- **文档**：[AEDT 上下文指南（`Copy for AI`）](docs/CONTEXT_GUIDE.md) · [`eda.context-ref/v1` Schema](docs/schemas/eda-context-ref-v1.schema.json) · [更新日志](CHANGELOG.md)
- **生态仓库**：[EDA Bridge Runtime](https://github.com/cottman99/eda-bridge-runtime) · [Virtuoso Agent Bridge](https://github.com/cottman99/virtuoso-agent-bridge) · [ADS Agent Bridge](https://github.com/cottman99/ads-agent-bridge)
