# v0.2.0 发布合同

Owner 已批准 main 精确推送及公共 CI。正式版本为 0.2.0；旧 v0.1.0、master、原研发分支和九个本地 archive Tags 保持不变。

发布顺序：版本与锁定依赖核对 → 独立构建/安装/启动 → 新增公开内容复核 → 仅推 main（禁用 follow-tags）→ 实际公共 CI → 默认分支 main → annotated v0.2.0 → Release。
只有实际 CI 完成全部必过条件才能进行最后三步。失败、取消、未完成或符号链接 skip 均不能记为通过。

当前产品测试保留原 155 项合同。既有 Windows 本机符号链接 skip 与旧 Owner 补验分列；不修改安全策略或弱化测试。允许下载缺少的锁定依赖，但不升级第三方版本。
原完整研发历史和未跟踪证据不变。旧公共 master 残留风险由 Owner 接受，不声称已撤回；archive Tags 不在公开范围。

本页记录发布条件，不预填远端 CI、Tag 或 Release 成功。真实结果以对应 commit 的 GitHub Actions 和 Release 为准。
[正式 Release Notes](../release-notes-0.2.0.md) · [工程结果](../evaluation.md) · [归档边界](../archive.md)。
