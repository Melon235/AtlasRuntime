# 从零打开 AtlasRuntime / Quick start

Python 3.12；源码、发行名和导入名均使用现有 `atlasos`，CLI 为 `atlas`。
Windows / PowerShell 与 Linux/macOS 终端共用下面的 `uv` 命令。
正常安装直接把依赖安装进自己的 `.venv`；不使用作者机器的目录或 `.pth` 补丁。

## 1. 安装 / Install

在仓库根目录，使用已有 uv 与 Python 3.12：

```sh
uv sync --locked --python 3.12 --extra app --extra mcp
uv run --no-sync python -c "import atlasos; print(atlasos.__file__)"
uv run --no-sync atlas --help
```

首次安装通常需要网络；本轮没有联网安装。离线机器可加 `--offline`，但缓存必须完整。
`app` 提供 Workbench；轻量 `mcp` extra 提供本地 MCP SDK 及其依赖。
`tools` extra 另含可选检索模型/FAISS，不是工作台的必要条件。
`sandbox`、`evaluation`、`contextpilot` 都不是下面两个预设的必要条件。
PyWin32 由 MCP 的 Windows 依赖正常安装并处理自己的 `.pth`，无需手工共享 site-packages。

For a locked checkout, use the commands above. A first install may need registry access.
Offline installs require a populated cache. Dependencies belong in this checkout's own environment;
do not copy author-specific `.pth` files. The MCP extra does not install retrieval models.

## 2. 无凭据只读预览 / Credential-free preview

```sh
uv run --no-sync atlas workbench
```

打开 <http://127.0.0.1:8000/workbench>。默认 `preview` 只读；四模式历史案例随包提供，
不依赖私人证据盘。Overview 的示例卡仅打开 Replay。
Trace、Context、Mode Guide 均可使用；不创建真实运行，不需要 API Key 或 Docker。

Default preview is read-only. Packaged historical examples need no private evidence directory.
No Provider, Sandbox, account or container is required. Opening Replay never executes it.

## 3. 本地交互运行 / Local execution

```sh
uv run --no-sync atlas workbench local --port 8001
```

打开 <http://127.0.0.1:8001/workbench> → 工具与审批 / Tools & Approvals。
允许读取；写入先暂停，核对实际参数后选择批准或拒绝。只写本次 Run 的本地运行目录。
**本地输入会进入公开展示日志，请勿填入秘密或个人信息。**
确定性 Agent 使用真实内部执行路径与真实 stdio MCP，但没有真实 Provider 请求。
新建运行表单可使用离线 no-tools profile 观察 SSE；不要把替身回答解释为模型能力。

The deterministic Agent calls a real local stdio MCP server. Approval and rejection use existing
M3/M4/M6 contracts. Approval is a decision, not proof of execution; inspect the resulting action.
The server is a Host process, not an isolated Sandbox. Review values are public review data.
Current-process continuation is supported; cross-process approval wake/recovery is not promised.

可指定 `--runs-root <local-directory>`；默认 `~/.atlasos/workbench-preview` 或 `~/.atlasos/workbench-local`。
入口只监听 `127.0.0.1`，没有 remote-host、Provider 或 Sandbox 开关。Ctrl+C 结束本机服务。
旧 `atlas web` 仍保留原行为；其默认值适用于已配置的真实执行，首次体验请用 `atlas workbench`。

## 4. 真实运行 / Real execution — separate authorization

参阅 [Mode Guide](mode-guide.md) 和既有 [运行入口合同](../runtime-entrypoints.md)。
真实执行需要 Owner 明确批准 Provider、模型、预算、Host profile、工作区和 Sandbox 范围。
本轮没有调用真实 Provider、创建真实 Sandbox 或执行外部 Issue。
本文不提供任何预填凭据；不要把密钥放入本地输入字段或公开日志。

## 5. 打包与检查 / Packaging

```sh
uv build --offline --out-dir dist
```

需要已有构建缓存；`uv build` 未加 `--offline` 时可能访问网络。
wheel 含产品代码、静态资源与脱敏 Replay；sdist 采用明确产品路径清单，不打包历史运行目录。
独立安装验证与限制见 [发布清单](release-checklist.md)。

启动失败时先核对 `atlasos.__file__`、Python 版本和所选 extra；端口冲突可改 `--port`。
缺失资料显示 Unknown，非适用义务显示 N/A。无需重跑模型矩阵来修复安装问题。
