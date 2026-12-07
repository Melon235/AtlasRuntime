<div align="center">

# AtlasRuntime

**Context-aware and Reliable Agent Runtime**

面向软件工程 Agent，提供显式上下文、可信执行治理与自适应协作。

[![Version v0.2.0](docs/assets/architecture/version.svg)](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.2.0)
[![Public product CI](https://github.com/Melon235/AtlasRuntime/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Melon235/AtlasRuntime/actions/workflows/ci.yml)
[![MIT License](docs/assets/architecture/license.svg)](LICENSE)

[English](README.en.md) · [功能](#core-features) · [架构](#system-architecture) · [快速开始](#quick-start) · [文档](#documentation)

</div>

基于 **AnyCode 0.9.0** 构建，以 **Context Engineering** 与 **Reliable Execution** 为双核心，**Adaptive Delegation** 为有界扩展。[上游与项目职责](docs/anycode-delta.md)。

## Core Features

| 能力 | 功能 |
| :--- | :--- |
| **Multi-mode Agent Orchestration** | 固定 DAG、自动规划 DAG、单 Main 与动态委派，匹配不同任务结构。 |
| **Context Engineering** | 用版本化 Block / Ref、任务范围选择和确定性渲染组织 Agent 输入。 |
| **Adaptive Delegation** | Main 按需提出子任务，Router 准入后启动受限 Worker。 |
| **Reliable Execution** | 以可信权限、动作账本、共享预算和明确终态治理执行。 |
| **Sandbox Execution** | 对接 OpenSandbox，支持工作区绑定、受控 Coding 与工件验证。 |
| **MCP Integration** | 通过 Host 配置接入 MCP 工具，统一发现、披露和受控派发。 |
| **Human-in-the-loop** | 对具体动作和输入摘要进行人工审批，批准后仍需权限复核。 |
| **Agent Observability** | 在 Workbench 联动查看 Trace、Context、工具审批与安全 Replay。 |

## System Architecture

应用通过四种模式进入执行；双核心分别管理上下文和动作状态，复用 AnyCode 执行基础，并由 Workbench 统一观测。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/system-architecture.svg">
  <img src="docs/assets/architecture/system-architecture.svg" alt="System architecture: two Atlas cores, AnyCode foundation and infrastructure adapters" width="800">
</picture>

上下文按入口接入：Workflow 使用任务选择与稳定渲染，显式图使用冻结绑定，Main 保留原生历史。[实际调用链](docs/runtime-entrypoints.md)。

## Execution Modes

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/execution-modes.svg">
  <img src="docs/assets/architecture/execution-modes.svg" alt="Static, Planned, Direct and Dynamic execution structures" width="800">
</picture>

| 模式 | 适用场景 | 执行组织 |
| :--- | :--- | :--- |
| **Static DAG** | 已知、可重复流程 | User / Host 提供固定任务图 |
| **Planned DAG** | 执行前自动分解任务 | Planner 提案，Host 校验并冻结 |
| **Main-driven Direct** | 单 Agent 可处理的任务 | Main 负责模型与工具循环 |
| **Main-driven Dynamic** | 执行中逐步发现子任务 | Main 提案，Router 准入有界波次 |

[Mode Guide](docs/product/mode-guide.md) 提供输入要求、实际启动入口与真实 Replay 示例。

## Key Engineering Innovations

### 01. Structured Context Plane

将逻辑上下文与物理 Prompt 解耦：ContextBlock / ContextRef 保留来源、Scope、Version 与 Digest，Store 保存内容，Selector 决定任务需要什么，Renderer 决定如何组织。执行依赖与内容绑定独立建模，资料交付按可信消费者授权。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/context-plane.svg">
  <img src="docs/assets/architecture/context-plane.svg" alt="Structured Context Plane" width="800">
</picture>

[Context model](src/atlasos/context/models.py) · [Selection](src/atlasos/context/selectors.py) · [Resolution](src/atlasos/context/resolve.py)

### 02. Selective Delegation & Dual-channel Handoff

将“是否委派”“如何执行”和“如何交接”分开：Router 校验 Main 提案，Worker 受身份、权限和并发边界约束。结果通过短摘要与持久化引用返回 Main，按需读取正文，再决定结束或继续下一轮。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/dynamic-delegation.svg">
  <img src="docs/assets/architecture/dynamic-delegation.svg" alt="Selective Delegation & Dual-channel Handoff" width="800">
</picture>

[Delegation](src/atlasos/delegation/service.py) · [Handoff](src/atlasos/delegation/handoff.py)

### 03. Governed & Durable Execution

Agent 提议动作，Host 保有执行权限；ActionSafetyGate 区分允许、需人工批准和拒绝。Action Ledger 记录稳定动作身份及结果，共享预算在请求前准入，审批绑定具体输入，副作用不确定时保留 uncertain 状态。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/governed-execution.svg">
  <img src="docs/assets/architecture/governed-execution.svg" alt="Governed & Durable Execution" width="800">
</picture>

[Safety gate](src/atlasos/actions/gate.py) · [Shared budget](src/atlasos/budget.py) · [Approval](src/atlasos/approvals/coordinator.py)

### 04. Validated Plan-to-DAG Compilation

将概率性规划结果转换为可检查的 Plan IR，再由 Host Validator 检查拓扑、能力和资料声明。Compiler 生成带身份与内容绑定的 Frozen DAG，复用既有 Scheduler 执行；拒绝发生在 Worker 启动之前。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/plan-compilation.svg">
  <img src="docs/assets/architecture/plan-compilation.svg" alt="Validated Plan-to-DAG Compilation" width="800">
</picture>

[Plan IR](src/atlasos/planning/ir.py) · [Validator](src/atlasos/planning/validator.py) · [Compiler](src/atlasos/planning/compiler.py)

### 05. Context Optimization Before Injection

在注入前分别控制成员选择、可选精确去重、稳定前缀与输入布局，工具面采用渐进式披露。identity 为默认 Transform，ContextPilot 去重按配置启用；这些机制在各自接线点组合，Main 原生历史保持独立。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/context-optimization.svg">
  <img src="docs/assets/architecture/context-optimization.svg" alt="Context Optimization Before Injection" width="800">
</picture>

[Transform](src/atlasos/context/transform.py) · [Renderer](src/atlasos/context/renderer.py) · [Tool runtime](src/atlasos/tools/runtime.py)

### 06. Evidence-based Agent Observability

将 Run、Node、Request 与 Context 交付证据关联，使执行轨迹可以追溯到实际输入。Requested、Granted、Resolved、Rendered 和 SDK Delivered 独立判断：缺档显示 Unknown，不以引用存在或最终答对反推正文送达。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/context-delivery.svg">
  <img src="docs/assets/architecture/context-delivery.svg" alt="Evidence-based Agent Observability" width="800">
</picture>

[Observability API](docs/product/architecture.md) · [Evidence cases](docs/product/engineering-case-study.md)

## Engineering Results

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/engineering-results.svg">
  <img src="docs/assets/architecture/engineering-results.svg" alt="WP0 targeted outcomes and v0.2.0 product acceptance" width="800">
</picture>

WP0 是已知资料缺口条件的跨执行身份定向复验，不是总体成功率或严格因果对照。资料交付义务与产品测试分别计数。

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/mechanism-results.svg">
  <img src="docs/assets/architecture/mechanism-results.svg" alt="Scoped historical results for tool disclosure, optional deduplication and locality placement" width="800">
</picture>

历史机制实验分别为 M1 工具面微基准、E2 精确重复输入负载、E3 离线局部性计划；不代表当前产品端到端成本或时延提升，缓存效果依负载而异。

- **Dynamic**：真实 2 轮委派、3 个 Worker，并有请求时间重叠证据（`replay-v1-018`）。
- **本地 MCP**：确定性 Main 验收中，批准后一次写入，拒绝后零次写派发。

[逐条件证据](docs/product/engineering-case-study.md) · [机制基线与来源身份](docs/product/mechanism-evidence.md) · [发布 CI](https://github.com/Melon235/AtlasRuntime/actions/runs/47765986506)

## Workbench

**Trace Analyzer** — 从真实归档运行中查看实际 Worker 波次与请求重叠。

![Dynamic Trace: real first parallel Worker wave](docs/assets/screenshots/trace-focus.png)

**Context Inspector** — 分阶段核对资料交付，独立保留缺档状态。

![Context Inspector: requested, granted, resolved, rendered and delivered](docs/assets/screenshots/context-focus.png)

**Tools & Approvals** — 查看具体本地动作与输入，再进行人工决策。

![Tools and Approvals: pending action review](docs/assets/screenshots/approval-focus.png)

[原始截图与裁剪记录](docs/assets/screenshots/README.md)。以上均裁剪自实际产品截图，保留原始状态。

## Quick Start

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

该入口使用确定性 Main 与真实本地 stdio MCP，不调用 Provider 或 Sandbox。真实执行的配置与权限要求见 [Quick Start](docs/product/quick-start.md) 和 [运行入口](docs/runtime-entrypoints.md)。

## Documentation

| 开始使用 | 理解设计 | 核对证据 |
| :--- | :--- | :--- |
| [快速开始](docs/product/quick-start.md) | [系统架构](docs/product/architecture.md) | [工程案例](docs/product/engineering-case-study.md) |
| [模式指南](docs/product/mode-guide.md) | [Context 设计](docs/design-baseline.md) | [机制实测](docs/product/mechanism-evidence.md) |
| [运行入口](docs/runtime-entrypoints.md) | [AnyCode 归属](docs/anycode-delta.md) | [评测](docs/evaluation.md) · [边界](docs/limitations.md) |

---

**Python 3.12 · FastAPI · SSE · MCP · OpenSandbox integration**

`atlasos` · `atlas` · [MIT License](LICENSE)
