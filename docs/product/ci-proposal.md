# 公共产品 CI

本地配置为 [ci.yml](../../.github/workflows/ci.yml)，远端尚未执行。Windows + Python 3.12，依赖由 `uv.lock` 锁定，uv bootstrap 为 0.13.6。

```sh
uv sync --locked --python 3.12 --extra app --extra mcp --extra dev --extra sandbox
uv run --no-sync python tools/public_ci.py quality --output public-checks/quality
uv run --no-sync python tools/public_ci.py tests --output public-checks/tests
uv build --out-dir public-checks/dist
```

输出目录必须尚不存在。离线机器给安装 / 构建加 `--offline`，缓存缺失则失败，不能改锁定版本或假称安装成功。

当前产品树执行 Ruff、格式和 Pyright（src / tests）。原 20 文件历史质量合同保存在开发归档；文件不属于 main 当前树，公共 CI 不声称核验它们，也不扩大风格排除。
`tools/public_ci.py` 仅抽取既有隔离环境和网络阻断辅助函数，不导入完整 release_gate 或历史评测器。
13 个 selector 保留原 155 项产品测试：CLI、Workbench / SSE、Trace / Context、Replay 安全、MCP、审批、Workflow、Context 授权、Router 及门禁负控。
必要测试助手来自原测试的最小依赖闭包，断言不弱化；受控 CSV 测试样本不是历史正式 Oracle 参考解。

保留精确收集 ID、setup / call / teardown、JUnit、日志、命令和环境身份。
失败、错误、空收集、缺阶段、xfail 或 skip 返回非零。Windows 符号链接 skip 单列，旧 Owner 补验不替代当前执行。
服务连接被阻断、凭据不继承；真实本地 stdio MCP 允许。无 Provider / OpenSandbox / 正式 Claim。

wheel 在独立环境安装锁定 app/mcp 依赖，再由 `tests/browser/package-smoke.py` 启动两个 Workbench 入口，检查资源、只读拒绝和真实 MCP 批准 / 拒绝。
只上传诊断日志、JUnit 和摘要，不上传账本、消息、浏览器 profile 或安装环境。
工作流监听 main / master push 与 pull_request，权限 contents:read，无部署和发布步骤。
推送会触发远端 CI，仍须 Owner 单独授权。

类型检查覆盖 Sandbox 适配源码，因此 CI 安装已锁定的 sandbox SDK extra。安装 SDK 不授权或执行 Sandbox 操作；离线服务连接阻断保持。原缺少 SDK 的 CI 失败记录不改写。
