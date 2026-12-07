# 工程验证结果 / Engineering evidence

本页为既有实测的脱敏摘要，不是新实验。安全 Replay 只展示已审阅字段；不含隐藏 Oracle 答案、原始 SDK 消息或私有账本。
不同版本、Binding、政策、轨道和分母不合并。可核对的历史阶段见 [归档索引](archive.md)。

| 证据范围 | 已观察结果 | 不可外推的结论 |
|---|---|---|
| Phase 6 最后 66 条，049–114 | 66 终态并评分，52 通过、14 语义失败；A 1/4、B 45/56、C 3/3、D 3/3 | 原 114 条跨版本分段覆盖，不是同版本一次全部评分 |
| WP0 12 条诊断 | 11/12 Oracle 通过；历史资料缺口组 9/10、正控 2/2 | 已知缺口定向验证，不是随机样本、独立 holdout 或严格因果对照 |
| Final Core V1 | STOPPED；50 终态，48 评分：45 通过、2 语义失败、1 格式失败；另 2 计划拒绝、64 未启动 | 050 的 INVALID_JSON 与评测包装器 TypeError 是两个独立事实；旧 Claim / 缺失回执未事后修补 |
| Final Core V2 | STOPPED；8 终态，7 评分：6 通过、1 语义失败；另 1 政策停止、106 未启动 | 局部预算耗尽及批次停止政策不等于 Runtime 崩溃；完整同版本矩阵未完成 |

## 能力证据

- 四模式均有重复真实成功路径；当前 Replay 分别提供 `replay-v1-048`、`replay-wp0-075`、`replay-v1-004`、`replay-v1-018`。
- Context：WP0 新 075 的固定资料与前驱正文实际送达并通过 Oracle。历史 075 的前驱绑定送达，但上游缺原始资料。两者保留不同身份。
- 新 078 的 jobs / audit 均送达，Worker 仍遗漏 audit；交付正确不等于模型推理正确。新 099 观察到 alpha 精确选择，不能据此证明自由文本不泄漏。
- Dynamic：真实多轮委派与实际并行请求有记录；提案、Router 决策、Worker 启动及时间重叠分列。
- Governed Coding：单 Writer、路径权限、实际写入、补丁封存、Public Tests 和 Independent Behavior Oracle 分别记录。封存或公开测试通过不等于业务正确。
- MCP：本地 stdio 的真实读取、批准后一次写入、拒绝后零派发及 Host 拒绝已验收。Agent 是确定性 Main，不证明模型自主选工具；Host MCP 进程不是 Worker Sandbox。

## 保留的边界

当前集成 Runtime 的 Context 净 Token、缓存或费用收益尚未证明；固定构造的 42 bytes 序列化差异不等于 Provider Token 或费用减少。
失败消耗保留，实际账单 unknown，模型 alias 不是固定权重身份，人工规划成本未计价。
controlled_local_v1 的磁盘采样仅覆盖 csv_public_and_behavior 验证路径，不是逐实例硬配额或全部 workspace 监控。
普通 Main 原生历史不全部经过同一 Context Builder，SDK 原文缺档保持 Unknown。
跨进程自动审批恢复未验证。boltons #600 仅 [准备](product/issue-demo.md)，未调用真实模型或 Sandbox 执行它。

核心综合测评已由 Owner 结束，不以新 V3、R3 或 Canary 为产品发布前置条件。
Product tests 与历史模型评测是不同验收集合；本次产品整理没有重新评分或修改任何 Claim。

局部历史机制实验的量化结果、基线及配置另见[机制实测索引](product/mechanism-evidence.md)，不与上述集成结论混合。
