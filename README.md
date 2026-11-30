# AtlasRuntime

**面向软件工程工作流的上下文感知与可靠执行Runtime**

简体中文 | [English](README.en.md)

[![版本 v0.1.0](https://img.shields.io/badge/version-v0.1.0-225a9e)](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.1.0)
[![MIT License](https://img.shields.io/badge/license-MIT-267567)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-346796)](pyproject.toml)

**从 Agent 任务执行到可审查、可追踪的代码交付。**

![使用确定性 Provider 和独立 Git 工作区的真实 Workbench](docs/assets/demo/01-workbench-overview.png)

*确定性演示 · 真实 Workbench、OpenSandbox 和可丢弃 Git 工作区。*

## 项目概览

AtlasRuntime 是项目的公开名称。Python 包 `atlasos` 和 CLI `atlas` 为兼容性保留。

AtlasRuntime 在 [AnyCode 0.9.0](https://github.com/Quantlix/anycode) 上增加显式 Context Plane、可信执行、选择性委派和可审查交付。AnyCode 提供 Agent Loop、任务生命周期、DAG 调度、Checkpoint 和 Provider 接口。AtlasRuntime 在这些接口之上实现上下文选择、工具和权限治理、资源结算与执行证据。

项目的两项**核心**是 Context Engineering 和 Reliable Execution，**扩展**是 Adaptive Delegation。产品层包括 Web Workbench、CLI、API、Patch Review 和 Historical Replay。技术栈使用 **Python、AnyCode、FastAPI、OpenSandbox、SQLite、DeepSeek API、MCP、SSE**。

## 工程问题

| 问题 | 工程影响 |
|---|---|
| 上下文增长 | 代码、工具输出和对话历史随请求累积。 |
| 缓存稳定性 | 异步完成顺序和历史改写可能损害可复用的 Prompt 前缀。 |
| 多 Agent 协作 | 并行执行增加上下文复制、协调和集成成本。 |
| 执行权限 | 模型生成的工具参数仍需可信身份、路径检查和实际结果。 |
| 可观测性 | 最终回复无法说明工具是否执行、资源如何结算或交付物是否正确。 |
| 受控交付 | 沙箱修改写入原 Git 工作区前需要审查。 |

## 设计目标

为任务组织独立、可版本化的上下文，并确定性地渲染。上下文转换可选，原始内容由受限引用按需读取。Host 控制委派；Agent 共享预算，实际操作留下持久证据。用户通过 Web 或 CLI 在沙箱执行任务、审查和应用补丁，再使用回放与独立验收检查交付。

## 系统架构

![AtlasRuntime 架构图，区分 Workflow、Coding 和 Main-driven 的实际接入](docs/assets/architecture.svg)

Workflow 使用显式任务级 Builder 和稳定渲染器。Coding 可以显式启用该 Builder。Main-driven Direct 和 Dynamic 使用上游任务 Prompt Builder，Dynamic 提供 Host 控制的委派。图中的工具、沙箱及补丁流程用于相应的 Coding 路径。[执行路径矩阵](docs/mechanism-registry.md) · [架构图源码](docs/assets/architecture.mmd)

## 六项技术贡献

### 1. Context 与工具工程

**问题。** 任务依赖的输出需要可重复组织，大工具目录会增加工具 Schema 成本。

**设计与实现。** 版本化 `ContextStore` 保存由 `ContextKind` 分类的 `ContextBlock`，`ContextRef` 解析指定版本。`AtlasTaskPromptBuilder` 结合 `TaskScopedSelector` 和 `StablePromptRenderer`，选取当前任务及直接依赖，固定顺序、任务 ID、版本与分隔符，记录布局、完整 Prompt 和稳定前缀指纹。默认使用 Identity，可选 ContextPilot 外部去重后端。Workflow 可显式启用 Context-locality Placement，综合依赖、Worker 能力、交接成本与计划负载。显式 Workflow Recovery 校验 AnyCode Checkpoint 和兼容性清单，重建上下文存储、恢复引用并验证布局与 Prompt 等价。

Tool Catalog 将原生工具面与关键词或语义检索、`dispatch_action` 渐进披露分开，包括 MCP。结构化交接通过受限预览和生产者、消费者授权的分页读取传递产物。可选 Ingress Offloading 与实验性 Rolling-2 保留原始结果，通过 `history.read` 执行运行与任务范围授权和 SHA-256 校验，两者默认关闭。ContextPilot Batch Reorder 保留历史记录。

**证据与取舍。** 内容固定时，反转任务完成顺序仍保持布局与指纹。已有观测覆盖 Provider 输入、输出、缓存命中与未命中、累计和峰值 Token、指纹、映射字节、引用读取与归档校验，具体字段取决于实际路径。稳定字节可独立验证，缓存复用与正确性交付取决于工作负载。恢复证据适用于显式 Workflow API。[设计基线](docs/design-baseline.md) · [Context 证据](docs/evaluation-contract.md)

### 2. 多 Agent 编排

**问题。** 合理拆分任务仍可能浪费预算，或产生难以集成的交付物。

**设计与实现。** Workflow 与评测 Runner 支持静态 DAG。Main-driven Dynamic 通过 `delegate_tasks` 接收 Main 的委派建议，由 Host Router 决定准入。Placement 在适用的 Workflow 路径分配有能力的 Worker，Context Plane 选取任务输入。受限 Worker 并发执行，经结构化交接由 Main 集成。

```mermaid
flowchart LR
    M[Main Agent] --> D[delegate_tasks] --> R[Host Router]
    R -->|DIRECT| I[Main 继续执行]
    R -->|DELEGATE| W[受限 Worker]
    W --> S[共享沙箱] --> H[结构化交接]
    H --> I --> V[验证与审查]
```

**证据与取舍。** 确定性 Workbench 演示准入两个并发 Worker，导出各自文件及 Main 的集成文件。早期真实路由研究与该演示验证不同问题，无法从这些结果推导普遍的多 Agent 优势。[委派证据](docs/evaluation-summary.md) · [演示指南](docs/demo-guide.md)

![实际 Dynamic 运行中的准入、两个 Worker 和交接引用](docs/assets/demo/03-multi-agent.png)

*确定性演示 · 两个 Worker 完成并向 Main 返回交接引用。*

### 3. 执行治理

**问题。** 模型提出的调用与补丁产生实际影响前，需要独立授权。

**设计与实现。** `ScopedWorkerFactory` 生成可信 `ExecutionContext`，Capability 与 Ownership 约束可执行操作。 `ActionSafetyGate` 根据策略与实际身份产生 `ALLOW`、`DENY` 或 `REQUIRE_HUMAN`。沙箱绑定隔离工作区。Patch Review 在 Apply 或 Reject 前检查原始 Git 快照与补丁摘要，并将漂移显示为冲突。

```mermaid
flowchart LR
    C[工具调用] --> I[可信 Worker 与 Ownership] --> G[Action Safety Gate]
    G -->|DENY| B[记录拒绝]
    G -->|REQUIRE_HUMAN| H[人工确认]
    G -->|ALLOW| E[持久 Ledger 与沙箱执行]
    H -->|已确认| E
    E --> P[补丁审查] --> A[Apply 或 Reject]
```

**证据与取舍。** 一次历史控制面验证记录 15 次允许、1 次拒绝、8 次等待人工确认，样本中的门禁旁路为 0。Direct 演示按审查结果改动一个工作树文件，Git HEAD 与索引保持原样。结论覆盖已测路径。[验证证据](docs/evaluation-summary.md) · [演示指南](docs/demo-guide.md)

![实际 Unified Diff 和 Apply、Reject 控件](docs/assets/demo/04-patch-review.png)

*确定性演示 · 实际产品中的 Unified Diff 和显式审查入口。*

### 4. 资源管理

**问题。** 多个 Worker 各自准备请求时，可能超量预留资源。

**设计与实现。** `RunBudgetState` 在 Worker 间共享预算。每次 Provider 请求根据估计预留进行准入，实际用量返回后结算。轮次限制和审计记录区分已测耗尽、未知用量和执行完整性错误。

**证据与取舍。** 正式 Context 消融实验结算了 382 条完成请求，总计约 773 万 System Token。估算用于准入，实际报告用量用于结算。共享预算是基于估算的运行约束。[评测合同](docs/evaluation-contract.md)

### 5. 可靠性与可观测性

**问题。** 工具报错后，外部副作用可能未知，模型正常回复也可能产生错误交付。

**设计与实现。** SQLite Action Ledger 保存动作身份、请求与结果摘要、状态和幂等信息。系统区分明确的执行前错误、已观测到无变更和未知副作用；未知副作用停止自动重试。Provider Request Journal、Trajectory 和独立 Oracle 分别保存资源、执行、正确性证据。

**证据与取舍。** Historical Replay 读取原始记录，保留未知与零的区别。Workflow Checkpoint Recovery 需要显式调用；普通 Coding 运行按其边界保存执行证据和审查记录。[执行入口](docs/runtime-entrypoints.md) · [演示指南](docs/demo-guide.md)

### 6. 产品架构

**问题。** Coding Runtime 需要一条从用户任务到 Git 修改的可检查链路。

**设计与实现。** Workbench、CLI、API 共享 ApplicationService，按支持范围选择 Workflow、Coding、Main-driven Direct 与 Dynamic。实时视图展示 SSE、Worker、工具事件与资源计数；沙箱导出转为 Unified Diff，可 Apply、Reject 或报告冲突；Historical Replay 展示轨迹、上下文资源和 Provider 请求。

**证据与取舍。** 真实 OpenSandbox 中的 Direct 和 Dynamic 确定性演示均完成。Direct Apply 改动了可丢弃工作区；Dynamic Reject 后原工作区保持干净。历史 Provider Trace 保留实际终态。[八张截图与操作步骤](docs/demo-guide.md)

![实际 Dynamic 运行的历史回放和 Worker 轨迹](docs/assets/demo/06-replay.png)

*确定性演示 · Historical Replay 展示已记录运行及 Worker 轨迹。*

## 工程成果

**Situation。** Coding Agent 持续积累上下文，协作和外部操作增加审计难度。**Task。** 在现有框架上构建结构化、受控的交付运行时。**Action。** 实现任务级上下文选择、确定性渲染、按需工具、结构化交接、Host 委派、受限沙箱、共享预算和补丁审查。**Result。** 交付可运行、可回放、可复现的产品，并独立记录工程取舍。

| 证据 | 观察结果与边界 |
|---|---|
| 确定性渲染 | 反转完成顺序后布局一致，同一内容生成同一指纹。[Stage 2](docs/stages/02-context-runtime-notes.md) |
| 精确去重 | 一组暖缓存工作负载的 Provider Prompt Token 从 19,868 降至 18,372，缓存未命中从 924 降至 836（−9.52%）。[Stage 3](docs/stages/03-contextpilot-notes.md) |
| 工具渐进披露 | Schema 微基准中的工具面 Prompt Token 从 2,599 降至 1,399（−46.2%）。[证据摘要](docs/evaluation-summary.md) |
| Context 消融 | 12 个有效格、382 次真实请求、约 773 万 System Token。固定确定性轨迹的映射 JSON 减少 18.15%，补丁与 Oracle 相同。真实运行显示缓存、引用开销和交付正确性取舍，两项实验机制均默认关闭。[评测合同](docs/evaluation-contract.md) |

## 快速开始

```powershell
git clone https://github.com/Melon235/AtlasRuntime.git
cd AtlasRuntime
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[app,sandbox]"
.\.venv\Scripts\atlas.exe --help
```

按[演示指南](docs/demo-guide.md)启动本地 OpenSandbox 并创建可丢弃 Git 工作区，随后运行 Workbench 并访问 [localhost:8871](http://127.0.0.1:8871)。

```powershell
.\.venv\Scripts\atlas.exe web --provider deterministic --host 127.0.0.1 --port 8871 --runs-root .atlas-demo/runs
```

选择 `main_direct` 和干净的演示工作区，启用审查，完成后打开 Historical Replay。指南提供对应 CLI 命令、Dynamic 许可路径和只读回放入口。可选 DeepSeek 推理使用 `.env.example` 配置，可能产生费用。

## 仓库结构

| 路径 | 职责 |
|---|---|
| `src/atlasos/context/`、`placement/`、`durability/` | 版本化上下文、选择、渲染、放置和恢复 |
| `src/atlasos/tools/`、`delegation/` | 工具面、分发、路由和产物交接 |
| `src/atlasos/actions/`、`ledger/`、`sandbox/` | 授权、幂等和隔离执行 |
| `src/atlasos/metrics/`、`trajectory/`、`app/` | 资源观测、轨迹、CLI 和 Workbench |
| `experiments/`、`tests/`、`docs/` | 评测、验证和文档 |

## 发布与许可证

[Release v0.1.0](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.1.0) · [变更记录](CHANGELOG.md) · [架构合同](docs/architecture-design-contract.md) · [求职展示](docs/portfolio.zh-CN.md)

AtlasRuntime 原创代码使用 [MIT License](LICENSE)。依赖归属与条款见[第三方声明](THIRD_PARTY.md)。
