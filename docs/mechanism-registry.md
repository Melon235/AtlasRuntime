# AtlasRuntime Context Engineering 机制登记表

核对基线为 `38e7db5e6f491de70465664aa1f9638003ce5580`。Architecture status 说明设计位置。当前默认与接线状态分别从具体入口核对。目标默认描述待 Owner 审查的架构意图。

## 执行路径矩阵

| 执行路径 | Context 成员与渲染 | 去重 | 交接 | 首次卸载与历史改写 |
|---|---|---|---|---|
| ApplicationService Workflow | 默认 `task_scoped` + `stable_deterministic`。服务显式覆盖通用 Context 配置。 | 默认 `identity` | Workflow 依赖输出经显式 Context Plane 渲染。 | 两者未接线 |
| ApplicationService Coding / 单任务 Coding 组合 | 普通应用服务不传覆盖配置，走 `upstream_default`。Coding 组合可显式配置 `task_scoped`，只接 `legacy` layout。 | 在支持的 stable Builder 路径显式开启 | 单任务，无 DAG 交接 | 两者未接线 |
| Main-driven Direct / Dynamic 产品 | 应用服务配置 `upstream_default`，`run_goal` 未给引擎传 `prompt_builder`。 | 未接线 | Dynamic 启用委派后使用子任务预览及 `delegate.read`。Direct 不注册委派工具。 | 未设置 `context_experiment`，无 `history_read` |
| 直接构造 `AtlasRuntime` 的库路径 | 通用 `AtlasConfig()` 默认 upstream + upstream。调用方配置可启用显式 Builder。 | stable Builder 可显式开启 | 由 Workflow 投影依赖 | 两者无默认接线 |
| 通用 Evaluation | 通用默认上游提示及 legacy handoff，可显式载入 Final-4 类 Context 配置。 | stable Builder 可显式开启 | `handoff_mode=dual` 可开启静态交接，遇 `task_scoped` 时拒绝组合。 | `compaction_mode=off`、`tool_result_mode=off`。可独立启用，Reader 可作为共同工具注册。 |
| 冻结 Context 专项 | Main-driven Direct，复用同一产品循环和实验工具面，无 Worker。 | 未接线 | 无父子或 DAG 环节 | C0 off/off，C1 ingress/off，C2 ingress/rolling。原计划和正式结果保留。 |

执行路径对照以 [ApplicationService](../src/atlasos/app/service.py)、[Coding](../src/atlasos/app/coding.py)、[Main-driven](../src/atlasos/app/main_driven.py)、[库入口](../src/atlasos/runtime.py)、[Evaluation Runner](../experiments/evaluation/runner.py)和[专项接线](../experiments/stage_f/context_ablation.py)为准。旧版[入口矩阵](runtime-entrypoints.md)在表后另述 Main-driven，不能单用原三列推断最新专项。

低层 `HistoryCompactionRuntime.create()` 的默认参数为 Rolling-2，`ToolResultIngressRuntime.create()` 的默认参数为 ingress。上表记录入口实参。通用 Evaluation 和专项组合显式传模式，普通产品没有构造这些实验选项。

## 逐项登记

