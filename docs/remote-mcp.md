# 远程 MCP 服务

AtlasRuntime 可主动连接其他主机上的 **MCP Streamable HTTP（HTTPS）** 服务。无需把 Workbench 暴露到局域网。默认没有远程连接，本地 stdio 的入口保持不变。

## 在 Workbench 使用

1. 在仓库根目录安装锁定的依赖，复制[示例](../examples/remote-mcp.json)到仅宿主账户可读的位置。

   ```sh
   uv sync --locked --python 3.12 --extra app --extra mcp
   mkdir -p "$HOME/.config/atlas"
   install -m 600 examples/remote-mcp.json "$HOME/.config/atlas/docs.json"
   ```

2. 将示例域名、路径、端口和工具名改成自己的值。首次建议仅保留一个确认过的查询工具。示例的 `lookup` 和 `publish` 仅用于说明格式。工具名必须与服务的 `tools/list` 完全一致。
3. 需要 Bearer 认证时，通过宿主私有环境提供 `ATLASOS_MCP_DOCS_TOKEN`，文件只保存环境变量名。请使用服务专用、权限最小的令牌。无需认证时移除 `auth_token_env`。不要把密钥写入 URL、配置、网页参数或聊天记录。
4. 检查服务，再启动本机 Workbench。

   ```sh
   uv run --no-sync atlas mcp-check "$HOME/.config/atlas/docs.json"
   uv run --no-sync atlas web --provider deterministic --remote-mcp "$HOME/.config/atlas/docs.json"
   ```

   检查命令会解析域名、校验证书、按配置发出认证信息、初始化 MCP 会话并发现获准工具。它不会发出 `tools/call`。核对来源和工具契约后，可将返回的 `schema_sha256` 填回对应工具配置以固定输入定义。摘要变化时应先核查原因。

