# Mechanism evidence / 机制实测索引

[首页](../../README.md) · [业务诊断案例](engineering-case-study.md) · [完整评测口径](../evaluation.md)

本页从已有冻结报告提取公开统计，不新增实验。历史机制研究与 v0.2.0 产品验收分列；各表使用自己的任务、配置和分母，不拼接为当前 Runtime 的统一性能结论。此次核对报告表格及源码，没有声称重新独立审阅全部私有请求原文。

## 1. Progressive tool disclosure

**Frozen execution:** `fc9aa6d7a2946bf132f41f776658ffe140e1bf81`。来源：`experiments/results/v2-m1-results.md`，保存在本地 `archive/phase5-evaluation` 指向的提交 `22119aa24020480fe9a7ea037a8b6cfaee1681bf`。

固定目录为 24 个外部工具 + 8 个核心工具；比较全量暴露与渐进披露。以下 Provider 数值是报告每臂 3 次重复的单次输入记录口径，不是三次总和。

| 指标 | 全量暴露 | 渐进披露 | 变化 |
| --- | ---: | ---: | ---: |
| Native 工具数 | 32 | 8 | −75.0% |
| Native schema 字符 | 8,558 | 4,207 | −50.8% |
| Provider 实报 prompt Token | 2,599 | 1,399 | **−46.2%** |
| Cache hit Token | 2,432 | 1,152 | 不作收益主张 |
| Cache miss Token | 167 | 247 | 增加 |

模型为历史 `deepseek-chat` alias。外部工具 schema 经搜索结果进入对话尾部，常驻 `tools[]` 保持 8 个核心工具。46.2% 是这一受控工具面微基准的实报输入变化，不是“每项任务节省46.2%”，也不单独等同 schema 的 Token 数。缓存未冷启动控制，未观察到缓存命中或时延优势。

## 2. Optional exact deduplication

**Frozen execution:** `a527796611a5568a85427887cfea8f47a24d97d1`。来源：`experiments/results/stage6-final.md` Table B（E2），同一归档提交。

基线 T0=identity，T1=官方 ContextPilot 0.5.0 exact-block dedup adapter。模型 `deepseek-chat`，temperature=0，max_tokens=160；三种规模、三种重复率、两臂各五次，共90次真实调用。首页选择下表明确标注的 large / 0.500 条件，**不是90次平均改善**。

| 指标 | T0 | T1 | 窗口 |
| --- | ---: | ---: | --- |
| Prompt Token 总量 | 260,920 | 146,240 | 各5次实报合计，下降43.952%，四舍五入44.0% |
| Warm cache miss | 864 | 768 | 各臂第2–5次，下降11.1% |
| Weighted warm hit ratio | 0.9959 | 0.9934 | 与上述 warm 窗口一致 |
| 离线字符减少比例 | — | 44.9% | 字符口径，不能替代44.0% Token数 |

该负载约50K初始输入Token、50%精确重复。其他条件的Token减少为0%–31.2%（large/0.310为27.1%）；small/medium的warm miss反而增加。缓存暖态不可控，因此不将选中条件的输入减少或miss减少写成通用费用收益。ContextPilot是第三方去重实现，Atlas贡献是可切换的接线、选择/渲染分离与验证；当前默认仍为identity。

## 3. Context-locality placement / logical handoff

**Frozen execution:** `a527796611a5568a85427887cfea8f47a24d97d1`。来源：同一 Stage 6 报告 Table C（E3）。

确定性离线计划，两条长度为2/3/5的链再汇聚；每个拓扑比较S1=`capability_only`与S2=`context_locality`，一次干净源码执行。能力约束保持一致，计划不依赖Provider缓存。

| 拓扑 | S1逻辑交接引用 | S2逻辑交接引用 | 降幅 |
| --- | ---: | ---: | ---: |
| P2 | 4 | 2 | 50.0% |
| P3 | 6 | 2 | 66.7% |
| P5 | 10 | 2 | **80.0%** |

首页采用P5，单位是跨Worker逻辑引用，不是网络字节、Provider Token或KV cache。该能力是Workflow执行前的可选Placement，默认bypass；不是动态Scheduler，也不表示当前Coding路径已启用。提高负载均衡权重存在交接数量回升的取舍。

## 4. Stable rendering and observed cache miss

Stage 6 E1（同一 `a527796…`）在相同内容、A先完成/B先完成两种显式顺序下，naive renderer得到两个layout hash，stable renderer得到一个相同layout及full-prompt hash。这证明序列化确定性，不独立证明cache收益。

另有Stage 3 `3d90bfceb8fec21bc6cf93a50bf8ad9f088905ff` 的`cache-stress/small`记录：4请求工作负载、每臂3次重复；T0 identity与T1 dedup的Token记录在重复间相同。

| 指标 | T0 identity | T1 dedup |
| --- | ---: | ---: |
| 总输入Token | 19,868 | 18,372 |
| Cache hit | 18,944 | 17,536 |
| Cache miss | 924 | 836 |

该指定暖缓存负载的miss下降为9.52%，来源`docs/stages/03-contextpilot-notes.md`。切换的是dedup，不是稳定前缀单变量；因此**不把9.52%归因于稳定渲染**，首页也不使用统一cache收益数字。

## 5. Handoff and shared budget: evidence retained, no headline efficiency claim

归档`docs/stage-g1-report.md`记录12次真实H0/H1对照：唯一落盘读取样例将1,521字符原文保存，消费者通过300字符预览+1,221字符分页读取获得全文，但该任务仍因上游代码错误失败。该结果支撑内容可达，不支撑业务正确率或效率提升。

`docs/stage-g2a-report.md`记录`g2a-20261110T112744Z`：2任务×2策略×2重复，120,000名义Token预算、14轮、60工具调用，handoff=dual，temperature=0。guarded四次运行有95次请求结算、3次发送前拒绝、0/4超过阈值；legacy有2/4超过阈值。报告同时记录当时存在未提交实现，未给出足够的完整冻结Execution身份，故**不作为首页冻结性能数字**。

预算按请求前估算预留，观察到零超额不是硬Token配额保证；更早停止不是推理效率提升。当前源码职责可在[budget.py](../../src/atlasos/budget.py)核对。

## 6. Current delivery evidence

WP0的9/10历史失败组、11/12 Oracle、12/12新计划、21/21固定正文和11/11前驱正文义务见[逐条件案例](engineering-case-study.md)。Dynamic两轮、三个Worker见真实安全投影`replay-v1-018`。产品155项通过对应[v0.2.0 CI](https://github.com/Melon235/AtlasRuntime/actions/runs/47765986506)，与模型Oracle成绩不同。

原始运行、批准、账本及未脱敏消息保持私有；归档Tag仅本地保存。此页公开统计摘要与出处，不上传历史参考解或完整研发链。完整同版本114条矩阵、当前集成路径的Context净资源收益等边界见[评测说明](../evaluation.md)。
