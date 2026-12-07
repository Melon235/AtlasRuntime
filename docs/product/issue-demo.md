# 真实 GitHub Issue 准备 — PREPARED / NOT EXECUTED

只读核验日期：2026-12-07。未调用模型、未检出或运行外部任务、未提交 PR/评论。

选题：[mahmoud/boltons #600](https://github.com/mahmoud/boltons/issues/600)，
`Rejected ManyToMany.add calls leave empty relationship keys`。读取时 open、无评论。
原描述报告：加入不可哈希值被拒绝后，关系中仍留下空键；反向关系也受影响。
这是公开外部 Issue，不是 AtlasRuntime CSV fixture，也不是本项目已经完成的修复。

| 项目 | 冻结准备值 |
|---|---|
| 来源 | `https://github.com/mahmoud/boltons` |
| 基线 commit | `4332b35a278d694f30c99881faa61cde695c7a96` |
| 来源 tag | `26.2.0`，tag object `b14438d23fa32fcc7edc564dbdb13520ba8532eb` |
| License | [BSD-3-Clause 原文](https://github.com/mahmoud/boltons/blob/4332b35a278d694f30c99881faa61cde695c7a96/LICENSE)；保留原作者与许可 |
| 主要实现 | `boltons/dictutils.py`，`ManyToMany.add` |
| 公开回归入口 | `python -m pytest tests/test_dictutils.py`；现有 `test_many_to_many` |
| 建议模式 | Main-driven Direct；单文件局部修正，不人为增加委派 |
| 写路径候选 | `boltons/dictutils.py`、`tests/test_dictutils.py`，正式运行前由 Host 独立确认 |
| 只读材料 | Issue 原文、固定版本实现与公开测试、LICENSE、pyproject |
| 不进入 Agent 输入 | 已合并修复、正确补丁、独立判题答案、后续 PR 解法 |

已只读检查固定版本实现与公开测试：该版本确有目标方法，方法会先创建空集合再处理值；
这支持作为修复前候选。**未执行基线复现，不能把源码检查写成实测失败。**
独立行为验收准备：无效 list/dict/set 值分别从正向与反向加入，异常后正反关系、长度与迭代保持；
合法加入及重复加入仍正确。独立判题由 Host 保存，不作为模型提示中的答案。

原 Issue JSON、原描述、固定源码/测试/许可的 connector UTF-8 捕获保存在本轮私有交付目录，
并有 SHA-256 索引；它们不是原始 Git archive 字节。公开文档仅提供链接与摘要。
未读取公开正确补丁。该选题属于已知问题的开发任务，不是独立 holdout。

下一次执行前：独立批准 Provider/预算/工作区与 Sandbox 范围；取得精确 commit 的干净检出；
核对原许可；先离线复现与确认公开测试，再冻结权限及独立验收。此文不构成执行授权。
若届时条件不具备，使用 `replay-v1-048` 或 `replay-v1-015` 的真实 Governed Coding 归档，
明确标注受控 fixture，不能冒充外部 Issue 成功。
