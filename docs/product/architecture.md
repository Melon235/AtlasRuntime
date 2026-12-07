# 产品结构与责任 / Product architecture and ownership

AtlasRuntime — Context-aware and Reliable Agent Runtime，基于 **AnyCode 0.9.0**。
Context Engineering 与 Reliable Execution 是并列核心；Adaptive Delegation 是扩展。
权威架构仍为 [设计合同](../architecture-design-contract.md)，本页是产品导航，不替代合同。

```mermaid
flowchart TB
  UI[Workbench: Overview · Trace · Context · Mode Guide · Tools & Approvals]
  API[Existing loopback API + SSE + read-only projections]
  UI --> API
  API --> Journal[Run Journal / Replay index]
  API --> Approval[M6 Approval + ExecutionSuspension]
  API --> Entry[Existing four-mode entry points]
  Entry --> Native[AnyCode AgentRunner · DAG scheduler · Worker waves]
  Native --> Context[Atlas Context Store → Resolver → Renderer]
  Native --> Safety[Atlas M3 ActionSafetyGate → M4 Action Ledger]
  Approval --> Safety
  Safety --> Tools[AnyCode ToolRegistry / ToolExecutor + Atlas adapters]
  Tools --> MCP[Host-configured MCP]
  Tools --> Sandbox[Governed Coding / Sandbox binding]
  Context --> Journal
  Safety --> Journal
```

| Responsibility | AnyCode 0.9.0 | AtlasRuntime |
|---|---|---|
| Execution | Agent loop, scheduler, native worker waves | Scoped workers, shared budget, governed entry points |
| Context | Native messages/transcript | Explicit blocks/refs, exact selection, authorization, deterministic rendering |
| Tools | Registry, executor, MCP bridge | Host bindings, discovery grants, M3 gate, durable M4 actions |
| Human review | Native HITL foundation | M6 bound decisions, durable suspension, trusted continuation |
| Product | Upstream infrastructure reused | Workbench, safe projections, read-only Replay, three analysis/guide views |

第三方归属详见 [AnyCode delta](../anycode-delta.md)。OpenSandbox/MCP/Provider 属于第三方基础设施，
AtlasRuntime 不声称自研 Sandbox、模型或 MCP 协议。

产品接线位于展示、可信本地输入投影、CLI 组合与发行边界：不改 Agent Loop、Scheduler、
Context Policy 或 Prompt。安全摘要读取暂停动作并核对 input/action digest，不能授权或执行动作。
批准后的重新校验与派发继续由原 M6/M3/M4 完成；没有第二套账本或事件总线。

未来产品可以复用 `/api/workbench/v1/observe/runs`、精确节点详情、原 `/stream`、
`/mcp` 能力查询和绑定审批接口。页面不能配置任意 MCP 地址、命令或更改权限。
