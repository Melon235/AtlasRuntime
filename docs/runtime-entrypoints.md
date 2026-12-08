# 实际运行入口

| 入口 | 实际路径 / 配置 | 副作用与边界 |
|---|---|---|
| `atlas workbench` | `cli.workbench` → `create_app`，deterministic、read_only、sandbox disabled | Loopback，只读历史投影，无真实 Provider / Sandbox |
| `atlas workbench local` | 同一应用，启用 `local-tools` Host profile | 确定性 Agent，真实本地 stdio MCP；写操作需绑定审批 |
| `atlas web` | 既有应用服务与 Workbench；显式 Host profiles / fixture | 默认 Provider deepseek、Sandbox enabled；使用前配置权限与服务，不用于无凭据快速开始 |
| `atlas run ... --mode workflow` | ApplicationService → 固定研究 / 评审 AtlasWorkflow | 内置 Static DAG，不是任意 DAG 文件 CLI |
| `atlas run ... --mode main_direct` | `main_driven.run_goal` → 单 Main | 不创建委派工具；需已授权工作区 / Provider |
| `atlas run ... --mode main_dynamic` | 同一 Main 路径 → DelegationRouter → Worker waves | 提案不等于派发，受 Host / 预算约束 |
| Workbench 自定义 Static DAG（无工具） | 静态 DAG 设计器 → PlanningRun.freeze_static → PlannedExecutionAdapter | 用户指定节点、依赖、输出传递与最终节点；不调用 Planner |
| Workbench Static / Planned Coding | Host `--workbench-fixture` 声明 → admission / compiler → graph executor | 固定 Git fixture、路径权限、单 Writer、封存与验证；没有 `--mode planned_dag` CLI 参数 |

`atlas web --projects-root <目录>` 启用编码运行的项目选择和新建。该目录的直接子目录可以是已有的、具有干净提交的独立 Git 工作树。新建项目包含已提交的 `main.py`。四种编码模式共用项目目录，固定提交及准入文件，每次运行各自创建沙箱并把导出保存在运行目录中。要让后续运行使用某次产物，先将选定的修改提交到项目。确定性配置仅提供 Main 项目模式。

`atlas web --local-mcp` 启用可信本地工具 profile，不接受来自页面的任意 Server 命令。
保留 `--read-only`、`--provider deterministic`、`--no-sandbox` 等已有显式开关；后者表示 Host 执行，不能描述为隔离环境。
真实配置见源码 [config.py](../src/atlasos/config.py)、[服务](../src/atlasos/app/service.py)、[Sandbox 配置](../src/atlasos/sandbox/models.py)。
密钥仅放入本机私有环境，不写进 Git、UI 本地任务或公开日志。

Context 的 WHAT / HOW 分离：Workflow 默认任务范围选择和稳定渲染；显式图通过冻结内容绑定及可信输入权限交付。
Main 使用原生历史，Worker 有自身受限上下文，不宣称全部模式每条消息都经过同一 Builder。
ContextPilot、placement、recovery 等可选能力的实现与默认启用分开，参阅 [设计基线](design-baseline.md)。
确定性运行不验证真实模型能力。未记录真实 Provider 传输时，来源显示 Unknown，不能仅由配置推出 Live Execution。
