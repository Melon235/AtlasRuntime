# 四模式与运行 / Modes and execution

Workbench → Mode Guide 是中英文交互指南；内容源为
[`mode-guide.json`](../../src/atlasos/app/static/mode-guide.json)，CLI 命令与示例身份只维护一次。
切换语言不改写历史原文。每个示例均为只读，不触发真实任务。

| 模式 / Mode | 任务分解与拓扑 / Decomposition | 适用 / Use | 代价与边界 / Boundary | Replay |
|---|---|---|---|---|
| Static DAG | User/Host 固定图 | 已知重复流程 / known repeated workflow | 人工规划未计价 / manual planning unpriced | `replay-v1-048` |
| Planned DAG | Planner → Host validation → freeze | 可提前规划 / plan before execution | 额外调用，合法计划仍可能答错 / extra call, quality limits | `replay-wp0-075` |
| Main-driven Direct | 一个 Main 原生循环 | 单 Agent 可完成 / single-agent task | 无 Worker 并行 / no worker parallelism | `replay-v1-004` |
| Main-driven Dynamic | Main 提案 → Router → Worker waves | 执行中发现子任务 / emerging subtasks | 有界协调，可能全程 direct / bounded, may stay direct | `replay-v1-018` |

实际入口由 [Quick Start](quick-start.md) 的只读预览打开指南查看。
`atlas run --mode workflow` 是内置固定研究/评审图，不是任意 DAG 文件入口。
在配置了快照的执行工作台，点击「静态 DAG 设计器」即可添加节点、编辑任务、选择上游及最终节点。「使用此编排」后填写运行目标，再启动。连线同时创建执行依赖和上游输出绑定。节点任务中的 `{goal}` 会在提交时替换为运行目标。高级 JSON 入口保留独立的 Plan IR 草稿。

两个 DAG 都可以选择「编码」使用沙箱文件工具。Host 的 `--workbench-fixture` JSON 指定 `id`、`repository`、`commit_sha`、`tracked_files`，并用 `write_paths` 指定允许写入的文件。只需要文件读取时可设置 `"file_tools": true` 并留空 `write_paths`。公开示例可设置 `"public_evidence": true` 在设计器中列出可选路径。写入节点使用 coding_worker，最终节点通过上游输出汇总。CLI 没有 `--mode planned_dag`。
Direct/Dynamic 的 `atlas run` 需要已注册工作区及 Host/Provider 配置。

Trace 中实线执行依赖、虚线内容绑定各有含义；Dynamic 的 Main 卡片代表同一 Agent 的逻辑位置。
实际 Worker 仅来自已启动记录，时间重叠与逻辑并行分别展示。
Context 的 Requested → Granted → Resolved → Rendered → SDK delivered 独立判断。
业务成功不推导交付成功，交付成功不保证业务正确。

其他代表例 / More evidence:

- `replay-phase6-075` / `replay-wp0-075`：历史输入缺口与后续交付路径，身份分列。
- `replay-wp0-078`：资料送达后仍有模型遗漏 / delivered input, model omission.
- `replay-v1-050`：模型 INVALID_JSON 与评测包装器 TypeError 分开 / distinct responsibilities.
- `replay-v2-008`：局部预算与停止政策 / bounded run and evaluator stop policy.
- Tools & Approvals：`atlas workbench local` 的本地 MCP 读取、审批写入、拒绝零派发。

没有全模式普遍性能排名，没有独立 Token Analyzer；节点可显示既有实报计量。
