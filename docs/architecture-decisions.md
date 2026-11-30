# AtlasRuntime Context Engineering ADR

**历史接受**表示[架构设计合同](architecture-design-contract.md)或相应历史 ADR 有明确接受记录。历史实现、历史决策文档和专项授权分别列证。某条机制的单独 Owner 产品默认授权缺少可核对记录时记为 **UNKNOWN**。本轮提出的后续决策保持 **PROPOSED**。

## ADR-CTX-01 · Structured Context Plane

- **Problem**　任务输出直接拼进字符串会丢失成员、版本和可恢复边界。
- **Decision**　用 `ContextBlock`、精确版本 `ContextRef` 和 Store 表示逻辑上下文，序列化留给 Renderer。AnyCode 的 checkpoint 继续承担执行状态。
- **Alternatives**　继续使用上游字符串拼接，或复制上游执行器。保留上游拼接作为具名基线，采用最小 Builder 挂载。
- **Rationale**　使依赖来源、恢复和渲染能分别验证。
- **Trade-offs**　需要维护投影和兼容性，挂载依赖 AnyCode 0.9.0 的任务提示构建 seam。
- **Applicable execution paths**　Workflow、显式启用的 Coding 和通用 Evaluation。Main-driven 普通产品和本专项均未传结构化任务 Builder。
- **Evidence**　`34ea504`，[Stage 2](stages/02-context-runtime-notes.md)与 [Final-4 接线复核](final-4-context-restoration-report.md)。
- **Default configuration**　Workflow 服务主动启用；通用配置与普通 Coding 为 `upstream_default`。
- **Limitations**　逻辑存储和 Workflow 恢复能力的适用性按入口分别确认。
- **Status**　历史接受，CORE。产品其他入口的默认推广为 PROPOSED。

## ADR-CTX-02 · Task-scoped Selection

- **Problem**　仅凭完成顺序拼接结果会扩大任务收到的上下文。
- **Decision**　选择当前任务块和经调用方投影提供的直接依赖，Tool/Handoff 继续使用受信任身份做权限检查。
- **Alternatives**　注入全历史、求传递依赖闭包、通过模型推断选择。保留有证据的直接依赖界限。
- **Rationale**　成员选择独立于渲染顺序，界限可通过任务图验证。
- **Trade-offs**　需要明确建模依赖，间接上下文需要公开合同支持的交接。
- **Applicable execution paths**　Workflow、显式启用的 Coding 和 Evaluation；Dynamic 的子任务仅收到分配内容，该路径有独立的交接实现。
- **Evidence**　[选择器](../src/atlasos/context/selectors.py)、[Stage 2](stages/02-context-runtime-notes.md)。
- **Default configuration**　Workflow 服务默认启用，其他具备 Builder 的入口显式选择。
- **Limitations**　直接依赖选择未覆盖通用语义检索或传递闭包。
- **Status**　历史接受，CORE。

## ADR-CTX-03 · Stable Deterministic Rendering

