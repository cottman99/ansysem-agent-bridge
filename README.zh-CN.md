# AnsysEM Agent Bridge

<p align="center">
  <img src="docs/assets/readme/logo.png" width="150" alt="AnsysEM Agent Bridge logo">
</p>

<p align="center"><strong>从叠层、几何与端口到求解后的原生 Report，同时绝不把原 AEDT 工程当作草稿纸。</strong></p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> ·
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="PyPI" src="https://img.shields.io/pypi/v/ansysem-agent-bridge"></a>
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="Python" src="https://img.shields.io/pypi/pyversions/ansysem-agent-bridge"></a>
  <a href="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/cottman99/ansysem-agent-bridge"></a>
</p>

**AnsysEM Agent Bridge** 是专为 **Ansys Electronics Desktop (AEDT)**（**HFSS**、**HFSS 3D Layout**、**PyAEDT** 与 **PyEDB**）打造的开源 **MCP 自动化执行桥接器**（支持 **Windows 与 Linux**）。配合 [EDA Bridge Runtime](https://github.com/cottman99/eda-bridge-runtime)（`>=0.3.0a1,<0.4`），支持 **Codex**、**Antigravity**、**Claude Code**、**Cursor**、**Pi** 与 **DeepSeek Harness** 通过“指哪打哪” `[@eda:Sn ...]` 短句柄快速选中模型树与画布对象，读取带 TTL 缓存的实时 `design_manifest` 清单、执行支持 `aedt_undo` / 原子分支回滚的现场编辑，以及带求解进度监控的隔离 `copy_solve` 电磁仿真。

![射频工程师从衬底叠层和端口出发，经过电磁求解得到 S 参数结果](docs/assets/readme/ansysem-engineer-workflow-v3.png)

---

## vNext 执行架构（`0.4.0a1`）

`0.4.0a1` 将 SDK 选择（PyAEDT、PyEDB 或原生 gRPC）与执行风险模式解耦：

![AnsysEM Agent Bridge v0.4.0a1 三种执行模式 inspect、live_patch 与 copy_solve 架构图](docs/assets/readme/ansysem-vnext-execution-modes.png)

| 执行模式 | AEDT / PyEDB 内部行为 | 可变性与回滚保证 |
| --- | --- | --- |
| **`inspect`** | 在 `eda.context` 返回带 TTL 缓存的实时 `design_manifest`（Setup、Sweep、激励、变量），并在 `sdk_docs` 索引 `helpers.py` | **严格只读**（零磁盘修改） |
| **`live_patch`** | 精确绑定当前 AEDT 会话（`version`、`port`、`pid`、`project`、`design`），支持 `aedt_undo` 与 `branch_name` 原子分支回滚 | **现场可撤回**（绝不隐式保存） |
| **`copy_solve`** | 克隆完整 `.aedt` + `.aedb` 工程包至候选目录，分离式拉起 EM 求解并实时上报进度，通过全新重开验收 | **隔离副本**（原工程不受污染） |

---

## “指哪打哪” AEDT 插件（`popover_daemon` 与模型树菜单）

在 **HFSS** 或 **HFSS 3D Layout** 中选中任意工程树节点、端口、边界、Setup 或画布几何，在预热的 GTK3/Tk `popover_daemon` 弹窗中补充需求，即可将轻量 `[@eda:Sn ...]` 短句柄贴入 AI 对话框。

![从 AEDT 点选、弹窗分流到跨端粘贴并验证执行的四步工作流](docs/assets/readme/vnext-point-and-ask-flow.png)

- **快捷键分流交互**：`Enter`（复制本条 `single`）、`+ 暂存`（静默入队 50 条环形队列 `none`）、`Ctrl+Enter`（整批合并复制 `batch`）。
- **AEDT 内置入口**：
  - **工程树右键菜单（`Copy Agent Context...` / `StageSelectionforAgent`）**：支持树节点多选与完整路径解析。
  - **Automation 选项卡**：提供 **Stage Selection for Agent**、**Use Current Design with Agent**、**Copy Agent Context** 与 **Agent Connection Status**。
  - **旧版兼容**：仍 100% 接受经典可读 JSON `EDA_CONTEXT:v2:`（含校验和）与 Base64 格式上下文。

详细说明见 [执行上下文契约](docs/EXECUTION_CONTEXT_CONTRACT.md)、[图文使用指南](docs/CONTEXT_GUIDE.md)，或下载 [Linux-Ansys-Guide.pdf](https://github.com/cottman99/ansysem-agent-bridge/releases/download/v0.4.0a1/Linux-Ansys-Guide.pdf) / [EDA-Context-Guide.pdf](https://github.com/cottman99/ansysem-agent-bridge/releases/download/v0.4.0a1/EDA-Context-Guide.pdf)。

---

## 10 秒快速安装与配置

### 1. 在安装有 AEDT 的机器上安装

```console
pipx install ansysem-agent-bridge
ansysem-agent --pretty doctor
```

安装 `ansysem-agent-bridge 0.4.0a1` 时会自动安装兼容版本 `eda-bridge-runtime>=0.3.0a1,<0.4`。请显式绑定需要使用的 AEDT 安装路径，避免静默误选版本：

```console
ansysem-agent --pretty setup \
  --aedt-root /path/to/AnsysEM/v261 \
  --version 2026.1 \
  --personal-lib /path/to/your/AEDT/PersonalLib \
  --docs-root /path/to/private/local/docs
```

在运行中的 AEDT 会话里注册/刷新桌面插件与右键菜单（无头服务器在 `setup` 时可加 `--skip-context-addin`）：

```console
ansysem-agent --profile <profile> context-addin install --version <version> --port <port> --process-id <pid>
```

### 2. 接入 AI 客户端（开箱即用 MCP 配置）

将以下配置写入 **Antigravity**、**Claude Code**、**Cursor** 或任意 MCP 客户端的 `mcpServers`：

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

在本地或 SSH 服务器上由 Runtime 托管接入：

```console
ansysem-agent runtime serve
```

---

## 原生 AEDT 实测证据与性能基线

> **说明：** 以下指标均来自公开合成测试工程中的受限观测，不构成通用求解性能保证。单独截图不能证明网格收敛或电性能正确；完整验收必须同步核查工程包完整性、有限频点数据、CSV/Touchstone 导出以及保存关闭后的全新重开。

### HFSS 3D Layout 从零建模到原生 Report 验收

| 在 AEDT 中建立并重开的模型 | 留在工程中的原生 S 参数报告 |
| --- | --- |
| ![真实 AEDT 窗口中的工程树、TOP SUB GND 叠层、走线和边缘端口](docs/assets/readme/ansys-native-layout-stackup.png) | ![公开双端口验收工程中的原生 AEDT S 参数 Report](docs/assets/readme/ansys-native-s-parameters.png) |

公开的 AEDT 2026 R1 验收在 Linux 与 Windows 均跑通全流程：

- 从空白 HFSS 3D Layout 工程创建双材料、`GND / SUB / TOP` 三层叠层、地平面、微带信号线、`P1 / P2` 边缘端口及 `Setup1`；
- 求解 1–5 GHz 五个明确频点，导出有限 S 参数 CSV 并持久保存原生 AEDT Report；
- 关闭并全新重开工程后通过全部校验（[Linux AEDT 2026 R1 验收](docs/VALIDATION_AEDT_2026R1_LINUX.md) · [从零到报告脱敏记录](docs/VALIDATION_2026-08-30_HFSS3DLAYOUT_WORKFLOW.md)）。

### 亚秒级现场可控修改与局部回滚（`0.2.0a12` / `0.3.0a1` 实测基线）

![ADS 和 AEDT 中现场可控微调延迟对比图](docs/assets/readme/supervised-live-edit-latency.png)

| AEDT 2026 R1 实时现场操作 | 实测耗时 | 行为保证 |
| --- | ---: | --- |
| 热态参数修改调用 | **296–453 ms** | 复用已绑定的现场 AEDT gRPC 进程 |
| 在 `TOP` 层新建 `2 mm × 1 mm` 矩形并回读 | **937 ms** | 立即回读精确几何属性 |
| 精确幂等重放 | **12 ms** | 零重复对象创建 |
| 带指纹校验的局部补丁回滚 | **204 ms** | 确认仅移除该补丁新建的对象 |

Codex 与 Pi Agent 均独立通过了新建、幂等重放与局部回滚契约（[现场编辑脱敏证据](docs/VALIDATION_2026-08-31_LIVE_EDIT.md)）。

---

## 保护式候选工程工作流（`copy_solve` 与检查点）

1. 通过 `[@eda:Sn ...]` 或 `EDA_CONTEXT:v2:` 精确锁定 AEDT 工程与 Design。
2. 先调用只读 `eda.inspect` 查看实时 `design_manifest`（Setup、Sweep、激励与变量）。
3. 若处于可观测 GUI 会话微调阶段，使用带 `aedt_undo` / `branch_name` 回滚的 `live_patch`。
4. 涉及长耗时或批处理仿真时，使用 `copy_solve` 克隆 `.aedt` + `.aedb` 候选副本，通过 `eda.job` 跟踪进度并在全新重开验证通过后再按需提升交付物（[候选工程生命周期](docs/WORKSPACE_LIFECYCLE.md)）。

确定性批量 CLI 执行示例：

```console
ansysem-agent --pretty --profile <profile-id> \
  model apply --plan /path/to/operation-plan.json --redact-paths
```

---

## 你可以直接向 Agent 提出的工程任务

| 自然语言请求示例 | AnsysEM Agent Bridge 执行核验项 |
| --- | --- |
| “确认当前绑定的是哪个 AEDT 版本、工程与 Design。” | 精确校验版本号、工程路径、Design、编辑器、PID、Display 与运行配置 |
| “只读查看我选中的 `[@eda:S1 Port1]` 的 Setup 和变量。” | 返回带缓存的 `design_manifest`、工程包完整性与变量列表 |
| “查一下当前 AEDT 版本对应的 PyAEDT / PyEDB API。” | 在私有本地文档与 `helpers.py` 索引中检索，不启动 AEDT GUI |
| “在当前打开的 AEDT 窗口里先调整走线参数，先别保存。” | 在已绑定 GUI 会话执行 `live_patch`，立即回读并支持撤销/分支回滚 |
| “克隆一份副本跑 1–5 GHz 扫频，导出 S11/S21 并实时看进度。” | 拉起独立 `copy_solve` 候选副本并通过 `eda.job` 推送实时进度与取消能力 |
| “SSH 断线了，刚刚提交的 HFSS 仿真算完了吗？” | 直接读取持久化回执与事件流，绝不重复提交计算 |

完整约束详见 [能力与证据矩阵](docs/CAPABILITY_MATRIX.md)。

---

## 安全与隐私边界

- 绝不隐式挑选“最新版本”或盲猜未绑定前台窗口。
- 处理 HFSS 3D Layout 时绝不仅凭单个 `.aedt` 文件就做断言，强制核验完整 `.aedb` 目录包。
- `copy_solve` 严禁直接在原始工程上试错；现场编辑绝不隐式保存或强杀用户窗口。
- 即使未配置可选 Markdown 经验包，官方 PyAEDT / PyEDB / gRPC 仍可通过受管事务正常运行（[原生执行说明](docs/NATIVE_EXECUTION.md)）。
- 客户模型、`.aedt`/`.aedb` 数据与厂商帮助文档全程不出 AEDT 宿主机。

---

## 常见问题（FAQ）

<details>
<summary><strong>1. AI 改模型或跑仿真会污染我的原始 <code>.aedt</code> / <code>.aedb</code> 工程吗？</strong></summary>
<p>默认不会。仿真通过隔离的 <code>copy_solve</code> 候选副本完成，原工程零改动；现场 GUI 微调默认走 <code>aedt_undo</code> 或 <code>branch_name</code> 原子分支回滚，且绝不隐式保存。</p>
</details>

<details>
<summary><strong>2. <code>0.4.0a1</code> 相比 <code>0.3.x</code> 升级了哪些核心能力？</strong></summary>
<p>新增预热 GTK3/Tk“指哪打哪”热键弹窗（输出 <code>[@eda:Sn ...]</code> 短句柄）、<code>eda.context</code> 中带 TTL 缓存的实时 AEDT <code>design_manifest</code>、<code>sdk_docs</code> 内置 <code>helpers.py</code> 检索、<code>aedt_undo</code> / 原子分支回滚，以及带实时求解进度监控的分离式 <code>copy_solve</code>。</p>
</details>

<details>
<summary><strong>3. 不打开 AEDT 桌面界面时可以使用 PyEDB 吗？</strong></summary>
<p>可以。AnsysEM Agent Bridge 将 SDK 与执行模式分开：离线 PyEDB、后台无头 AEDT 与现场绑定 GUI 遵循同一套协议与验证门槛。</p>
</details>

<details>
<summary><strong>4. 如何中止一个正在长时间求解的 HFSS 任务？</strong></summary>
<p>直接让 Agent 调用 <code>eda.job</code> 取消指令，或在 DeepSeek Harness / Environment Center Web 控制台中点击取消对应 Job ID，后台进程会干净终止并保持原工程完好。</p>
</details>

---

## 更多文档与参考

- [能力与证据矩阵](docs/CAPABILITY_MATRIX.md) · [Operation 分类与判断](docs/OPERATION_CLASSIFICATION.md)
- [候选工程生命周期](docs/WORKSPACE_LIFECYCLE.md) · [执行上下文契约](docs/EXECUTION_CONTEXT_CONTRACT.md)
- [架构说明](docs/ARCHITECTURE.md) · [原生执行方式与迁移](docs/NATIVE_EXECUTION.md)
- [上下文图文指南](docs/CONTEXT_GUIDE.md) · [版本契约](docs/RELEASE_CONTRACT.md) · [安全策略](SECURITY.md)
- [Linux AEDT 2026 R1 验收](docs/VALIDATION_AEDT_2026R1_LINUX.md) · [从零到报告验收](docs/VALIDATION_2026-08-30_HFSS3DLAYOUT_WORKFLOW.md) · [现场编辑脱敏证据](docs/VALIDATION_2026-08-31_LIVE_EDIT.md)
