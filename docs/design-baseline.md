# AtlasRuntime Context Engineering 设计基线

Owner 已接受 `8b54aba538ed57571af671d8fbf6c3098efc9d92` 的六项原则和 Architecture Change Gate。既有项目定位、双核心和审批权威见[架构设计合同](architecture-design-contract.md)。该合同的六项 Context Engineering 核心能力完整保留：显式逻辑模型、任务范围选择、确定性渲染、可选变换、Context-locality Placement、Context-aware Recovery。Context Observability 作为共用基础设施单独登记。

## 原始设计与现状

| 主题 | 原始设计及时间线 | 当前事实（执行基线 `38e7db5`） |
|---|---|---|
| **A 原始 Context Plane** | Stage 2 `34ea504` 定义 `ContextBlock`、精确版本的 `ContextRef`、逻辑 Store，以及相互独立的 Task-scoped Selection 和 Stable Rendering。AnyCode 继续负责运行循环、调度和 checkpoint。 | 组件仍在。ApplicationService Workflow 默认走 `task_scoped` + `stable_deterministic`。普通 Coding 组合有配置入口。Main-driven 目标路径使用上游任务提示构建。 |
| **A/B 去重与排序** | Stage 3 `ccbfa71` 首次接入 ContextPilot。`3d90bfc` 将逐请求去重与跨请求批排序分开。历史 ADR 0002 接受外部算法后端，后续设计合同保留可选的 exact-duplicate 去重。 | 当前默认 `identity`。去重仍可在支持的 Builder 路径显式选择。历史批排序适配器随 `c8c1b7e` 从当前源码移除，设计地位继续为实验。 |
| **A Context-locality Placement** | Stage 4 在编译 Workflow 前进行受能力约束的确定性预分配，使用逻辑依赖交接作为指标。 | Workflow 库路径可选，默认 `bypass`。Main-driven 与 Coding 未接入。独立 Placement Slot 研究分支保留。 |
| **A Context-aware Recovery** | Stage 5 以 AnyCode checkpoint 为执行事实，Atlas 校验会话身份和兼容性，再从已完成任务恢复逻辑上下文。 | Workflow 库路径提供显式恢复 API，普通 Coding 与 Main-driven 未提供同等进程崩溃后恢复。 |
| **B 结构化交接** | Stage G1 `7bd0965` 保留结果原文，交付类数据以预览和引用传递。Stage M `5fdeaf4` 为父子任务建立 Main-driven 专用交接。项目合同保留 Structured Handoff 能力。 | Evaluation 的静态 DAG Dual Handoff 和 Main-driven Dynamic 的父子交接是两条组合路径。父级读取子任务结果和读取普通历史结果使用各自的授权检查。 |
| **C 历史改写** | G2b-1 后加入 Rolling-2，通过归档和占位符改写旧工具结果。后来的 D6 明记默认关闭。 | 通用 Evaluation 可显式启用。Owner 授权的专项只让 C2 启用。批准范围是冻结实验，默认产品推广的历史批准为 UNKNOWN。 |
| **D 注入前卸载** | G3-2 将大结果的归档放在 ToolResult 第一次进入模型之前。D6 记录默认关闭。 | Ingress 已实现，在 Evaluation 和 C1/C2 生效。普通产品入口未接入，正式默认启用待 Owner 决定。 |
| **E 研究方向** | G2b-1 提及预算压力触发的单次改写候选。 | Watermark Compaction 与 Adaptive Cache-aware Compaction 以 PROPOSED 保留，本轮不开发。既有预算拒绝是资源治理。 |

可核对的历史以 [Stage 2 记录](stages/02-context-runtime-notes.md)、[Stage 3 记录](stages/03-contextpilot-notes.md)、[G2b-1 报告](stage-g2b1-report.md)、[G3-2 报告](stage-g3-2-report.md)和[历史设计决策 D5/D6](design-decisions.md)为准。逐项 Owner 批准的证据和默认值见 [ADR](architecture-decisions.md) 与[机制登记表](mechanism-registry.md)。

## 六项设计原则

