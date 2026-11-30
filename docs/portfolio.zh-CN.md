# AtlasRuntime 工程求职展示

[English](portfolio.md) | 简体中文

## 30 秒介绍

我在 AnyCode 上构建 AtlasRuntime，让 Coding Agent 的执行更容易控制和检查。版本化 Context Plane 组织每项任务实际需要的输入。Host 决定是否委派，按共享预算进行准入，并在 OpenSandbox 中授权工具。用户通过 Workbench 观察实时运行、审查 Git 补丁并回放执行证据。确定性演示可复现 Direct Apply 和双 Worker Dynamic Reject。[产品演示](demo-guide.md)

## 两分钟 STAR

- **Situation。** Coding Agent 不断积累工具输出和上下文，并行 Worker 增加协调成本。权限、真实副作用与交付正确性都需要独立证据。
- **Task。** 在 AnyCode 上构建 Context Engineering 和 Reliable Execution 两项核心，增加 Adaptive Delegation 扩展与可检查的产品链路。
- **Action。** 实现版本化上下文、稳定渲染、工具渐进披露、受限产物交接、可信 Worker 身份、执行授权、共享资源结算与持久 Ledger。使用 Workbench 连接 SSE、补丁审查和只读回放。
- **Result。** 交付可离线复现的演示，并测量独立机制与端到端工作流的取舍。正式 Context 消融结果支持保留 Append-only 默认策略。[设计基线](design-baseline.md) · [评测合同](evaluation-contract.md)

## 五分钟现场演示

| 时间 | 内容 |
|---|---|
| 0:00–0:40 | 打开 Workbench，介绍 Direct、Dynamic、受信任的工作区选择和审查模式。 |
| 0:40–1:35 | 对照[架构图](assets/architecture.svg)，说明 ApplicationService、实际 Context Plane 接入差异与 AnyCode。 |
| 1:35–2:25 | 展示 Dynamic 准入、两个 Worker 和结构化交接，解释 Host 在何种路径选择 Direct。 |
| 2:25–3:15 | 展示 Direct 实际 diff 和 Apply 结果，核对 Git HEAD 和索引。 |
| 3:15–4:05 | 打开回放、资源页和 H4 请求日志，区分请求完成、执行完成与交付成功。 |
| 4:05–5:00 | 对照工具微基准、固定轨迹和实际 C0/C1/C2，解释两项实验机制默认关闭的依据。 |

## 六项技术讨论

| 主题 | 问题 → 设计与实现 → 证据和取舍 |
|---|---|
| 上下文与工具 | 异步完成顺序影响布局。用版本化引用、直接依赖选择和稳定渲染固定布局。搜索及分发使工具面微基准减少 46.2% Token，按需查找存在读取开销。 |
| 多 Agent | 拆分可能引入额外成本。Host 路由准入受限 Worker，经授权引用交付产物。实际演示验证两个 Worker 和 Main 集成。 |
| 执行治理 | 模型入参无法证明权限。可信身份、Ownership、策略与沙箱绑定保护调用，补丁经独立 Apply 后才进入工作树。 |
| 资源 | 并行请求竞争同一个预算。准入估计，报告用量用于结算，保留未知字段。估算误差影响成本预测精度。 |
| 可靠性 | 工具失败后可能无法确认副作用。持久身份与 Ledger 区分明确错误和未知影响，Replay、独立 Oracle 与显式 Workflow Recovery 各有证据边界。 |
| 产品 | 软件工程需要完整的交付流程。ApplicationService 连接 Web、CLI、SSE、补丁和回放。真实演示验证可丢弃 Git 工作区的 Apply 和 Reject。 |

## 简历表述

- 在 AnyCode 上构建 AtlasRuntime，设计版本化 Context Plane、任务级选择与确定性 Prompt 渲染，稳定异步任务的上下文布局。
- 实现原生工具及 MCP 的渐进披露，在可复现的 Schema 微基准中将工具面 Prompt Token 降低 46.2%。
- 实现 Host 控制的委派、OpenSandbox 受限执行、共享预算准入与结算、持久 Action Ledger。
- 交付支持 SSE、Git 快照绑定 Patch Review、Apply/Reject 和 Historical Replay 的 Workbench，在真实 OpenSandbox 验证 Direct Apply 与双 Worker Dynamic。
- 基于 12 个有效真实实验格和 382 次完成请求评估上下文策略，比较资源消耗、缓存、引用开销与独立验收交付。

[架构决策](architecture-decisions.md) · [机制清单](mechanism-registry.md) · [发布演示](demo-guide.md)
