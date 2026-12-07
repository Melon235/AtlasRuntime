# 产品主线与发布清单

本地主线整理不等于 GitHub 已发布、全部历史风险已消失或全部门禁已通过。
核心功能与综合测评已结束，不再以 V3 / R3 / Canary 或真实外部 Issue 为发布前置条件。

## 产品范围

- 原 Git 对象库中的 `release/clean-main-v0.1` 候选；父链为已确认公共 master，未合入私有研发链。
- 中英文 README、`atlas workbench` / `atlas workbench local`、`atlas web --local-mcp`；安全默认不变。
- Trace / Context / Mode Guide / Tools & Approvals、真实只读 Replay、确定性本地 Agent + 实际 stdio MCP。
- 原 155 项产品测试全部保留；旧实验和过程报告由九个本地 annotated archive Tags 保存。
- 版本仍 0.1.0。源代码 / 静态资源有变化，新的 wheel / sdist 独立构建验收；摘要与准确构建身份保存在本地交付清单。

## 明确限制

当前 Windows 进程无法创建真实目录符号链接，该项保持 skip，门禁非零；其余测试与当前阶段结果分列，不称全绿。
旧 Owner 补验保持原身份。离线 dev 安装缓存缺 aiosqlite 0.22.1 wheel；本地复用已安装依赖不是新 CI 环境的完整安装。
锁定 app/mcp 的独立安装和工作台启动另行验证。GitHub runner 与非 Windows 平台尚未执行。
旧公共 master 的历史材料仍然可达，详见 [归档边界](../archive.md)。

## 远端操作：等待独立授权

目标是 `https://github.com/Melon235/AtlasRuntime`。核查时远端只有 master，本地 origin 是另一个本机工作树路径，不能直接假定 `git push origin main` 指向 GitHub。
Owner 授权后先只读复核远端 refs；若 main 已出现则比较祖先，不覆盖。
建议保留原 origin，添加具名 `github` remote（若同名存在先核对 URL）：

```sh
git remote add github https://github.com/Melon235/AtlasRuntime.git
git ls-remote --heads github
git push github main:main
```

以上本轮未执行。仅推送明确 main，不推所有分支或 Tags，不使用 force。
推送将触发已配置 CI，须把 CI 执行纳入授权。确认实际 CI / 安装结果后，在 GitHub 设置中将默认分支改为 main；保留旧 master，不删除、不重写。
如 main 已有不同身份，先准备差异供 Owner 决定，不自动 merge。

**现有 v0.1.0 冲突：** 远端已有 annotated Tag object `333a914a7f8315f057e3698423d1d543eabf0b72`，
指向 `af509e09594a874a279f42134c4b8f8033935872`，并非本次产品候选。
不能把新产品发布为同名 Tag，也不能无授权移动它。保持当前包版本 0.1.0，不擅自增版。
下一步由 Owner 决定新的正式版本名称及版本变更，再据实际产品提交构建、创建对应 Release Tag 和 Release。
这不是建议覆盖 v0.1.0。没有 Release Tag、Release 或 PyPI 上传在本轮执行。

全部九个 archive Tags 保持本地；如需公开某个阶段，另查其完整祖先，不能 `push --tags` / `--mirror`。
历史实测分母、STOPPED 和缺档保持；资料补齐不等于普遍模型能力提升，见 [工程结果](../evaluation.md)。
