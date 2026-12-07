# 中文 UI 截图

直接从 AtlasRuntime 的简体中文界面截取，仅进行矩形裁剪；没有修改界面文字、合成状态或重新执行历史任务。英文 README 使用的原截图保持不变。

| 图片 | 实际来源 | 截图时状态 |
| --- | --- | --- |
| [执行轨迹](trace-focus.png) | `replay-v1-018`，真实历史 Replay | 两轮委派、三个 Worker；首轮已观测时间重叠 |
| [上下文检查器](context-focus.png) | `replay-wp0-075`，真实历史 Replay | task_context 五阶段独立状态，Host 授权与 SDK 送达仍显示未知 |
| [工具与审批](approval-focus.png) | `atlas workbench local`，确定性 Main、本地 stdio MCP | 具体写动作处于待审批；截图后取消运行，未批准写入 |

技术身份、节点名称和原始证据中的英文保留，不通过改图翻译历史内容。审批图是本次界面截取，不是新增真实模型实验。

源码身份、原始整页截图 SHA-256、裁剪坐标及成品摘要见 [captures.json](captures.json)。整页截图与本地运行记录留存在维护者的私有交付目录，不纳入公共材料。