- **Problem**　相同逻辑依赖会因异步完成顺序生成不同提示字节。
- **Decision**　对选定块使用 kind 优先级、稳定任务 ID、版本和 block ID 排序，用固定分隔符渲染，分别记录 layout、prompt 和 prefix 指纹。
- **Alternatives**　按完成顺序渲染、启用跨请求去排序。保留 naive renderer 供对照。
- **Rationale**　稳定序列化便于比较、追踪和恢复。缓存收益需要 Provider 实报用量。
- **Trade-offs**　需要固定前缀字段、处理真实内容变化，并验证渲染升级的兼容性。
- **Applicable execution paths**　Workflow，以及显式配置 stable renderer 的 Coding 和 Evaluation。
- **Evidence**　[Stage 2 顺序反转测试](stages/02-context-runtime-notes.md)，[D5](design-decisions.md#d5-context-engineering-is-kept-its-benefit-claim-is-withdrawn)。
- **Default configuration**　Workflow 服务 `stable_deterministic`；通用配置 `upstream_default`。通用 Prompt Layout 为 `legacy`。
- **Limitations**　实际块内容可变化。静态系统提示和工具定义的摘要无法测量最长公共动态历史。
- **Status**　历史接受，CORE。

## ADR-CTX-04 · ContextPilot Dedup

- **Problem**　重复块可能进入同一个请求，增加注入体积。
- **Decision**　保留逐请求 `ContextTransform` 接口。可选 ContextPilot 官方 dedup 作为外部后端。
- **Alternatives**　默认 identity、重写算法、vendoring。默认使用 identity，后端按需显式安装和开启。
- **Rationale**　保留外部算法可追溯性，收益可以单独消融。
- **Trade-offs**　命中依赖可分块的重复数据。减少绝对命中量或提高 miss 会抵消字节缩减。
- **Applicable execution paths**　支持 Builder 的 Workflow、Coding、Evaluation，要求 `task_scoped` + `stable_deterministic` 和可导入的可选包。
- **Evidence**　[历史 ADR 0002](decisions/0002-contextpilot-as-external-backend.md)、[Stage 3](stages/03-contextpilot-notes.md)和 [D5](design-decisions.md#d5-context-engineering-is-kept-its-benefit-claim-is-withdrawn)。
- **Default configuration**　`identity`；旧 `contextpilot*` 兼容字段不构成启用记录。
- **Limitations**　Stage 3 的 9.52% cache-miss 降幅限于其暖缓存负载，D5 也记录过未触发和反向收益。
- **Status**　外部后端历史接受，OPTIMIZATION。Owner 默认启用授权 UNKNOWN。

## ADR-CTX-05 · Ingress Offloading

- **Problem**　一次大工具结果会被后续每轮请求重复携带。
- **Decision**　工具真实执行和行动记录后、首次注入前，保留原文，给模型提供有界预览与可分页引用。归档失败时保留原文，正式实验按既有证据门禁处理。
- **Alternatives**　全部内联、事后滚动改写、直接截断且无原文。普通默认继续内联。
- **Rationale**　独立调整首次注入，已发历史保持追加。
- **Trade-offs**　额外存储、读取请求和预览信息损失；引用回读可改变任务轨迹。
- **Applicable execution paths**　通用 Evaluation 显式启用，冻结 Direct 专项 C1/C2；普通产品未接线。
- **Evidence**　[G3-2](stage-g3-2-report.md)、[专项配置](stages/context-engineering-ablation.md)和[实报 Cache 分析](evaluation-contract.md#已完成专项的只读复算)。
- **Default configuration**　`off`；冻结候选为 `ingress_offload`，阈值 4,000 字符。
- **Limitations**　本次 C1 的四个有效配对均增加累计输入。效果随工具输出、预览和回读行为变化。
- **Status**　OPTIMIZATION。历史 D6 记录关闭，Owner 批准 C1/C2 的限定实验；产品默认推广未批准。

## ADR-CTX-06 · Content-addressed Archive

- **Problem**　压缩或卸载生成的占位符需要原文、证据绑定和读权限。
- **Decision**　HistoryStore 保存原始 UTF-8 内容和元数据。引用绑定 run/task/tool use 和内容摘要，读取校验身份、长度、SHA-256 和引用派生，并分页返回。
- **Alternatives**　仅保存摘要、路径型引用或共享全局缓存。保留作用域内的可验证引用。
- **Rationale**　原文可追溯，读取权限独立于模型产出的引用文本。
- **Trade-offs**　本地 I/O、保存成本、页读取产生的上下文和调用开销。
- **Applicable execution paths**　通用 Evaluation 的实验工具；冻结 Direct 实验共同工具面。动态交接另用 HandoffStore。
- **Evidence**　[HistoryStore 实现](../src/atlasos/history_compaction.py)、[G2b-1](stage-g2b1-report.md)与专项 172 项归档摘要复核。
- **Default configuration**　普通产品无该通用工具结果归档。Evaluation Reader 可为控制变量注册，存储随干预和实际触发而产生。
- **Limitations**　该存储的引用范围是同 run/task，长期跨任务状态有独立交接与恢复语义。
- **Status**　作为实验机制的 OPTIMIZATION 设施保留。独立的历史 Owner 产品默认授权 UNKNOWN。

## ADR-CTX-07 · Structured Handoff

- **Problem**　子任务和依赖任务的输出需要受控交付和按需取回。
- **Decision**　保留带预览、引用和受信任权限的结构化交接。静态 DAG 授权依赖关系中的消费者，Dynamic 授权对应的父级。
- **Alternatives**　复制完整会话、只传摘要、允许任意任务读取。按组合的任务关系授权读取原文。
- **Rationale**　限定逻辑上下文传递，同时保留审计和核验能力。
- **Trade-offs**　预览会省略内容，需要额外读取与独立的归档管理。
- **Applicable execution paths**　Evaluation 静态 DAG Dual Handoff 的 `handoff.read` 和 Main-driven Dynamic 的 `delegate.read`。Direct 无子任务工具。
- **Evidence**　G1 `7bd0965`、Stage M `5fdeaf4`、[静态交接](../src/atlasos/handoff.py)、[动态读取授权](../src/atlasos/delegation/handoff.py)。
- **Default configuration**　Evaluation Handoff 模式为 `legacy`。Dynamic 选中且 delegation enabled 时走结构化交接。
- **Limitations**　Evaluation 防止 `task_scoped` 与 `dual` 重复投影。逻辑传递量与 Provider KV 命中独立衡量。
- **Status**　架构合同保留的 CORE 能力。逐入口历史 Owner 默认批准记录未另行找到。

## ADR-CTX-08 · Rolling-2 Experimental Policy

- **Problem**　旧工具结果长期占用上下文，可能导致资源准入压力。
- **Decision**　仅在现有实验路径使用可恢复 Rolling-2。保存最近两轮，较旧结果在超过 800 字符且能缩短时归档并替换占位符。快照和预算看到处理后的请求。
- **Alternatives**　Append-only、首次注入卸载、一次性水位重写。默认采用 Append-only，水位策略为 PROPOSED。
- **Rationale**　验证历史改写的工程可行性与总成本代价。
- **Trade-offs**　已发送前缀可能变化，cache miss、引用次数和任务失败可能增加。
- **Applicable execution paths**　通用 Evaluation 显式 `rolling_2`、冻结专项 C2。普通 Workflow/Coding/Main-driven 产品无该 Hook。
- **Evidence**　[G2b-1](stage-g2b1-report.md)、[D6](design-decisions.md#d6-history-compaction-and-ingress-offload-are-off-by-default)和[正式专项复算](evaluation-contract.md#已完成专项的只读复算)。
- **Default configuration**　`off`。冻结 C2 保持可重现。
- **Limitations**　本次 C2 0/4 交付，事件相邻缓存数据存在轨迹混杂。
- **Status**　EXPERIMENTAL。Owner 只批准冻结专项范围。

## ADR-CTX-09 · ContextPilot Batch Reorder Experimental Policy

- **Problem**　跨请求顺序影响前缀复用研究，同时可能改变并发和延迟。
- **Decision**　保留批排序的实验定位和历史证据。该算法作用在请求集合，任务调度和当前单请求 Context Transform 保持各自职责。
- **Alternatives**　集成进 Agent 热路径、改成单请求块排序、维持批实验。历史 Stage 3 选择最后一项。
- **Rationale**　将批排序 CPU 成本、调度干扰和缓存结果分别验证。
- **Trade-offs**　需要批量收集请求；历史 CPU 探针测得小批次约 1.1 秒，大样本超时。
- **Applicable execution paths**　历史离线 CPU 实验；当前无执行入口。
- **Evidence**　[Stage 3 验证](stages/03-contextpilot-verification-notes.md)，`3d90bfc` 隔离到旧实验模块，`c8c1b7e` 移除适配器和探针。
- **Default configuration**　未接线。兼容字段的默认值和遗留 docstring 不构成接线证据。
- **Limitations**　未进行在线推理收益验证，尝试恢复需要独立评审。
- **Status**　EXPERIMENTAL，历史实现保留在 Git。Owner 产品默认批准 UNKNOWN。

## ADR-CTX-10 · Context-locality Placement

- **Problem**　合法分配中存在多余的依赖交接。
- **Decision**　编译 Workflow 前进行确定性预分配。能力为硬约束，局部性只影响合法 Worker 之间的选择。
- **Alternatives**　`bypass`、静态分配、`capability_only` 或动态调度。保留已有选项和上游调度职责。
- **Rationale**　减少逻辑依赖交接，保留可解释的分配记录。
- **Trade-offs**　计划状态是假设，不观察运行时成功，也不控制物理 KV 缓存。
- **Applicable execution paths**　`AtlasRuntime.run` 的 Workflow 库路径。普通 Coding、Main-driven、通用 Evaluation 未接入。
- **Evidence**　[Stage 4](stages/04-placement-notes.md) 的局部性对照减少逻辑 handoff refs 66.7%，[闭环路线](final-closure-roadmap.md)保留原 V1 实现并暂停 Slot 接入。
- **Default configuration**　`placement.policy=bypass`。显式选择 `context_locality` 才执行局部性预分配。
- **Limitations**　待执行任务状态为模拟，交接数量只衡量逻辑交接。独立 Placement Slot 分支保留。
- **Status**　历史接受，CORE。

## ADR-CTX-11 · Context-aware Recovery

- **Problem**　继续 Workflow 时需要恢复已验证的依赖输出和 Context 布局。
- **Decision**　使用 AnyCode checkpoint。Atlas 验证 Workflow、有效配置和分配身份，从已完成任务的输出恢复 ContextStore，再交给上游恢复循环。
- **Alternatives**　从零开始、重放整个会话、另建执行器。采用现有上游 checkpoint 与 Atlas sidecar。
- **Rationale**　执行状态和逻辑 Context 有独立的验证责任。
- **Trade-offs**　需要保留兼容的任务定义和 checkpoint。未持久化完成的任务仍可能重新执行。
- **Applicable execution paths**　显式调用 Workflow 库 API `AtlasRuntime.resume`。Coding 和 Main-driven 的进程崩溃恢复不在此保证范围内。
- **Evidence**　[Stage 5](stages/05-recovery-notes.md)、[上游恢复验证](stages/05-recovery-verification-notes.md)、[重建实现](../src/atlasos/durability/context_rebuild.py)。
- **Default configuration**　Workflow Engine 配置 AnyCode checkpoint。恢复由调用方显式发起，普通 Coding 和 Main-driven 不自动恢复。
- **Limitations**　Workflow 恢复、受信任的操作员 reattach 和只读 Replay 是独立能力。运行中的不确定副作用依原 ledger 规则处置。
- **Status**　历史接受，CORE。

## ADR-CTX-12 · Context Observability

- **Problem**　声明配置、实际挂载、Provider 用量和结果可能不同。
- **Decision**　按入口记录解析后的 Context 证据、稳定前缀与布局指纹、请求级用量和覆盖，以及归档/引用和操作关联。
- **Alternatives**　只记录提示大小、保留完整明文请求，或复用现有的摘要和日志。继续使用现有证据生产者。
- **Rationale**　为两个核心提供可核对的运行证据，同时保护提示正文。
- **Trade-offs**　不同路径的字段覆盖不同，摘要只能证明所覆盖的输入范围。
- **Applicable execution paths**　Workflow、Coding/Evaluation 和 Main-driven 各保留本入口证据。专项显式启用 mapped request size/digest。
- **Evidence**　[指纹](../src/atlasos/metrics/fingerprint.py)、[轨迹](../src/atlasos/trajectory/context.py)、[请求日志](../src/atlasos/metrics/requests.py)与[专项实报覆盖](evaluation-contract.md#已完成专项的只读复算)。
- **Default configuration**　Main-driven 使用请求日志；Workflow/Builder 报告对应上下文证据；专项映射计量随实验配置开启。
- **Limitations**　Provider 未报告的字段标为 UNKNOWN，稳定前缀摘要不提供动态共享前缀长度。
- **Status**　独立的共用基础设施，CORE 支撑项。原六项设计能力地位不变。

## 本轮提出的后续决议

**PROPOSED · 产品 Context Plane 接线对齐。** 问题与适用入口见[差异清单](design-baseline.md#design-drift-清单与最小建议)。备选方案是保持各入口默认，或只在一个具名入口复用现成 Builder。后者的收益是可验证的任务选取和稳定渲染，代价是提示字节兼容和重新验证。默认变更须提供实际挂载、授权隔离、同任务正确性和实报成本证据，等待 Owner 审查。

**PROPOSED · 只读研究 Watermark 与 Adaptive Cache-aware Compaction。** 原设计处理注入前冗余，持续长会话的压力仍可成为研究问题。备选方案包括维持 Append-only 或评估更低频的压力触发重写。立项前先说明阈值与观测信号、缓存代价、是否影响恢复，并设计带 Oracle 的独立对照。当前无实现或产品默认。
