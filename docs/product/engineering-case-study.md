# 工程案例：把上下文交接问题变成可定位、可验证的修正

[返回首页](../../README.md) · [完整评测口径](../evaluation.md) · [源码归属](../anycode-delta.md)

AtlasRuntime 的工程重点，是在已有 Agent 执行基础上管理任务所需的信息、可执行的权限，以及事后可核对的运行证据。下面将三个设计决策与对应实测分开说明。

## 案例一：资料交接修正后的真实任务结果

### 问题

无工具 Planned 节点无法通过文件名自行读取正文。历史失败中，一部分节点虽然消费了前驱产物，但上游缺少完成任务所必需的公开资料。只检查 DAG 合法或绑定存在，无法发现这类输入缺口。

### 设计与修正

沿“公开 fixture → Planner 输入 → 节点资料声明 → Host 校验 → 实际 Worker 输入”逐层核对供给责任。修正只传入节点必要且已授权的公开事实，保留版本、摘要与消费者绑定；没有给无工具节点增加文件权限，也没有将所有材料广播给每个 Worker。

产品中的 Context Inspector 延续这一判断方式：Requested、Host granted、Resolved、Rendered、SDK delivered 分别展示。它将“引用存在”“正文送达”和“模型答对”作为不同事实。

### 实测结果

WP0 用新 Run、新 Planner Proposal 和真实模型请求，重新执行 **10 条已知资料缺口失败条件 + 2 条成功正控**。没有使用历史 Proposal 或替身答案。

| 样本范围 | 历史记录 | 修正后的 WP0 诊断 | 解释 |
| --- | ---: | ---: | --- |
| 10 条已知失败条件 | 0/10 Oracle 通过 | **9/10 Oracle 通过** | 同一组具名任务的描述性前后记录 |
| 2 条成功正控 | 2/2 Oracle 通过 | **2/2 Oracle 通过** | 正控保持业务成功 |
| 本次全部 12 条 | 不合并为旧批次统计 | **11/12 Oracle 通过** | 12 条均启动、终态并评分 |

原始逐条件摘要的安全投影如下。固定资料与前驱绑定按实际交付义务计数；“—”表示没有该类义务，不计为通过。

| 条件 | 任务类型 | 历史 → WP0 | 固定正文 | 前驱正文 |
| --- | --- | --- | ---: | ---: |
| 053 | Route | 失败 → 通过 | 3/3 | 1/1 |
| 071 | Noise | 失败 → 通过 | 1/1 | — |
| 075 | Capacity | 失败 → 通过 | 2/2 | 2/2 |
| 078 | Order | 失败 → 语义失败 | 1/1 | — |
| 083 | Route | 失败 → 通过 | 3/3 | 1/1 |
| 088 | Fan-in | 失败 → 通过 | 2/2 | 2/2 |
| 092 | CSV | 失败 → 通过 | 1/1 | — |
| 099 | Handoff | 失败 → 通过 | 2/2 | 1/1 |
| 106 | Capacity | 失败 → 通过 | 2/2 | 2/2 |
| 111 | Noise | 失败 → 通过 | 1/1 | — |
| 058 | Fan-in，正控 | 通过 → 通过 | 2/2 | 2/2 |
| 059 | Default，正控 | 通过 → 通过 | 1/1 | — |
| **本次合计** | | **11/12** | **21/21** | **11/11** |

另有 **12/12 新 Proposal 可解析、12/12 Host 准入**。真实模型请求共 36 次：Planner 12 次、Worker 24 次。

**能支撑的改进：** 已知输入供给缺口的修正后诊断中，9 条历史失败条件获得真实业务成功；固定资料及前驱交付义务均有对应记录。

这是已知问题的跨执行身份定向复验，不是随机样本、独立 holdout 或严格配对因果实验。不能将 0/10 → 9/10 写成系统总体正确率提升 90%，也不能据此计算 Context 的 Token、时延或费用收益。078 仍失败，资料送达与模型正确性保持分开。

