<div align="center">

# AtlasRuntime

**Context-aware and Reliable Agent Runtime**

面向软件工程任务，让 Agent 的上下文交接、工具执行与协作过程可验证、可治理、可追踪。

[**v0.2.0 Release**](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.2.0) · [English](README.en.md) · [快速开始](docs/product/quick-start.md) · [工程案例](docs/product/engineering-case-study.md) · [架构](docs/product/architecture.md)

</div>

AtlasRuntime 基于 **AnyCode 0.9.0**，在其 Agent Loop 和调度基础上实现 **Context Plane、可信执行治理与交互式 Workbench**。支持固定 DAG、自动规划 DAG、单 Main、动态委派四条执行路径。

| 上下文交接 | 执行治理 | 运行解释 |
| :--- | :--- | :--- |
| 节点拿到了哪些资料，版本是否一致？ | 这次工具调用是否被授权，批准对应哪个动作？ | 哪些 Worker 真正执行，失败发生在哪里？ |
| ContextBlock / Ref、精确绑定、交付证据 | Host 权限、动作账本、绑定审批 | Trace、Context Inspector、只读 Replay |

<p align="center">
  <img src="docs/product/screenshots/dynamic-trace.png" alt="Workbench Trace：归档真实 Dynamic 运行的 Main 与 Worker 波次" width="960">
</p>

*实际 Workbench：查看归档真实运行，展开 Worker 波次，并从节点追踪到对应 Context。*

## 三个设计亮点

### 01 · 把上下文交接变成可验证的数据流

复杂任务中，节点执行成功不代表下游获得了正确资料。AtlasRuntime 将**执行依赖**与**内容绑定**分别建模，用 ContextBlock / ContextRef 记录来源、范围、版本和摘要，再按任务选择与稳定渲染。

Context Inspector 将交付链拆为五个独立阶段：

```text
Requested → Host granted → Resolved → Rendered → SDK delivered
```

可以分别定位“Planner 没有声明资料”“引用解析失败”和“输入已经送达，但模型仍然答错”。每阶段依据自身记录判断，缺档保持 Unknown。

