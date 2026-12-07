# AtlasRuntime

AtlasRuntime 是一个面向软件工程任务的上下文感知型 Agent Runtime，提供多模式任务编排、上下文管理、受控执行、动态委派与运行可观测性。

[English](README.en.md) · [快速开始](docs/product/quick-start.md) · [架构](docs/product/architecture.md) · [四模式指南](docs/product/mode-guide.md)

基于 **AnyCode 0.9.0**。Context Engineering 与 Reliable Execution 是并列核心，Adaptive Delegation 是有界扩展。

## 快速开始

已有 Python 3.12 与 uv，在仓库根目录运行：

```sh
uv sync --locked --python 3.12 --extra app --extra mcp
uv run --no-sync atlas workbench
```

访问 <http://127.0.0.1:8000/workbench>。默认只读，无需 API Key、Docker 或私有证据目录。
首次安装可能需要网络；离线安装需要完整依赖缓存。

```sh
uv run --no-sync atlas workbench local --port 8001
```

本地运行使用确定性 Agent 和真实 stdio MCP 服务：读取、暂停审批、批准后一次写入、拒绝后零派发。
不调用真实 Provider 或 Sandbox。待审本地输入会在界面显示，请勿填入秘密或个人信息。
真实执行仍使用显式配置的 `atlas web` / `atlas run` 入口，详见 [启动与权限说明](docs/runtime-entrypoints.md)。

## 核心能力

- **Context Engineering**：显式 ContextBlock / ContextRef、任务范围选择、精确版本与摘要、独立授权与稳定渲染。
- **Agent Orchestration**：Static、Planned、Direct、Dynamic 四种组织方式，共用现有执行基础。
- **Reliable Execution**：scoped workers、共享预算、动作安全门、持久动作账本、Sandbox 绑定、审批暂停与可信继续。
- **Adaptive Delegation**：Main 提案、Router 准入、有界 Worker 波次与结构化交接。
- **Tool Governance / Human-in-the-loop**：发现不授予权限；批准不能覆盖 Host 拒绝；批准不等于执行完成。
- **Observability**：Trace、Context、Mode Guide 和工具审批视图，分别表达实际执行、内容交付及证据缺档。

## Workbench

Overview 选择真实归档或本地运行；Trace 支持节点、请求、工具、委派波次和首次可定位失败；
Context 独立展示 Requested → Host granted → Resolved → Rendered → SDK delivered。
Mode Guide 解释输入与实际入口，Tools & Approvals 显示绑定的动作与审批状态。
节点详情复用已有 Token、费用和耗时；没有独立 Token Analyzer。

![Dynamic 历史运行的实际 Worker 波次](docs/product/screenshots/dynamic-trace.png)

![本地 MCP 动作与人工审批](docs/product/screenshots/approval.png)

Historical Replay 与 Deterministic Execution 分列。Live Execution 只能由真实 Provider 执行记录支持；
缺少来源记录时显示 Unknown，不能仅凭配置宣称真实调用。Unknown 与 N/A 有不同含义。

## 四种 Runtime 模式

| 模式 | 任务分解 / 拓扑 | 适用场景 | 主要代价 |
|---|---|---|---|
| Static DAG | User / Host 提供固定图 | 已知、重复流程 | 人工规划投入 |
| Planned DAG | Planner → Host 校验 → 冻结 DAG | 执行前可以完成分解 | 额外规划调用与计划质量 |
| Main-driven Direct | 单 Main 原生循环 | 单 Agent 可以完成 | Main 独立维护状态 |
| Main-driven Dynamic | Main → Router → Worker waves | 执行中发现子任务 | 协调开销，可能不委派 |

执行依赖不等于正文传递，逻辑并行不等于观测到并发。没有普遍性能排名，人工规划成本未计入模型费用。

## 架构与责任

AnyCode 提供原生 Agent Loop、AgentRunner、DAG Scheduler、ToolRegistry / ToolExecutor 及原生状态设施。
AtlasRuntime 在这些基础上增加 Context Plane、可信授权、持久动作状态、审批交接和可观测性。
不重新实现上游循环或调度器，也不声称自研模型、MCP 协议或 Sandbox。
参阅 [架构图](docs/product/architecture.md)、[设计合同](docs/architecture-design-contract.md) 和 [责任归属](docs/anycode-delta.md)。

## 实际工程结果与限制

四模式均有重复真实成功路径。WP0 的 12 条定向诊断中 11 条 Oracle 通过，其中已知资料缺口组 9/10、正控 2/2。
Context 精确资料交付、Dynamic 多轮并行委派、Coding 单 Writer / 封存 / 独立验证都有具名证据。
这不等于一般任务成功率或 Context 净 Token / 费用收益已被证明。

原 114 条由跨版本批次分段覆盖；Final Core V1 / V2 均 STOPPED，同版本完整矩阵未完成。
本地 MCP 验收使用确定性 Main；尚未验证跨进程自动审批唤醒。
真实 GitHub Issue 只完成准备。详见 [实验成果与分母](docs/evaluation.md)、[限制](docs/limitations.md)。

## 文档与版本

- [安装与使用](docs/product/quick-start.md) · [运行入口](docs/runtime-entrypoints.md)
- [架构与 Context 设计](docs/architecture-design-contract.md) · [模式指南](docs/product/mode-guide.md)
- [产品测试 / 公共 CI](docs/product/ci-proposal.md) · [发布清单](docs/product/release-checklist.md)
- [阶段归档](docs/archive.md) · [文档索引](docs/README.md)

当前包版本 **0.2.0**，发行及导入名为 `atlasos`，CLI 为 `atlas`。[MIT License](LICENSE)。
本地主线准备不等于远端发布；已有旧版本标签保持原样。