### 如何在产品中核对

运行 Workbench，在 Trace / Context 选择：

- `replay-phase6-075`：历史资料缺口，前驱正文仍有送达记录。
- `replay-wp0-075`：修正后的固定资料与前驱正文路径，最终业务成功。
- `replay-wp0-078`：资料已送达，模型仍发生遗漏。

身份通过不同 Execution / Run 区分，历史结果没有覆盖。公开 Replay 只含安全投影，某阶段未归档就显示 Unknown；上面的批次统计不意味着每个界面字段都有完整原始消息。

## 案例二：把动态协作展示为真实执行过程

Dynamic 复用 AnyCode 执行基础，由 AtlasRuntime 的 Main 提案、Router 准入、受限 Worker 与结构化交接组成应用路径。

`replay-v1-018` 有 **2 轮实际委派、3 个 Worker** 的真实记录，并保留请求重叠证据。Trace 将 Main 决策、已准入 Worker 波次和后续交接分别表达；没有启动的节点不会因为出现在提案中就显示为“已执行”。

这证明了有界多轮协作与可解释运行路径，不直接证明相对 Direct 的速度或成本优势。核心代码见 [service](../../src/atlasos/delegation/service.py)、[router](../../src/atlasos/delegation/router.py)、[handoff](../../src/atlasos/delegation/handoff.py)。

## 案例三：工具审批绑定与可安装产品交付

Host 确定工具可用范围；用户审批绑定具体动作和输入摘要，批准后仍需权限复核。动作状态由原账本记录，Workbench 负责展示。

v0.2.0 的独立安装 smoke 实际启动本地 stdio MCP：

| 操作路径 | 验收行为 |
| --- | --- |
| 待审写入 | waiting_approval，写入尚未发生 |
| 批准 | 完成，写入日志恰好 1 条 |
| 拒绝 | 零写入，工具连接闭合 |

这是确定性 Main 的本地真实工具验收，不包装为模型自主选工具的成功率或跨进程恢复保证。相关断言见 [package-smoke.py](../../tests/browser/package-smoke.py)。

发布提交 `7ae68c341a0069e14b4192bb59857f1f25590324` 的 [公共 CI](https://github.com/Melon235/AtlasRuntime/actions/runs/47765986506) 实际通过 **155 项测试、465 个 setup/call/teardown 阶段**，无失败、skip、xfail 或缺阶段；Ruff、格式、Pyright、Windows 真实符号链接负控、构建与独立安装均通过。这是产品工程验收，不与模型 Oracle 分数混算。

## 来源与复核范围

| 数据 | 来源身份 / 公开入口 |
| --- | --- |
| WP0 逐条件、计划与请求统计 | 冻结报告 `docs/vnext/phase7-wp0-live/README.md`，归档提交 `b1d2741a1581072ab4fe1ecf9f9f22511b2ee543`；本页仅提取上述允许公开的统计 |
| WP0 实际执行 | `cdf0f4a85ff697d71696b6c579f601a062805f5b`；Config `phase7-wp0-public-evidence-v1` |
| 历史对应条件 | Phase 6 Execution `6d7ae225471f8f58b6b75675d233c9a44c6ce299`；原历史分数不改 |
| 可交互的安全案例 | [observability-cases.json](../../src/atlasos/app/static/observability-cases.json)，由 Workbench 读取 |
| 产品 CI | [Run 47765986506](https://github.com/Melon235/AtlasRuntime/actions/runs/47765986506)，对应 v0.2.0 发布提交 |

本页复算的是冻结逐条件报告的计数，没有重新执行任务或宣称重新审阅全部私有原文。原始消息、Claim 和批准文件继续私有保存，不随 README 公开。跨批次历史统计与其他限制见 [完整评测记录](../evaluation.md)；上游与项目自身的责任见 [归属说明](../anycode-delta.md)。