[Context 模型](src/atlasos/context/models.py) · [解析](src/atlasos/context/resolve.py) · [渲染](src/atlasos/context/renderer.py) · [资料交接案例](docs/product/engineering-case-study.md#案例一资料交接修正后的真实任务结果)

### 02 · 将工具权限和人工批准绑定到实际动作

工具发现、Host 授权、人工批准和实际执行分别处理。审批关联具体动作与输入摘要，执行仍经过原有权限检查及动作账本；用户批准不能覆盖 Host 拒绝。

在已验收的本地 stdio MCP 路径中，确定性 Main 可以真实读取文件、暂停等待审批，**批准后写入一次，拒绝后零次派发**。Workbench 可查看待审内容与执行状态。

[Action Safety Gate](src/atlasos/actions/gate.py) · [审批协调](src/atlasos/approvals/coordinator.py) · [MCP 与审批验收](tests/integration/test_tool_governance_workbench.py)

### 03 · 让动态委派既有边界，也能解释

Main 在执行中提出子任务，DelegationRouter 校验后才启动 Worker。Worker 完成后通过明确交接回到 Main，支持有界多轮协作。

Trace 区分**提案、准入、实际 Worker 波次和后续 Main 决策**。真实案例 `replay-v1-018` 记录了 **2 轮委派、3 个 Worker**，并有请求时间重叠证据；用户可以沿节点查看请求、工具、上下文及结果。

[委派服务](src/atlasos/delegation/service.py) · [Router](src/atlasos/delegation/router.py) · [交接](src/atlasos/delegation/handoff.py)

## 用结果说明工程价值

最有代表性的改进，是解决无工具 Planned 路径中的公开资料供给缺口：

| 验证问题 | 实际结果 | 口径 |
| :--- | :--- | :--- |
| 已知资料缺口条件能否重新完成任务？ | **历史失败组 9/10 通过**，另 2/2 正控通过 | 修正后的 WP0 定向诊断，总计 **11/12 独立 Oracle 通过** |
| Planner 能否采用新资料声明合同？ | **12/12** 新 Proposal 解析并获 Host 准入 | 真实 Planner 调用，没有复用历史计划 |
| 固定资料和前驱正文是否真正送达？ | **21/21 固定正文引用、11/11 前驱内容绑定** | 同一 WP0 批次，按交付义务计数 |
| 产品能否安装、启动并守住安全边界？ | **155/155 产品测试通过**，含 Windows 真实符号链接测试 | v0.2.0 公共 CI；另完成独立安装与 Workbench/MCP smoke |

**任务改进是已知失败样本的跨执行身份定向复验，不是总体成功率或严格因果对照。** 产品测试与模型任务评测分别计数。[逐条件结果与来源](docs/product/engineering-case-study.md) · [v0.2.0 公共 CI](https://github.com/Melon235/AtlasRuntime/actions/runs/47765986506) · [完整评测口径](docs/evaluation.md)

## 一分钟体验

准备 Python 3.12 和 uv，在仓库根目录运行：

```sh
uv sync --locked --python 3.12 --extra app --extra mcp
uv run --no-sync atlas workbench
```

打开 **<http://127.0.0.1:8000/workbench>**。默认只读，无需 API Key、Docker 或私有证据目录；首次安装需要可用依赖源或完整缓存。

按这个顺序体验：

1. **Trace**：选择 Dynamic 示例，查看 Main、两轮 Worker 和实际调用。
2. **Context**：选择 Planned 示例，沿节点检查资料来源与五阶段交付链。
3. **Mode Guide**：比较四种执行模式及各自输入要求。

需要操作本地工具和审批时：

```sh
uv run --no-sync atlas workbench local --port 8001
```

该入口使用确定性 Agent 与真实本地 stdio MCP，不调用 Provider 或 Sandbox。已配置的真实执行使用 [`atlas web` / `atlas run`](docs/runtime-entrypoints.md)；本地待审输入会在界面显示，请勿填入秘密。

<details>
<summary><strong>查看 Context Inspector 与人工审批界面</strong></summary>

![Context Inspector：独立展示资料声明、授权、解析、渲染与实际交付证据](docs/product/screenshots/context.png)

![Tools & Approvals：查看绑定动作并作出人工决定](docs/product/screenshots/approval.png)

</details>

## 四种模式，同一套工程基础

| 模式 | 谁决定任务分解 | 什么时候确定执行结构 | 适合的任务 | 真实 Replay |
| :--- | :--- | :--- | :--- | :--- |
| **Static DAG** | User / Host | 执行前固定 | 已知、可重复流程 | `replay-v1-048` |
| **Planned DAG** | Planner，经 Host 校验 | 执行前冻结 | 可以提前自动分解的任务 | `replay-wp0-075` |
| **Direct** | 单 Main | 随执行推进 | 单 Agent 能处理的任务 | `replay-v1-004` |
| **Dynamic** | Main 提案，Router 准入 | 执行中按需委派 | 子任务逐步发现的任务 | `replay-v1-018` |

选择依据是任务结构与协调代价。Static 需要人工规划，Planned 增加规划调用，Dynamic 增加委派和汇聚开销；四种模式的具体入口与边界见[模式指南](docs/product/mode-guide.md)。

## 从设计读到源码

```mermaid
flowchart LR
    Task[软件工程任务] --> Mode[Static / Planned / Direct / Dynamic]
    Mode --> Native[AnyCode 执行基础]
    Context[Atlas Context Plane<br/>选择 · 授权 · 绑定 · 渲染] <--> Native
    Native --> Governance[Atlas 执行治理<br/>权限 · 动作状态 · 审批]
    Governance --> Tools[工具 / MCP / Sandbox 适配]
    Native -.运行事件.-> UI[Workbench<br/>Trace / Context / Mode Guide]
    Context -.交付证据.-> UI
    Governance -.动作与审批状态.-> UI
```

*概念职责图；Context Plane 按具体入口接入，Main 原生消息历史单独保留。*

| 责任 | 实现归属 |
| :--- | :--- |
| Agent Loop、原生 DAG Scheduler、ToolRegistry / ToolExecutor | AnyCode 0.9.0 |
| 显式 Context Plane、可信授权、受限 Worker、共享预算、动作与审批绑定 | AtlasRuntime |
| Workbench、Trace Analyzer、Context Inspector、Mode Guide、安全 Replay | AtlasRuntime |
| 模型服务、Sandbox 基础设施、MCP 协议与 SDK | 对接第三方能力 |

[架构与调用链](docs/product/architecture.md) · [上游归属](docs/anycode-delta.md) · [工程案例](docs/product/engineering-case-study.md) · [评测结果](docs/evaluation.md) · [适用边界](docs/limitations.md)

---

**Python 3.12 · FastAPI · SSE · MCP · OpenSandbox integration**
发行/导入名 `atlasos`，CLI `atlas`。已发布 [v0.2.0](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.2.0)，采用 [MIT License](LICENSE)。
