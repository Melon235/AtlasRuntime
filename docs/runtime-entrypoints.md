# 实际运行入口

| 入口 | 实际路径 / 配置 | 副作用与边界 |
|---|---|---|
| `atlas workbench` | `cli.workbench` → `create_app`，deterministic、read_only、sandbox disabled | Loopback，只读历史投影，无真实 Provider / Sandbox |
| `atlas workbench local` | 同一应用，启用 `local-tools` Host profile | 确定性 Agent，真实本地 stdio MCP；写操作需绑定审批 |
| `atlas mcp-check FILE` | 校验宿主声明，通过 HTTPS 初始化并发现获准工具 | 会联系目标并在配置时发送认证信息，工具调用次数为零 |
| `atlas web --provider deterministic --remote-mcp FILE` | 在本机 Workbench 启用[远程 MCP](remote-mcp.md) | 只连宿主指定的 HTTPS 端点，写操作逐次审批 |
| Python 宿主 `run_remote_plan(...)` | [按节点授权](remote-mcp.md#分配给-plandag-节点)，复用 PlanningRun、AnyCode 和交付检查 | 显式启用的只读 PlanDAG，无工作区权限，汇总节点没有工具 |
| `atlas web` | 既有应用服务与 Workbench；显式 Host profiles / fixture | 默认 Provider deepseek、Sandbox enabled；使用前配置权限与服务，不用于无凭据快速开始 |
| `atlas run ... --mode workflow` | ApplicationService → 固定研究 / 评审 AtlasWorkflow | 内置 Static DAG，不是任意 DAG 文件 CLI |
| `atlas run ... --mode main_direct` | `main_driven.run_goal` → 单 Main | 不创建委派工具；需已授权工作区 / Provider |
| `atlas run ... --mode main_dynamic` | 同一 Main 路径 → DelegationRouter → Worker waves | 提案不等于派发，受 Host / 预算约束 |
| Workbench 自定义 Static DAG（无工具） | 静态 DAG 设计器 → PlanningRun.freeze_static → PlannedExecutionAdapter | 用户指定节点、依赖、输出传递与最终节点；不调用 Planner |
| Workbench Static / Planned Coding | Host `--workbench-fixture` 声明 → admission / compiler → graph executor | 固定 Git fixture、路径权限、单 Writer、封存与验证；没有 `--mode planned_dag` CLI 参数 |

Planned Coding 默认启用 `PlannerConfig.coding_contract_hint`。规划器从第一次请求起就会收到以下规则，以及下表中的绑定来源说明。

- `read_only` 节点的 `paths` 必须为空。需要读取的文件只填入 `read_paths`。最终节点的两个列表都必须为空。
- `write_paths` 节点将每个写入目标同时列入自身的 `paths` 和 `read_paths`。读写操作分别受宿主授权约束。
- 执行边只决定顺序。通过 `context_bindings` 传递结果时，简单摘要可用文本类型的 `task_output`。写入文件的格式与传给下游的回复格式分别指定。

设为 `False` 可恢复原系统提示。提示计入请求摘要与预算估算。宿主仍按原规则检查提案，不会代填路径、变更权限或增加重试。静态图和无工具工作流不使用这段提示。

Planner 默认不重试。仅当宿主策略授权、且 `PlannerConfig.max_repairs=1` 时，Planner 才能在共享预算内请求一次结构修复。若 `context_bindings` 的来源字段组合无效，修复诊断会指出首个可识别的数组下标、该来源适用的固定规则，并提示保留已有的有效字段。新增诊断不回显模型给出的字段值。

| 来源 | 应填写的来源字段，其余应省略或设为 `null` |
|---|---|
| `task_output` 整条回复 | `producer_node` |
| `producer_port` 命名端口 | `producer_node` 和已声明的 `output_port` |
| `evidence_ref` 证据引用 | `evidence_id` |

将 `PlannerConfig.binding_repair_hint` 设为 `False` 可恢复原修复诊断。该开关只影响已授权的修复请求，独立于 `coding_contract_hint`。静态图不调用 Planner。

Static / Planned Coding 默认启用 `sandbox.graph_read_offset_recovery`。同一节点已成功读取某个授权文件后，若再次读取该文件时起始行超过末行，工具可用本次已获授权的内容返回一次首页，注明越界位置和实际行号。首页最多返回 64 行，遵守更小的正数 `limit`。含行号和说明的结果超过 4096 字节时，保留原越界错误。该操作不会再请求沙箱，主机在对应 action 上记录 `recovery=READ_OFFSET_RANGE`。

首次读取越界、已有未解决的同文件读取错误、重复越界、权限拒绝及后端故障均不触发恢复。设为 `false` 可恢复原有行为。Main 和无工具图不受影响。

显式 DAG 的节点通过 `task_output` 或 `producer_port` 交付数据时，宿主先核对最后一次已结算回复。只有结束原因为 `end_turn`、没有待执行的工具调用、交付内容与最后回复一致，才能进入格式检查。仅凭输出 Token 数无法判断截断。长度受限、被过滤、结束原因未知的回复即使能解析也不交付。无工具图、混合类型和关闭格式纠正的图执行相同检查。

宿主先检查同一生产节点的所有绑定，再向 Context Store 登记被绑定的输出。缺少必需值返回 `MISSING_REQUIRED_CONTEXT`，已提供但格式、类型或契约不合格返回 `CONTEXT_INVALID`。该节点失败时不发布任何输出，依赖节点以 `BLOCKED_DEPENDENCY` 停止。可选值缺失沿用省略规则。消费端仍须逐项获得授权。检查失败不重跑工具，也不会撤销已经完成的文件操作。

在绑定中按需添加 `contract`。下面的绑定要求 `report` 是有两个指定顶层键的 JSON 对象，交付给写入节点的内容最多占 2048 个 UTF-8 字节。

```json
{
  "source_kind": "producer_port", "producer_node": "read", "output_port": "report",
  "consumer_node": "write", "input_slot": "findings", "expected_type": "json",
  "contract": {"required_fields": ["changes", "checks"], "max_bytes": 2048}
}
```

`required_fields` 只检查顶层键是否存在，值可以是 `null`。多端口 JSON 按交付时序列化后的端口值计算字节数。契约随计划冻结，只向生产节点提示输出约束，不能用于 `evidence_ref` 或授予新权限。不填 `contract` 时保留原有绑定格式。可从 `dependency_admission[节点 ID].delivery_issue` 查看具体失败原因，从 `execution_usage.by_node[节点 ID].requests` 查看每次的 `stop_reason`、`max_tokens` 和实际用量。新增诊断字段不含原文。

Static / Planned Coding 的默认目录在编译前用 `scheduler.graph_coding_max_turns` 设置 `coding_worker` 上限，默认 12，接受 4 到 20 的整数。显式传入的 WorkerCatalog 使用自己的上限。其他角色、Main、总 Token 预算、单次输出上限和超时保持原有配置。

`scheduler.graph_turn_closeout` 默认开启。具有工具且上限至少 4 轮的编码节点在还剩 3 轮时收到收敛提醒，在剩 2 轮时完成必要工具操作。最后一轮只用于文本交付，宿主移除工具定义并在执行前拦截任何工具调用。写入未确认或仍有未解决的操作错误时跳过最后一次请求。空回复、未完整结束的回复和明确的 `ATLAS_INCOMPLETE` 都无法放行下游。原有工作区封存、交付契约、依赖授权和预算校验仍须通过。设置上限为 8 且关闭收尾即可恢复旧行为。

图执行证据 `execution[节点 ID].worker_execution` 分别记录进入的原生回合数、上限、AnyCode 停止原因、收尾开关、阶段及异常。`requests` 中的 `turn` 和 `turn_phase` 可把流式请求和同轮回退对应起来。每个请求独立计费或预留。请求的 `stop_reason` 来自模型，节点的 `reason_code` 由宿主裁定。未获准发出的请求会记录 `admission_rejection`，含剩余量、输入估算、输出预留及合计需求。只记录可获得的证据，不从请求次数推断原因。

Static / Planned Coding 默认启用 `context.graph_json_reply_hint`。编译器在冻结计划时，为下列节点说明最终回复会被整体解析，必须直接返回 JSON，不要附加 Markdown 代码围栏或解释文字。

- 输出协议为 `json` 或 `ports_envelope` 的节点。多端口仍按原协议使用顶层 `ports` 对象。
- 下游通过 `task_output` 以 `expected_type=json` 读取整条回复的节点，包括未声明命名端口的节点。

该提示只约束节点的最终回复。文件格式、上下文授权、依赖关系和严格 JSON 解析规则保持不变。将该选项设为 `false` 可复现原提示。Main 和无工具图默认不启用该提示。

Static / Planned Coding 另有独立的 `context.graph_json_fence_repair` 开关，默认开启。带 Markdown 围栏的回复不能直接交付。当下游要求 JSON，且整条回复是单个无语言标签、`json` 或 `JSON` 代码块，块内已经是严格合法的 JSON 时，原节点可以在现有轮次、超时和共享预算内再请求一次纯文本回复。该请求计入模型费用。只有可选依赖，或有其他消费方需要保留原始文本时，不请求纠正。

运行时保留原回复，阻止纠正阶段的工具调用。重发内容必须通过严格解析，且除字符串外的 JSON 空白外，键顺序、数值写法、字符串和转义都必须与原数据一致。端口和消费方权限照常校验。多段代码、附带解释、重复键和非有限数均不会触发纠正。纠正失败时不会把变动的数据交给下游。

可在图执行证据的 `execution[节点 ID].json_handoff` 中查看问题类型、是否尝试纠正和格式校验结果。实际计费和请求状态以同一节点的 `requests` 为准。将该选项设为 `false` 可关闭额外请求。Main、无工具图与 Planner 的结构修复次数不受影响。

`atlas web --projects-root <目录>` 启用编码运行的项目选择和新建。该目录的直接子目录可以是已有的、具有干净提交的独立 Git 工作树。新建项目包含已提交的 `main.py`。四种编码模式共用项目目录，固定提交及准入文件，每次运行各自创建沙箱并把导出保存在运行目录中。要让后续运行使用某次产物，先将选定的修改提交到项目。确定性配置仅提供 Main 项目模式。

`atlas web --local-mcp` 启用可信本地工具 profile，不接受来自页面的任意 Server 命令。
`atlas web --remote-mcp FILE` 可以重复指定不同的宿主 JSON 文件。工作流可在 `tools.remote_mcp_servers` 中单独授权只读工具。原有 `tools.mcp_servers` 仅接受 stdio。
保留 `--read-only`、`--provider deterministic`、`--no-sandbox` 等已有显式开关；后者表示 Host 执行，不能描述为隔离环境。
真实配置见源码 [config.py](../src/atlasos/config.py)、[服务](../src/atlasos/app/service.py)、[Sandbox 配置](../src/atlasos/sandbox/models.py)。
密钥仅放入本机私有环境，不写进 Git、UI 本地任务或公开日志。

Context 的 WHAT / HOW 分离：Workflow 默认任务范围选择和稳定渲染；显式图通过冻结内容绑定及可信输入权限交付。
Main 使用原生历史，Worker 有自身受限上下文，不宣称全部模式每条消息都经过同一 Builder。
ContextPilot、placement、recovery 等可选能力的实现与默认启用分开，参阅 [设计基线](design-baseline.md)。
确定性运行不验证真实模型能力。未记录真实 Provider 传输时，来源显示 Unknown，不能仅由配置推出 Live Execution。