5. 打开 [Tools & Approvals](http://127.0.0.1:8000/workbench?view=tools)，选择服务和工具，输入符合该工具定义的 JSON 对象。例如示例查询使用 `{"q":"安装说明"}`。需要审批的操作会先暂停并关闭会话，请核对目标、工具和完整参数。批准后重新建连、发现和复核，通过才派发。完成后可查看远程返回内容。

可以重复使用 `--remote-mcp` 添加不同名称的服务，也可与 `--local-mcp` 一起使用。宿主在启动时读取声明，修改配置后请重启，并重新发起需要审批的任务。网页只提交已登记的工具名称与业务参数。浏览器和模型不能变更 MCP 连接目标或认证方式。

## 公网与内网

| 场景 | 宿主配置 |
| --- | --- |
| 公网 HTTPS | `url` 固定完整地址，`allowed_hosts` 写精确的小写域名或 IP，不带端口、路径和通配符。默认使用系统信任的 CA。 |
| 局域网或 VPC | 除域名外，在同一服务的 `private_ips` 中逐个填写允许的私有 IP，只接受 RFC 1918 或 IPv6 ULA。直接使用 IP 时也要把该 IP 加入 `allowed_hosts`，且证书须覆盖它。 |
| 内部 CA | 用 `ca_file` 指定宿主机上 PEM 信任文件的绝对路径，文件用于该服务的证书链验证。仍会核对域名。 |
| 只有 HTTP 或旧式独立 SSE | 需要服务侧提供 HTTPS Streamable HTTP 端点，可以由可信网关终止 TLS。没有跳过证书验证的选项。 |

一份内网只读配置如下。示例中的地址和证书路径需替换为实际值。

```json
{
  "name": "knowledge",
  "url": "https://kb.internal.example:8443/mcp",
  "allowed_hosts": ["kb.internal.example"],
  "private_ips": ["10.20.30.40"],
  "ca_file": "/etc/atlas/kb-ca.pem",
  "auth_token_env": "ATLASOS_MCP_KB_TOKEN",
  "tools": [
    {"name": "lookup", "decision": "ALLOW", "side_effecting": false, "description": "按 q 查询知识库"}
  ]
}
```

每个会话核验本机解析返回的所有地址，任一不允许就终止。默认 `egress: direct` 忽略环境代理，连接固定到第一个获准 IP，保留原域名用于 Host、SNI 和证书验证。禁止回环、链路本地、组播等非目标地址。两种出口均拒绝重定向和响应 Cookie。连接超时或结果不明时不会自动重试写操作，请先在服务端核对执行记录。

### 受管代理出口

只在宿主信任出口网关、且数据允许发送到公网的情况下使用 `egress: managed_proxy`。它只接受单一公网域名、HTTPS 443、系统 CA、匿名访问和明确允许的只读工具。不能同时设置 `private_ips`、`auth_token_env`、`ca_file` 或需要审批的工具。

宿主读取 `HTTPS_PROXY`，未设置时读取 `https_proxy`。代理地址只允许无凭据的 HTTP 或 HTTPS 站点根地址。没有代理、配置无效或握手失败都会停止。不会因 `NO_PROXY` 改成直连。CONNECT 使用获准域名，客户端仍验证目标证书。网关负责最终的域名解析和目的 IP 策略，客户端无法固定网关实际使用的 IP。需要精确固定目标 IP 的部署请保持直连。

在已有受信任网关配置的环境里执行以下命令。它会访问 Microsoft Learn 的公开 MCP 端点，初始化并检查一个已固定契约的查询工具，不会发起文档搜索。直接出网的环境可复制示例并将 `egress` 改为 `direct`。如果服务更新了契约，先独立核对定义，再决定是否更新摘要。

```sh
uv run --no-sync atlas mcp-check examples/microsoft-learn-mcp.json
```

## 在 AtlasRuntime 工作流中使用

对通过 `AtlasRuntime(config, ...)` 启动的工作流，可以直接传 `AtlasConfig`，也可以用 `atlasos.config.load_config` 读取以下 YAML。把 `worker` 改为实际工作流中的 Agent 名称。未声明 `allowed_agents` 时仅 `main` 有调用权限。

```yaml
tools:
  mode: progressive
  remote_mcp_servers:
    - name: docs
      url: https://docs.example.com/mcp
      allowed_hosts: [docs.example.com]
      allowed_agents: [worker]
      auth_token_env: ATLASOS_MCP_DOCS_TOKEN
      tools:
        - name: lookup
          decision: ALLOW
          side_effecting: false
          description: "按 q 查询文档"
```

Agent 用 `tool.search` 搜索 `lookup`，再通过 `dispatch_action` 调用 `mcp_docs_lookup`。共享工具目录中的可见性不授予执行权，派发时还核对 Agent 和运行身份。渐进式注册只允许直接授权的只读工具。需要逐次审阅的工具使用 Workbench。该配置不会自动授予现有内置编码模式远程工具权限。

原 `tools.mcp_servers` 只接受 stdio。使用过裸 HTTP 客户端配置的宿主需要迁移到 `tools.remote_mcp_servers`，显式声明目标和工具授权。

## 分配给 PlanDAG 节点

Python 宿主可以调用 `atlasos.planning.remote.run_remote_plan`。下面的宿主函数接收已有的 `PlanningRun`、模型适配器工厂和本轮新目录。调用前先由该 `PlanningRun` 完成 `propose`，或通过 `candidate=` 传入静态 `RawPlanCandidate`。每个执行对象只能使用一次。

```python
from pathlib import Path
from atlasos.planning.remote import run_remote_plan
from atlasos.remote_mcp import read_remote_server


async def execute_reads(run, model, adapters, output: Path):
    docs = read_remote_server(Path("docs-read-only.json"))
    return await run_remote_plan(
        run,
        model=model,
        servers={"documents": docs},
        run_dir=output,
        adapter_factory=adapters,
        worker_timeout=120,
    )
```

这里的 `documents` 必须是实际非最终节点。若节点选用 `research_worker`，宿主在这份 JSON 中设置 `"allowed_agents": ["research_worker:documents"]`。只保留该节点需要的 `ALLOW` 且 `side_effecting: false` 的工具。建议固定 `schema_sha256`，并把任务约束写入节点的输出契约。适配器工厂接收节点 ID，返回常规 AnyCode 模型适配器。

1. 宿主按节点 ID 和已验证的角色冻结工具授权。未知节点、最终节点授权、工作区读写路径和需审批工具都会被拒绝。模型无法在提案中提交目标 URL 或令牌。
2. 每个节点使用自己的工具目录。实际发现的名称必须与冻结计划一致。派发时同时核对运行、角色身份、节点 ID 及当前任务。没有授权的节点也不会继承 Shell、文件或其它工具。
3. 结果经既有 Context Plane 交付。生产者违反必填字段契约或请求不可用的工具时，下游依赖会被阻止。汇总节点没有远程工具。确需写入时，单独通过 Workbench 对目标和参数逐次审批。
4. 调用方可查看 `result.execution`、各节点的 `result.events` 及宿主执行证据 `result.workers`。运行目录可能含业务数据，请限制访问。

需要独立 Main 的宿主可使用 `atlasos.tools.remote_scope.read_scope` 异步上下文管理器，将其 `registry`、`runtime.executor`、`runtime` 和 `security` 传给 `AtlasAgentRunner`，并由宿主绑定运行标识、工作节点和取消检查。已有的编码 CLI 和默认工作流不会自动开启此路径。

### 固定一次读取并核验交付

当任务要求逐字引用或无损汇总时，在创建 `PlanningRun` 时传入 `read_contract`。下面的配置要求文档节点从同一条记录复制标题和链接，汇总节点原样返回这一个对象。调用 `propose` 和 `run_remote_plan` 的方式保持不变。宿主仍须提供匹配的 `servers`，且每个读取节点只能获准一个只读工具。

```python
from atlasos.planning.read_contract import ReadContract, ReadRule

lookup = ReadRule(
    node="documents",
    profile="research_worker",
    tool="mcp_docs_lookup",
    arguments_json='{"q":"release"}',
    slot="document",
    path=("results",),
    fields=(("title", "title"), ("url", "contentUrl")),
    url_field="url",
    hosts=("docs.example.com",),
    required_fields=("title", "url"),
)
contract = ReadContract((lookup,), "combine", "general_worker", unwrap_single=True)
```

- 工具名使用 `read_tools` 返回的实际名称。参数会写入对应 Worker 的冻结提示，只能放允许发送给模型的业务数据。凭据留在宿主连接配置中。
- 规划器收到固定节点、角色和必需的 JSON 绑定。宿主在冻结前复核。每个读取节点只能在首轮提交一个参数完全一致的调用。正常返回后，下一轮只允许交付文本。漏读、重读、截断、遗漏或改写结果会阻止交付。
- `path` 指定从工具 JSON 逐层读取的对象键。`fields` 按输出键、来源键配对，省略时复制整个非空对象。URL 必须与本次返回的指定字段完全相同，采用 HTTPS 和明确列出的主机。仅在服务使用具名文本行时，才设置 `url_line_label`。来源校验只能证明数据来自本次服务响应，无法保证文档内容真实。
- 多个节点默认按输入槽汇总，`final_key` 可指定不同的输出键。最终节点即使没有下游依赖也会逐项比对已通过的对象。失败原因可查 `delivery_issue`。需要自由撰写摘要的任务可以省略 `read_contract`。
- `run_remote_plan` 与 `read_scope` 默认每 20 秒通过同一会话发送协议 ping。它与工具调用串行，不调用同名业务工具。失败后阻止新的读取，关闭前回收后台任务。传入 `keepalive_interval=None` 可关闭保活。不会自动重放结果不明的请求。

## 安全边界

- 未声明的工具和未明确授权的工具默认拒绝。只读工具必须同时声明 `ALLOW` 和 `side_effecting: false`。默认按有副作用处理，写操作使用 `REQUIRE_HUMAN`。系统不会依据远程服务自报的只读提示自动授权。实际服务行为仍需宿主核实，建议为只读工具配只读凭据。
- 审批绑定原始操作、参数、服务配置、解析 IP、凭据身份、显式 CA 文件内容和工具输入定义。审批期间发生变化会阻止旧审批继续使用。授权只针对当前操作。取消不能撤销已经发往服务端的请求。
- 输入用原始 JSON Schema 校验，拒绝外部引用。请求参数上限 16 KiB，单个响应流上限 1 MiB，工具结果上限 64 KiB。支持文本和结构化结果，不支持图片或二进制结果。默认每阶段超时 15 秒，最大 120 秒。发现最多 8 页、256 个工具。
- 工作台通过本机同源接口展示待审批参数，不把参数原文写进公共治理摘要。参数、结果和运行上下文仍可能保存在本机私有运行目录中。远端会收到调用参数，模型工作流可能将工具结果发送给模型服务。只向可信目标发送获准数据，远程返回内容始终视作外部数据。
- 安全检查覆盖连接和操作授权，不能证明远程服务内部实现可信。高敏感部署还应使用网络出口限制、单独的服务账号和数据访问控制。

## 排查

| 阶段 | 建议检查 |
| --- | --- |
| 配置解析失败 | HTTPS、工具名、权限组合、声明大小不超过 64 KiB、未知字段、凭据环境变量名以 `ATLASOS_MCP_` 开头 |
| `CREDENTIAL` | 宿主进程是否能读取专用令牌 |
| `DNS_ADDRESS_POLICY` | 所有解析结果是否符合地址策略，内网 IP 是否逐个获准 |
| `CA_BUNDLE` | PEM 文件是否存在、可读且不超过 1 MiB |
| `HTTPS_TLS_INITIALIZE` | 服务端口、TLS 证书链和域名、认证要求、端点路径及 MCP 协议兼容性。受管出口还需检查代理设置与网关策略 |
| `TOOL_DISCOVERY` 或 `TOOL_SCHEMA` | 服务是否提供所声明的工具，定义是否合法，摘要是否改变 |

## 设计记录 · PROPOSED

2026-12-14，依据本次需求为 AtlasRuntime 增加可选的跨主机 MCP 支持。原受管入口在创建连接时拒绝非 stdio 传输，旧的渐进式注册路径直接使用上游客户端。两个入口现在复用同一份宿主声明和校验逻辑，协议交给锁定版本的 MCP SDK，工具执行仍由 AnyCode 完成。Workbench 复用 M3 策略、M4 动作账本和 M6 审批。独立异步任务持有 SDK 会话，隔离传输失败与外层任务取消。

移除远程声明即可恢复默认关闭状态。测试覆盖离线协议交互、模型替身工作流、审批与重检。真实服务的证书、认证、权限及工具语义仍需要由部署环境核实。

### 2026-12-15 只读节点与显式受管出口 · PROPOSED

本次用户要求验证异机服务、节点交付和安全校验，授权范围为 Cloud 中的可选实现和验证。既有工作流目录无法让每个 PlanDAG 节点单独持有授权，一些 Cloud 网络只允许代理出口。保持原有入口并仅部署在能直连的环境是可行的备选方案，但无法覆盖这两种使用条件。

保留默认直连。只在匿名读场景允许显式受管出口，代价是依赖网关的解析及出口策略。新增 Python 宿主组合入口，沿用现有冻结、执行、预算和交付机制。每个获准节点独立建连，增加了握手开销。验证包括默认模式回归、代理策略、真实 SDK、身份隔离、工具错误、下游阻断和连接释放。回退时删除代理配置并停用 `run_remote_plan`，原工作流、Workbench 和历史记录维持原样。本设计尚未获准默认发布。

### 2026-12-16 只读任务的交付校验 · PROPOSED

上轮验收中，长思考超过 45 秒会使空闲会话失效。仅做 JSON 结构检查也无法区分真实回执和两个节点一致编造的链接。依据项目负责人在本轮对四项修复的授权，只在宿主显式选择的只读任务中引入单次读取契约、SDK 保活和发布前校验。保留普通工作流、原始模型历史、已有授权、计费及冻结评分规则。仅加强提示的方案无法阻止重复调用或伪造来源。

代价是保活请求和更严格的失败条件。通过离线 SDK、规划器、并发读取和交付测试检查实际触发、错误路径与关闭。撤掉读取契约和保活配置可回退。此记录不授予公开发布、付费调用或覆盖原验收证据的权限。
