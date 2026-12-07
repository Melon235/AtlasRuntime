# 上游与 AtlasRuntime 的责任

AtlasRuntime 基于 **AnyCode 0.9.0**，保留 `atlasos` / `atlas` / `ATLASOS_*` 兼容标识。

| 范围 | AnyCode | AtlasRuntime |
|---|---|---|
| 执行 | AgentRunner、Agent Loop、Task Queue、DAG Scheduler、Worker waves、AgentPool | Scoped workers、可信身份、共享预算、受控入口 |
| 工具 | ToolRegistry、ToolExecutor、原生 MCP / Provider 基础 | 发现与授权分离、Host 绑定、ActionSafetyGate、持久动作账本 |
| 状态 | Checkpoint、native resume、idempotency、原生 HITL / transcript | Context-aware recovery、Sandbox 连续性、审批绑定、durable suspension、可信继续 |
| 上下文 | 原生模型消息和历史 | ContextBlock / Ref / Store、任务选择、稳定渲染、可选 transform / placement、结构化交接 |
| 产品 | 上游执行基础复用 | Workbench API / SSE 投影、Trace、Context Inspector、Mode Guide、只读 Replay |

OpenSandbox、MCP SDK、模型 Provider、ContextPilot 等保留其原作者和许可。它们由锁定依赖安装，不是 AtlasRuntime 自研基础设施。
第三方来源见 [THIRD_PARTY](../THIRD_PARTY.md)。项目自身采用 [MIT](../LICENSE)。上游每个分发包的许可随其分发保留，不用本项目许可取代。
优先 adapter → subclass → minimal patch，不复制或重写上游已有执行机制。
详细逐阶段 delta 保存在 [完整开发归档](archive.md)，不是当前用户安装依赖。
