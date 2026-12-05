# AnsysEM Agent Bridge

<p align="center">
  <img src="docs/assets/readme/logo.png" width="150" alt="AnsysEM Agent Bridge logo">
</p>

<p align="center"><strong>在 Ansys AEDT 中直观选定走线、端口或 Setup——查看结构、可撤回现场微调或克隆隔离仿真，绝不拿原工程当草稿纸。</strong></p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> ·
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="PyPI" src="https://img.shields.io/pypi/v/ansysem-agent-bridge"></a>
  <a href="https://pypi.org/project/ansysem-agent-bridge/"><img alt="Python" src="https://img.shields.io/pypi/pyversions/ansysem-agent-bridge"></a>
  <a href="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/cottman99/ansysem-agent-bridge/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/cottman99/ansysem-agent-bridge"></a>
</p>

**AnsysEM Agent Bridge** 是面向 **Ansys Electronics Desktop (AEDT)**（**HFSS**、**HFSS 3D Layout**、**PyAEDT** 与 **PyEDB**）的开源 **MCP 自动化桥接器**（支持 **Windows 与 Linux**）。配合 [EDA Bridge Runtime](https://github.com/cottman99/eda-bridge-runtime)（`>=0.3.0a1,<0.4`），让 **Codex**、**Antigravity**、**Claude Code**、**Cursor**、**Pi** 与 **DeepSeek Harness** 通过极简 `[@eda:Sn ...]` 短句柄精准识别你在模型树或画布选中的对象、可撤回地调整参数并拉起带进度监控的隔离 EM 求解。

![射频工程师从衬底叠层和端口出发，经过电磁求解得到 S 参数结果](docs/assets/readme/ansysem-engineer-workflow-v3.png)

---

## 实景效果 Showcase：悬浮窗点选与原生 AEDT 成果

### 1. AEDT 画面实时弹出 Point-and-Ask（`Enter` / `+ 暂存` / `Ctrl+Enter`）

在 **HFSS** 或 **HFSS 3D Layout** 中框选端口、微带线或 Setup，在悬浮窗输入一句需求即可：`Enter` 复制单条短句柄 `[@eda:S2 ...]`、`+ 暂存` 静默加入队列、`Ctrl+Enter` 整批合并发送：

![真实 Ansys AEDT 2026 R1 HFSS 3D Layout 窗口及实时弹出的 Point-and-Ask 悬浮窗](docs/assets/readme/showcase-aedt-popover.png)

> **真实对话流示例：**
> ```text
> 你：  把 [@eda:S2 HFSS_TwoPort_Demo:MicrostripDemo] 克隆到候选副本跑 1–5 GHz 扫频，
>       导出 S11/S21 CSV 并把原生 S 参数 Report 留在工程里。
> AI：  读取叠层、端口与 Setup1 设置 → 自动克隆完整 .aedt + .aedb 目录包 →
>       实时回报求解进度 → 核验有限 S 参数并在全新重开后确认 Report。
> ```

### 2. 原生 AEDT 叠层模型、树节点多选与 S 参数报告实拍

| 在 AEDT 中建立并重开的模型窗口 | 留在工程中的原生 S 参数 Report |
| --- | --- |
| ![真实 AEDT 窗口中的工程树、TOP SUB GND 叠层、走线和边缘端口](docs/assets/readme/ansys-native-layout-stackup.png) | ![公开双端口验收工程中的原生 AEDT S 参数 Report](docs/assets/readme/ansys-native-s-parameters.png) |

同时保留工程树多选右键菜单（**Copy Agent Context...**）与 **Automation** 选项卡（**Stage Selection for Agent**、**Use Current Design with Agent**、**Copy Agent Context**、**Agent Connection Status**）：

| 工程树多选右键菜单 | Automation 选项卡画布选区 |
| --- | --- |
| ![工程树多选截图](docs/images/context-tree-multiselect.png) | ![画布选区截图](docs/images/context-canvas.png) |

查看更新后的[上下文与指哪打哪指南](docs/CONTEXT_GUIDE.md)，或下载历史图文 PDF：[Linux-Ansys-Guide.pdf](https://github.com/cottman99/ansysem-agent-bridge/releases/download/v0.4.0a1/Linux-Ansys-Guide.pdf) · [EDA-Context-Guide.pdf](https://github.com/cottman99/ansysem-agent-bridge/releases/download/v0.4.0a1/EDA-Context-Guide.pdf)。

---

## 3 分钟快速上手

### 场景 A — 单机使用（AI 客户端与 AEDT 在同一台电脑）

```console
# 1. 连带依赖一起暴露 eda-runtime 命令
pipx install --include-deps ansysem-agent-bridge

# 2. 显式绑定要使用的 AEDT 安装路径（绝不静默误选其他版本）
ansysem-agent --pretty setup \
  --aedt-root /path/to/AnsysEM/v261 \
  --version 2026.1 \
  --personal-lib /path/to/your/AEDT/PersonalLib \
  --docs-root /path/to/private/local/docs

# 3. 自动发现并注册到 EDA Bridge Runtime
eda-runtime connect --local
ansysem-agent --pretty doctor
```

### 场景 B — 笔记本 AI + 远程 Linux AEDT 服务器（SSH）

1. **在远程 Linux AEDT 服务器**：`pipx install ansysem-agent-bridge` 并完成 `ansysem-agent --pretty setup ...`（无头服务器可加 `--skip-context-addin`）。
2. **在本机笔记本**：安装 `eda-bridge-runtime==0.3.0a1`，执行 `eda-runtime connect --ssh user@aedt-server` 一键托管（启动 `eda-runtime ui` 即开启 X11/Xvfb 选区自动同步到本机剪贴板）。

在已打开的 AEDT 会话中刷新/激活桌面插件：

```console
ansysem-agent --profile <profile> context-addin install --version <version> --port <port> --process-id <pid>
```

### 接入 MCP 客户端

添加到 **Antigravity**、**Claude Code**、**Cursor** 或任意 MCP 客户端的 `mcpServers`（客户端自动按 stdio 拉起）：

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

使用 **Codex** 可直接运行 `eda-runtime agent-profile codex install --surface vnext`。

---

## 三级安全执行模式

| 执行模式 | AEDT / PyEDB 中的真实行为 | 文件安全性 |
| --- | --- | --- |
| **`inspect`** | 读取当前工程 Setup、Sweep、激励、变量以及匹配版本的官方 PyAEDT / PyEDB API 参考 | **严格只读**（对 `.aedt`/`.aedb` 零写入） |
| **`live_patch`** | 精确绑定当前 AEDT 会话（版本、端口、PID、工程、Design），支持 AEDT Undo 与原子分支回滚 | **现场可撤回**（绝不隐式保存） |
| **`copy_solve`** | 克隆完整 `.aedt` + `.aedb` 目录包至候选目录，分离运行 EM 求解并实时上报进度、通过全新重开验收 | **隔离副本**（原工程完好无损） |

确定性批量 CLI 执行示例：

```console
ansysem-agent --pretty --profile <profile-id> \
  model apply --plan /path/to/operation-plan.json --redact-paths
```

---

## 原生 AEDT 实证与性能基线

> **范围说明：** 以下数据源自公开合成测试工程中的受限基线，不构成通用求解性能保证。单独截图不能证明电磁网格收敛；验收门槛会完整核验目录包、有限频点数据、CSV/Touchstone 导出与全新重开一致性。

### HFSS 3D Layout 从零建模到原生 Report 验收

- 从空白 HFSS 3D Layout 工程新建双材料、`GND / SUB / TOP` 叠层、地平面、微带信号线、`P1 / P2` 边缘端口与 `Setup1`，求解 1–5 GHz 五个频点、导出 CSV 并保存/重开原生 Report（[Linux AEDT 2026 R1 验收](docs/VALIDATION_AEDT_2026R1_LINUX.md) · [从零到报告证据](docs/VALIDATION_2026-08-30_HFSS3DLAYOUT_WORKFLOW.md)）。

### 亚秒级现场微调与局部回滚（`0.2.0a12` / `0.3.0a1` 实测基线）

![ADS 和 AEDT 中现场可控微调延迟对比图](docs/assets/readme/supervised-live-edit-latency.png)

| AEDT 2026 R1 现场操作 | 实测耗时 | 行为保证 |
| --- | ---: | --- |
| 热态参数修改调用 | **296–453 ms** | 复用已绑定的现场 AEDT 会话 |
| 在 `TOP` 层新建 `2 mm × 1 mm` 矩形并回读 | **937 ms** | 立即回读精确几何属性 |
| 精确幂等重放 | **12 ms** | 零重复对象创建 |
| 指纹校验的局部补丁回滚 | **204 ms** | 确认仅移除该矩形 |

Codex 与 Pi Agent 均独立通过了新建、幂等重放与局部回滚验证（[现场编辑证据](docs/VALIDATION_2026-08-31_LIVE_EDIT.md)）。

---

## 安全与隐私边界

- 绝不盲猜未绑定前台窗口，也不擅自切换到未确认的 AEDT 版本。
- 处理 HFSS 3D Layout 时绝不只看单个 `.aedt` 文件，必须连带核验完整 `.aedb` 工程包。
- 原工程严禁作为求解试错草稿；现场 GUI 编辑绝不隐式保存或强杀用户窗口。
- 客户模型、`.aedt`/`.aedb` 工程包与厂商帮助文档全程不出 AEDT 宿主机。

---

## 常见问题（FAQ）与文档目录

<details>
<summary><strong>1. 会不会改坏我原本的 <code>.aedt</code> / <code>.aedb</code> 工程？</strong></summary>
<p>默认不会。长耗时求解全程在 <code>copy_solve</code> 克隆的独立候选目录包中运行；现场 GUI 微调支持 AEDT Undo 与原子分支回滚，且绝不隐式落盘保存。</p>
</details>

<details>
<summary><strong>2. 支持不打开 AEDT 界面直接用 PyEDB 吗？</strong></summary>
<p>支持。离线 PyEDB、后台无头 AEDT 与现场绑定 GUI 共用同一套受管协议与校验标准。</p>
</details>

<details>
<summary><strong>3. 运行 <code>pipx install ansysem-agent-bridge</code> 后找不到 <code>eda-runtime</code> 怎么办？</strong></summary>
<p>请使用 <code>pipx install --include-deps --force ansysem-agent-bridge</code>，或单独安装 <code>python -m pip install "eda-bridge-runtime==0.3.0a1"</code>。</p>
</details>

<details>
<summary><strong>4. 如何安全中断一个长耗时 HFSS 扫描？</strong></summary>
<p>让 Agent 通过 <code>eda.job</code> 取消，或在 Environment Center Web 控制台 / DeepSeek Harness 卡片点击取消，后台求解器会干净退出且不损坏原工程。</p>
</details>

- [能力与证据矩阵](docs/CAPABILITY_MATRIX.md) · [Operation 分类与判断](docs/OPERATION_CLASSIFICATION.md)
- [候选工程生命周期](docs/WORKSPACE_LIFECYCLE.md) · [执行上下文契约](docs/EXECUTION_CONTEXT_CONTRACT.md)
- [架构说明](docs/ARCHITECTURE.md) · [原生执行方式](docs/NATIVE_EXECUTION.md) · [上下文指南](docs/CONTEXT_GUIDE.md)
- [版本契约](docs/RELEASE_CONTRACT.md) · [安全策略](SECURITY.md) · [更新日志](CHANGELOG.md)
- [Linux AEDT 2026 R1 验收](docs/VALIDATION_AEDT_2026R1_LINUX.md) · [HFSS 3D Layout 工作流](docs/VALIDATION_2026-08-30_HFSS3DLAYOUT_WORKFLOW.md) · [现场编辑证据](docs/VALIDATION_2026-08-31_LIVE_EDIT.md)
