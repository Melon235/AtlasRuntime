# Context Engineering 设计基线

原 Owner 接受的六项原则与 Architecture Change Gate 保持。权威双核心与扩展见 [设计合同](architecture-design-contract.md)。
显式逻辑模型、任务选择、稳定渲染、可选 transform、Context-locality Placement、Context-aware Recovery 均保留。
历史设计演进和逐项 ADR 在 [完整开发归档](archive.md)，不作为当前产品默认启用证据。

## 六项设计原则


1. **Optimize Before Injection。** 先优化任务上下文的成员选择、组织、稳定序列化、严格去重和工具结果的首次注入。复用显式 Context Plane。
2. **Append-only by Default。** 已发送的历史按追加处理，优先保护可复用前缀。历史改写需要具名 ADR 和 Owner 批准，并在可关的实验路径记录触发。
3. **Separate Storage from Injection。** 保留原始内容与可验证引用，给模型发任务所需的预览或页。归档校验、访问控制和工具操作事实仍由受信任运行时负责。
4. **Task-scoped Context。** 根据当前任务、直接依赖和受信任授权选择内容。避免把无关任务或完整父级历史复制给 Agent。完整传递依赖、交接摘要和按需读取各有证据范围。
5. **Optimize Total Cost。** 联合衡量实报 input/output、绝对 cache hit/miss、按缓存加权的输入费用、端到端延迟、引用开销、正确性、交付和执行完整性。缓存由 Provider 管理，命中不承担正确性责任。
6. **Preserve Execution Semantics。** 注入内容的变化保持工具原始结果、请求/结果关联、Ownership、权限、Action Ledger、预算计量和验收合同。证据异常按冻结规则停止。


## 当前接入边界

Workflow 显式挂载任务选择与稳定渲染；Main 原生历史和普通 Coding 接线不同。
identity 是默认 transform；ContextPilot exact-duplicate 去重为可选能力。
placement 默认 bypass；Workflow 的显式恢复 API 不等于全部 Coding / Main 跨进程恢复。
Rolling-2、Ingress、历史批排序不是普通产品默认。不得把研究路径收益泛化为所有入口收益。

## Architecture Change Gate


1. 每次后续任务先读本页与[架构设计合同](architecture-design-contract.md)，核对实际入口、默认值、实验或版本冻结身份。
2. 以下变化进入 ADR：默认 Context Policy、任何历史改写、核心 Agent Loop、新多 Agent 编排、预算或安全语义、实验机制升级、冻结任务或评测规则。记录原设计解决不了的问题、至少一个保持现状的备选方案、收益与代价、受影响入口、所需验证证据与回退方式。
3. 新 ADR 标记 PROPOSED，保留现有执行语义与已冻结证据。Owner 明确批准后，在 ADR 记录授权来源与适用范围，再执行。实验授权和默认发布授权分别判断。
4. 实现后按实际入口和挂载记录核对真实挂载、实际触发和默认行为，按具名验收合同核对证据。出现不一致时记录落差，并按原冻结合同处置。