1. **Optimize Before Injection。** 先优化任务上下文的成员选择、组织、稳定序列化、严格去重和工具结果的首次注入。复用显式 Context Plane。
2. **Append-only by Default。** 已发送的历史按追加处理，优先保护可复用前缀。历史改写需要具名 ADR 和 Owner 批准，并在可关的实验路径记录触发。
3. **Separate Storage from Injection。** 保留原始内容与可验证引用，给模型发任务所需的预览或页。归档校验、访问控制和工具操作事实仍由受信任运行时负责。
4. **Task-scoped Context。** 根据当前任务、直接依赖和受信任授权选择内容。避免把无关任务或完整父级历史复制给 Agent。完整传递依赖、交接摘要和按需读取各有证据范围。
5. **Optimize Total Cost。** 联合衡量实报 input/output、绝对 cache hit/miss、按缓存加权的输入费用、端到端延迟、引用开销、正确性、交付和执行完整性。缓存由 Provider 管理，命中不承担正确性责任。
6. **Preserve Execution Semantics。** 注入内容的变化保持工具原始结果、请求/结果关联、Ownership、权限、Action Ledger、预算计量和验收合同。证据异常按冻结规则停止。

## Design Drift 清单与最小建议

| 漂移或落差 | 源码核对 | 最小建议，等待 Owner 审查 |
|---|---|---|
| 把历史改写当作 Context Engineering 主线 | Stage 2 先建立选取和渲染。Rolling-2 来自 G2b-1，产品默认无此 Hook。 | Release 以 Context Plane 为主线，Rolling-2 作为可恢复的实验机制描述。 |
| 将 Workflow 能力泛化为普通产品默认 | Workflow 显式选择稳定 Builder，但 Main-driven 构造引擎时未传 `prompt_builder`，普通 Coding 服务也未传开启 Builder 的配置。 | 如 Owner 认定产品应统一默认，先提出仅针对具名入口的 ADR。评估将现有 Builder 接入 Main-driven 或通过既有配置显式选择 Coding Builder，验证实际挂载及字节、验收兼容。 |
| 将实验工具面等同于产品 | C0/C1/C2 共用 `history_read` 工具定义。普通 Main-driven 产品不创建该归档读取通道。 | Release 文档按入口列能力，C0 标明为共同工具面的 Append-only 实验基线。 |
| 将配置字段或遗留注释视为运行行为 | `ContextConfig.contextpilot.reorder=True` 属于兼容字段，旧实验批排序模块已移除。 | 新文档使用明确的 transform/default 状态。遗留注释或兼容字段的清理单独审查。 |
| 用 manifest 声明替代已解析配置 | Final-4 旧 Pilot 宣称 `task_scoped`，实际载入的配置解析为 `upstream_default`。后续纠正的实验有独立身份和证据。 | 审查同时记录声明、运行时实际挂载和机制触发，保留两版历史。[Final-4 接线复核](final-4-context-restoration-report.md) |
| 用单一指标代替可交付价值 | C2 实报输入和总费用较低，输入侧费用更高且 0/4 交付。固定轨迹字节与真实 tokens 使用不同单位和证据。 | 保留三组和所有失败，按[评测合同](evaluation-contract.md)报告缓存、正确性、账本和引用开销。 |

Workflow 已体现目标设计，普通 Coding 和 Main-driven 存在接线路径差异。当前产品默认满足 Append-only 历史要求。Ingress 默认保持关闭属于有记录的取舍，产品升级需 Owner 明确决策。

## Architecture Change Gate

1. 每次后续任务先读本页与[架构设计合同](architecture-design-contract.md)，核对实际入口、默认值、实验或版本冻结身份。
2. 以下变化进入 ADR：默认 Context Policy、任何历史改写、核心 Agent Loop、新多 Agent 编排、预算或安全语义、实验机制升级、冻结任务或评测规则。记录原设计解决不了的问题、至少一个保持现状的备选方案、收益与代价、受影响入口、所需验证证据与回退方式。
3. 新 ADR 标记 PROPOSED，保留现有执行语义与已冻结证据。Owner 明确批准后，在 ADR 记录授权来源与适用范围，再执行。实验授权和默认发布授权分别判断。
4. 实现后按[机制登记表](mechanism-registry.md)核对真实挂载、实际触发和默认行为，按[评测合同](evaluation-contract.md)核对证据。出现不一致时记录落差，并按原冻结合同处置。

## Release 建议

保留已验收产品行为和实验入口，发布材料按执行路径陈述能力与边界。展示 Workflow 的结构化选择和确定性渲染、Dynamic 的受信任交接，以及归档校验和安全执行。把 12 格的正负结果作为研究证据发布。Ingress 保持显式候选，Rolling-2 和批排序继续留在实验或历史研究范围。下一步由 Owner 审查架构定位及是否另行批准接线差异。
