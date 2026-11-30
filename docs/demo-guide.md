# Workbench demo

English | [中文项目首页](../README.zh-CN.md)

The walkthrough runs AtlasRuntime's deterministic Provider against a disposable Git workspace in real OpenSandbox. It uses no external model requests. The fixture exercises the coding workflow with predictable tool calls. Model quality is outside the demo's scope.

## Prepare the environment

Use Python 3.12+, Git, Docker, and a loopback OpenSandbox server. Follow the [local OpenSandbox setup](stages/opensandbox-local.md), then run these commands in the repository root on Windows.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[app,sandbox]"
docker build -t atlas-uat-python:3.12 experiments/fixtures/uat_image
curl.exe --fail --noproxy "*" http://127.0.0.1:8080/health
```

Create fresh disposable Git repositories. The existence check protects earlier demo work.

```powershell
$demoRoot = Join-Path (Split-Path -Parent $PWD.Path) 'atlas-demo-workspaces'
if (Test-Path -LiteralPath $demoRoot) { throw "Choose a fresh demo root" }
foreach ($name in 'demo-direct', 'demo-dynamic') {
    $workspace = Join-Path $demoRoot $name
    New-Item -ItemType Directory -Path (Join-Path $workspace 'solution') | Out-Null
    Set-Content -LiteralPath (Join-Path $workspace 'solution/answer.txt') -Value 'Initial delivery note' -Encoding utf8
    git -C $workspace init
    git -C $workspace config core.autocrlf false
    git -C $workspace add -- solution/answer.txt
    git -C $workspace -c user.name='AtlasRuntime Demo' -c user.email=demo@example.invalid commit -m 'Demo baseline'
}
$env:ATLASOS_WORKSPACE_ROOTS = $demoRoot
$env:ATLASOS_SANDBOX_ENDPOINT = '127.0.0.1:8080'
$env:NO_PROXY = "127.0.0.1,localhost,$env:NO_PROXY"
$env:ATLASOS_DETERMINISTIC_DELAY = '2.5'
.\.venv\Scripts\atlas.exe web --provider deterministic --host 127.0.0.1 --port 8871 --runs-root .atlas-demo/runs
```

## Direct coding and Apply

1. Open [the local Workbench](http://127.0.0.1:8871), choose `main_direct` and workspace `demo-direct`, enable interactive review, enter “Update the demo delivery note,” and submit.
2. Follow the SSE events and inspect Patch Review. The predetermined run updates `solution/answer.txt`. Read the diff and record its digest before selecting Apply in the disposable workspace.
3. Confirm the result with `git -C (Join-Path $demoRoot 'demo-direct') diff -- solution/answer.txt`, `git -C (Join-Path $demoRoot 'demo-direct') diff --cached`, and `git -C (Join-Path $demoRoot 'demo-direct') rev-parse HEAD`. Applying a reviewed patch changes the worktree. The index stays empty and HEAD remains at the baseline.
4. For the corresponding CLI run, use a fresh checkout of the disposable Direct demo and the same environment variables.

```powershell
.\.venv\Scripts\atlas.exe run "Update the demo delivery note" --mode main_direct --workspace demo-direct --interactive --provider deterministic --budget 100000 --runs-root .atlas-demo/runs
```

## Dynamic delegation and Reject

Choose Dynamic and `demo-dynamic`, enable interactive review, and allow creation of `solution/alpha.txt`, `solution/beta.txt` and `solution/integration.txt`. Submit “Delegate the two demo notes and integrate their results.” Watch Host admission, the two Workers, and the Main's integration output. Review the diff and select Reject. Check that `git -C (Join-Path $demoRoot 'demo-dynamic') status --short` is empty.

## Historical Replay

Open the Replay link in Workbench and select a recorded run. Its timeline, Context / Resources, and Provider Requests are separate evidence views. To serve an existing run directory without allowing live tasks, use a separate port.

```powershell
.\.venv\Scripts\atlas.exe web --read-only --host 127.0.0.1 --port 8872 --replay-roots "demo=.atlas-demo/runs"
```

The recorded real-model screenshots below use an existing release verification artifact. That optional dataset is separate from the deterministic walkthrough.

## Actual screenshots

| Screenshot | Source and result |
|---|---|
| [01 Workbench overview](assets/demo/01-workbench-overview.png) | Deterministic Demo, local task form and disposable workspace. |
| [02 Direct coding](assets/demo/02-direct-coding.png) | Deterministic Demo, Direct file write and actual event stream. |
| [03 Multi-agent](assets/demo/03-multi-agent.png) | Deterministic Demo, Host admitted two Workers and Main integrated their artifacts. |
| [04 Patch Review](assets/demo/04-patch-review.png) | Deterministic Demo, unified diff captured before Apply. |
| [05 Apply result](assets/demo/05-apply-result.png) | Deterministic Demo, patch applied with Git HEAD and index unchanged. |
| [06 Historical Replay](assets/demo/06-replay.png) | Deterministic Demo, recorded Dynamic execution and Worker lanes. |
| [07 Context / Resources](assets/demo/07-context-resources.png) | Recorded Real-model Execution, original failed run and observed usage. |
| [08 Provider request trace](assets/demo/08-provider-trace.png) | Recorded Real-model Execution, 12 completed requests under the same original failed run. |

The actual Direct run `app-ba35265cdb63` completed and applied a reviewed patch. Dynamic `app-6410b5b923c2` completed with two Workers and its patch was rejected. H4 `app-3d4a385eb4fc` retains its original failed status. [Screenshot manifest](assets/demo/manifest.json)