| Mechanism | Source files | 实现状态与执行路径 | 当前默认 | 目标默认与启用条件 | Evidence | 已知限制 | Architecture status |
|---|---|---|---|---|---|---|---|
| Structured Context Plane | [models.py](../src/atlasos/context/models.py)、[store.py](../src/atlasos/context/store.py)、[task_prompt.py](../src/atlasos/context/task_prompt.py) | 已实现。Workflow 活跃，Coding 和 Evaluation 可选择。Main-driven 无 Builder。 | Workflow 开，其余通常由配置决定，Main-driven 无接线。 | 保留为核心。普通产品其他入口的默认接线需批准。 | [Stage 2](stages/02-context-runtime-notes.md)、[Final-4](final-4-context-restoration-report.md) | 内存投影配合上游执行状态；恢复和适配范围按入口验证。 | CORE |
| Task-scoped Selection | [selectors.py](../src/atlasos/context/selectors.py)、[task_prompt.py](../src/atlasos/context/task_prompt.py) | 已实现，与显式 Builder 一起工作。 | Workflow 开；其他可配置入口选择 `task_scoped`。 | 使用直接依赖的当前任务选取，其他入口默认变更经 ADR。 | `34ea504`、[Stage 2](stages/02-context-runtime-notes.md) | 当前支持直接依赖，跨任务读取仍由权限层负责。 | CORE |
| Stable Deterministic Rendering | [renderer.py](../src/atlasos/context/renderer.py)、[fingerprints.py](../src/atlasos/context/fingerprints.py)、[config.py](../src/atlasos/config.py) | 已实现，经 Builder 与 Engine 挂载。 | Workflow stable，其余通用渲染为 upstream。 | 显式 Context Plane 使用稳定序列化，保留 naive 对照。 | [Stage 2](stages/02-context-runtime-notes.md)、[D5](design-decisions.md#d5-context-engineering-is-kept-its-benefit-claim-is-withdrawn) | 固定的块排序不会固定真实输出内容；Provider 缓存保持独立。 | CORE |
| ContextPilot Dedup | [transform.py](../src/atlasos/context/transform.py)、[config.py](../src/atlasos/config.py) | 已实现；Workflow、Coding、Evaluation 的 stable Builder 可用。 | `identity` | 默认 identity；显式选 `contextpilot_dedup` 并满足可选包与渲染组合。 | [ADR 0002](decisions/0002-contextpilot-as-external-backend.md)、[Stage 3](stages/03-contextpilot-notes.md) | 重复负载依赖强，某些运行零触发，可能影响 cache miss 和延迟。 | OPTIMIZATION |
| Context-locality Placement | [planner.py](../src/atlasos/placement/planner.py)、[policies.py](../src/atlasos/placement/policies.py)、[runtime.py](../src/atlasos/runtime.py) | Workflow 编译前可执行确定性预分配；Coding、Main-driven、通用 Evaluation 未接入。 | `bypass` | 显式 `context_locality`，依赖本地性只用于合法候选分配。 | [Stage 4](stages/04-placement-notes.md)、[闭环路线](final-closure-roadmap.md) | 当前实现不观察实时任务完成。独立 Slot 分支保留，逻辑交接不代表网络或 KV 收益。 | CORE |
| Context-aware Recovery | [runtime.py](../src/atlasos/runtime.py)、[manifest.py](../src/atlasos/durability/manifest.py)、[context_rebuild.py](../src/atlasos/durability/context_rebuild.py) | Workflow checkpoint 与显式 `AtlasRuntime.resume` 已接线。普通 Coding/Main-driven 缺同等崩溃恢复接线。 | Workflow Engine 启用 checkpoint；显式恢复。 | 保留兼容性与 Context 重建门禁，调用方须提供可用的 checkpoint 和兼容 Workflow。 | [Stage 5](stages/05-recovery-notes.md)、[Checkpoint 验证](stages/05-recovery-verification-notes.md) | 恢复只读取持久化完成输出；in-flight 任务可重执行，副作用仍遵循受信任处置。 | CORE |
| Ingress Offloading | [tool_result_offload.py](../src/atlasos/tool_result_offload.py)、[dispatch.py](../src/atlasos/tools/dispatch.py) | 已实现；通用 Evaluation 与 Direct 专项 C1/C2 接线。 | 关闭。 | 保持关闭；通过可信实验配置选 `ingress_offload`，既有触发阈值 4,000 字符。 | [G3-2](stage-g3-2-report.md)、[专项](evaluation-contract.md#已完成专项的只读复算) | 只处理符合条件的字符串，归档需成功，回读可能增加调用和成本。 | OPTIMIZATION |
| Content-addressed Tool Result Archive / Reader | [history_compaction.py](../src/atlasos/history_compaction.py)、[tools/registry.py](../src/atlasos/tools/registry.py) | 已实现；Evaluation 与专项工具面可用。专项 provider 名 `history_read`，逻辑名 `history.read`。 | 普通产品无此通道；专项 C0 也注册 Reader 作为共同工具。 | 随受信任机制启用，同 run/task 授权，分页上限 4,000 字符。 | [G2b-1](stage-g2b1-report.md)、专项 172 项 SHA-256 验证 | 本地存储，不跨 run 或无授权任务。Reader 注册与发生归档分别记录。 | OPTIMIZATION |
| Structured Handoff | [handoff.py](../src/atlasos/handoff.py)、[delegation/handoff.py](../src/atlasos/delegation/handoff.py)、[main_driven.py](../src/atlasos/app/main_driven.py) | 已实现。静态 Evaluation dual 模式与 Main-driven Dynamic 两套访问绑定。 | Evaluation `legacy`；Dynamic 启用委派时结构化交接。 | 在适用协作路径保留，并授权合法消费者或父级。 | `7bd0965`、`5fdeaf4`、[架构说明](architecture.md) | 静态 Dual 与 Task-scoped 会重复投影，现有门禁拒绝组合。逻辑交接不等同物理缓存。 | CORE |
| Rolling-2 | [history_compaction.py](../src/atlasos/history_compaction.py)、[anycode_engine.py](../src/atlasos/integrations/anycode_engine.py) | 已实现；Evaluation 显式可选、专项 C2 生效。 | `off`。 | 普通入口关闭；显式冻结 `rolling_2`，保留两轮，旧工具结果阈值 800 字符。 | [D6](design-decisions.md#d6-history-compaction-and-ingress-offload-are-off-by-default)、[G2b-1](stage-g2b1-report.md)、[专项](evaluation-contract.md#已完成专项的只读复算) | 会改写已发送历史。当前实测 miss 增加，且无共同交付样本支持升级默认。 | EXPERIMENTAL |
| ContextPilot Batch Reorder | 历史 `3d90bfc:src/atlasos/experimental/batch.py`，`c8c1b7e` 删除该实现与探针 | 仅历史实验实现，当前 checkout 无模块或运行入口。 | 未接线。 | 不恢复默认；独立批准后才考虑可复现的批研究。 | [Stage 3 CPU 评估](stages/03-contextpilot-verification-notes.md) | 无在线模型收益验证，CPU 探针显示显著开销。 | EXPERIMENTAL |
| Legacy ContextPilot switches | [config.py](../src/atlasos/config.py)、[runtime.py](../src/atlasos/runtime.py) | 兼容字段可解析；库的旧 enabled 路径显式拒绝并提示迁移。 | `contextpilot_enabled=False`；内部历史字段有布尔默认值。 | 以 `context.transform.name` 和实际挂载为准。 | [Stage 3](stages/03-contextpilot-notes.md)、当前配置校验 | 字段出现不代表功能执行；不得用它判断批排序状态。 | DEPRECATED |
| Watermark Compaction | 无现役模块；[G2b-1 研究建议](stage-g2b1-report.md) | 研究方向。 | 无。 | 在独立 ADR 定义水位和触发，再由 Owner 决定是否研究。 | G2b-1 讨论一次性压力触发 | 缺少独立的缓存、恢复、正确性证据。 | PROPOSED |
| Adaptive Cache-aware Compaction | 无现役模块；[评测合同](evaluation-contract.md)记录需要的信号 | 研究方向。 | 无。 | 先证明有可用、可靠的历史缓存证据，待审批。 | 专项的实报 cache split 和缺失的动态前缀证据 | 本地不能控制 Provider KV Cache；未知前缀长度不能代作控制信号。 | PROPOSED |

### 共用基础设施

| Mechanism | Source files | 实现状态与执行路径 | 当前默认 | 目标默认与启用条件 | Evidence | 已知限制 | Architecture status |
|---|---|---|---|---|---|---|---|
| Context Observability | [fingerprint.py](../src/atlasos/metrics/fingerprint.py)、[requests.py](../src/atlasos/metrics/requests.py)、[trajectory/context.py](../src/atlasos/trajectory/context.py)、[deepseek.py](../src/atlasos/integrations/deepseek.py) | 已实现。Workflow/Builder 与 Evaluation 保留 Context 投影证据；Main-driven 有请求日志；专项增加实际映射体积和指纹。 | 各入口保留其原生证据；映射计量随实验启用。 | 保留有效配置、实际触发、真实用量及缺失标记。 | [Stage 2](stages/02-context-runtime-notes.md)、[12 格 Cache 数据](evaluation-contract.md#已完成专项的只读复算) | 部分入口没有全部指标。哈希不揭示最长公共动态前缀。 | CORE 支撑基础设施 |
