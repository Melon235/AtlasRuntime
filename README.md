<div align="center">

# AtlasRuntime

**上下文感知与可靠执行的 Agent Runtime**

面向软件工程 Agent，提供显式上下文、可信执行治理与自适应协作。

[![Version v0.2.0](docs/assets/architecture/version.svg)](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.2.0)
[![Public product CI](https://github.com/Melon235/AtlasRuntime/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Melon235/AtlasRuntime/actions/workflows/ci.yml)
[![MIT License](docs/assets/architecture/license.svg)](LICENSE)

[English](README.en.md) · [功能](#核心功能) · [架构](#系统架构) · [快速开始](#快速开始) · [文档](#文档导航)

</div>

基于 **AnyCode 0.9.0** 构建，以 **上下文工程** 与 **可靠执行** 为双核心，**自适应委派** 为有界扩展。[上游与项目职责](docs/anycode-delta.md)。

## 核心功能

| 能力 | 功能 |
| :--- | :--- |
| **多模式 Agent 编排** | 固定 DAG、自动规划 DAG、单 Main 与动态委派，匹配不同任务结构。 |
| **上下文工程** | 用版本化 Block / Ref、任务范围选择和确定性渲染组织 Agent 输入。 |
| **自适应委派** | Main 按需提出子任务，Router 准入后启动受限 Worker。 |
| **可靠执行** | 以可信权限、动作账本、共享预算和明确终态治理执行。 |
| **Sandbox 执行** | 对接 OpenSandbox，支持工作区绑定、受控 Coding 与工件验证。 |
| **MCP 集成** | 通过 Host 配置接入 MCP 工具，统一发现、披露和受控派发。 |
| **人工审批（Human-in-the-loop）** | 对具体动作和输入摘要进行人工审批，批准后仍需权限复核。 |
| **Agent 可观测性** | 在 Workbench 联动查看 Trace、Context、工具审批与安全 Replay。 |

## 系统架构

应用通过四种模式进入执行；双核心分别管理上下文和动作状态，复用 AnyCode 执行基础，并由 Workbench 统一观测。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/zh/mobile/system-architecture.svg">
  <img src="docs/assets/architecture/zh/system-architecture.svg" alt="系统架构：双核心、AnyCode 基础与基础设施适配" width="800">
</picture>

上下文按入口接入：Workflow 使用任务选择与稳定渲染，显式图使用冻结绑定，Main 保留原生历史。[实际调用链](docs/runtime-entrypoints.md)。

## 执行模式

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/zh/mobile/execution-modes.svg">
  <img src="docs/assets/architecture/zh/execution-modes.svg" alt="Static、Planned、Direct 与 Dynamic 的执行结构" width="800">
</picture>

| 模式 | 适用场景 | 执行组织 |
| :--- | :--- | :--- |
| **Static DAG** | 已知、可重复流程 | User / Host 提供固定任务图 |
| **Planned DAG** | 执行前自动分解任务 | Planner 提案，Host 校验并冻结 |
| **Main-driven Direct** | 单 Agent 可处理的任务 | Main 负责模型与工具循环 |
| **Main-driven Dynamic** | 执行中逐步发现子任务 | Main 提案，Router 准入有界波次 |

[模式指南](docs/product/mode-guide.md) 提供输入要求、实际启动入口与真实 Replay 示例。

## 核心工程创新

### 01. 结构化上下文平面

将逻辑上下文与物理 Prompt 解耦：ContextBlock / ContextRef 保留来源、Scope、Version 与 Digest，Store 保存内容，Selector 决定任务需要什么，Renderer 决定如何组织。执行依赖与内容绑定独立建模，资料交付按可信消费者授权。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/zh/mobile/context-plane.svg">
  <img src="docs/assets/architecture/zh/context-plane.svg" alt="结构化上下文平面" width="800">
</picture>

[上下文模型](src/atlasos/context/models.py) · [选择机制](src/atlasos/context/selectors.py) · [引用解析](src/atlasos/context/resolve.py)

### 02. 选择性委派与双通道交接

将“是否委派”“如何执行”和“如何交接”分开：Router 校验 Main 提案，Worker 受身份、权限和并发边界约束。结果通过短摘要与持久化引用返回 Main，按需读取正文，再决定结束或继续下一轮。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/zh/mobile/dynamic-delegation.svg">
  <img src="docs/assets/architecture/zh/dynamic-delegation.svg" alt="选择性委派与双通道交接" width="800">
</picture>

[委派机制](src/atlasos/delegation/service.py) · [交接机制](src/atlasos/delegation/handoff.py)

### 03. 受治理的持久化执行

Agent 提议动作，Host 保有执行权限；ActionSafetyGate 区分允许、需人工批准和拒绝。Action Ledger 记录稳定动作身份及结果，共享预算在请求前准入，审批绑定具体输入，副作用不确定时保留 uncertain 状态。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/zh/mobile/governed-execution.svg">
  <img src="docs/assets/architecture/zh/governed-execution.svg" alt="受治理的持久化执行" width="800">
</picture>

[动作安全门禁](src/atlasos/actions/gate.py) · [共享预算](src/atlasos/budget.py) · [人工审批](src/atlasos/approvals/coordinator.py)

### 04. 经校验的 Plan-to-DAG 编译

将概率性规划结果转换为可检查的 Plan IR，再由 Host Validator 检查拓扑、能力和资料声明。Compiler 生成带身份与内容绑定的 Frozen DAG，复用既有 Scheduler 执行；拒绝发生在 Worker 启动之前。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/zh/mobile/plan-compilation.svg">
  <img src="docs/assets/architecture/zh/plan-compilation.svg" alt="经校验的 Plan-to-DAG 编译" width="800">
</picture>

[Plan IR](src/atlasos/planning/ir.py) · [校验器](src/atlasos/planning/validator.py) · [编译器](src/atlasos/planning/compiler.py)

### 05. 注入前的上下文优化

在注入前分别控制成员选择、可选精确去重、稳定前缀与输入布局，工具面采用渐进式披露。identity 为默认 Transform，ContextPilot 去重按配置启用；这些机制在各自接线点组合，Main 原生历史保持独立。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/zh/mobile/context-optimization.svg">
  <img src="docs/assets/architecture/zh/context-optimization.svg" alt="注入前的上下文优化" width="800">
</picture>

[上下文变换](src/atlasos/context/transform.py) · [渲染器](src/atlasos/context/renderer.py) · [工具执行](src/atlasos/tools/runtime.py)

### 06. 基于证据的 Agent 可观测性

将 Run、Node、Request 与 Context 交付证据关联，使执行轨迹可以追溯到实际输入。Requested、Granted、Resolved、Rendered 和 SDK Delivered 独立判断：缺档显示 Unknown，不以引用存在或最终答对反推正文送达。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/zh/mobile/context-delivery.svg">
  <img src="docs/assets/architecture/zh/context-delivery.svg" alt="基于证据的 Agent 可观测性" width="800">
</picture>

[可观测性 API](docs/product/architecture.md) · [证据案例](docs/product/engineering-case-study.md)

## 工程实测成果

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/zh/mobile/engineering-results.svg">
  <img src="docs/assets/architecture/zh/engineering-results.svg" alt="WP0 定向结果与 v0.2.0 产品验收" width="800">
</picture>

WP0 是已知资料缺口条件的跨执行身份定向复验，不是总体成功率或严格因果对照。资料交付义务与产品测试分别计数。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/zh/mobile/mechanism-results.svg">
  <img src="docs/assets/architecture/zh/mechanism-results.svg" alt="限定范围的工具披露、可选去重与局部性分配实验" width="800">
</picture>

历史机制实验分别为 M1 工具面微基准、E2 精确重复输入负载、E3 离线局部性计划；不代表当前产品端到端成本或时延提升，缓存效果依负载而异。

- **Dynamic**：真实 2 轮委派、3 个 Worker，并有请求时间重叠证据（`replay-v1-018`）。
- **本地 MCP**：确定性 Main 验收中，批准后一次写入，拒绝后零次写派发。

[逐条件证据](docs/product/engineering-case-study.md) · [机制基线与来源身份](docs/product/mechanism-evidence.md) · [发布 CI](https://github.com/Melon235/AtlasRuntime/actions/runs/47765986506)

## 工作台

**执行轨迹分析器（Trace Analyzer）** — 从真实归档运行中查看实际 Worker 波次与请求重叠。

![Dynamic 执行轨迹：真实两轮 Worker 委派](docs/assets/screenshots/zh/trace-focus.png)

**上下文检查器（Context Inspector）** — 分阶段核对资料交付，独立保留缺档状态。

![上下文检查器：请求、授权、解析、渲染与送达](docs/assets/screenshots/zh/context-focus.png)

**工具与审批** — 查看具体本地动作与输入，再进行人工决策。

![工具与审批：待审批的本地动作](docs/assets/screenshots/zh/approval-focus.png)

[中文界面截图与裁剪记录](docs/assets/screenshots/zh/README.md)。以上直接截取自实际中文 UI；历史回放与本地待审批动作分别标明，未改写界面状态。

## 快速开始

准备 Python 3.12 和 uv，在仓库根目录执行：

```sh
uv sync --locked --python 3.12 --extra app --extra mcp
uv run --no-sync atlas workbench
```

打开 **<http://127.0.0.1:8000/workbench>**。默认只读，无需 API Key、Docker 或私有证据；首次安装需要依赖源或完整缓存。

体验本地工具与人工审批：

```sh
uv run --no-sync atlas workbench local --port 8001
```

该入口使用确定性 Main 与真实本地 stdio MCP，不调用 Provider 或 Sandbox。真实执行的配置与权限要求见 [快速开始](docs/product/quick-start.md) 和 [运行入口](docs/runtime-entrypoints.md)。

如需跨主机使用 MCP，请先阅读[远程 MCP 接入与安全校验](docs/remote-mcp.md)。根据[示例配置](examples/remote-mcp.json)声明 HTTPS 服务和工具权限后，用 `atlas mcp-check <配置文件>` 检查连接和工具定义。远程服务默认关闭。

只有受管代理出口时，可参考[匿名查询 Microsoft Learn 的配置](examples/microsoft-learn-mcp.json)。在 Python 宿主中运行 PlanDAG 时，可以[为指定节点分配只读 MCP 工具](docs/remote-mcp.md#分配给-plandag-节点)。汇总节点只接收已声明的交付内容。

## 文档导航

| 开始使用 | 理解设计 | 核对证据 |
| :--- | :--- | :--- |
| [快速开始](docs/product/quick-start.md) | [系统架构](docs/product/architecture.md) | [工程案例](docs/product/engineering-case-study.md) |
| [模式指南](docs/product/mode-guide.md) | [Context 设计](docs/design-baseline.md) | [机制实测](docs/product/mechanism-evidence.md) |
| [运行入口](docs/runtime-entrypoints.md) | [AnyCode 归属](docs/anycode-delta.md) | [评测](docs/evaluation.md) · [边界](docs/limitations.md) |

---

**Python 3.12 · FastAPI · SSE · MCP · OpenSandbox integration**

`atlasos` · `atlas` · [MIT License](LICENSE)
