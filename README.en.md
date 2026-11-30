# AtlasRuntime

**A Context-aware and Reliable Agent Runtime for Software Engineering Workflows**

[简体中文](README.md) | English

[![Version v0.1.0](https://img.shields.io/badge/version-v0.1.0-225a9e)](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.1.0)
[![MIT License](https://img.shields.io/badge/license-MIT-267567)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-346796)](pyproject.toml)

**From agent execution to governed software delivery.**

![AtlasRuntime Workbench task submission with a disposable Git workspace and the deterministic provider](docs/assets/demo/01-workbench-overview.png)

*Deterministic Demo · Actual Workbench with OpenSandbox and a disposable Git workspace.*

## Overview

AtlasRuntime is the public project name. The Python package `atlasos` and CLI `atlas` are retained for compatibility.

AtlasRuntime adds an explicit Context Plane, trusted execution, selective delegation, and a reviewable delivery workflow to [AnyCode 0.9.0](https://github.com/Quantlix/anycode). AnyCode supplies the agent loop, task lifecycle, DAG scheduler, checkpoints, and provider interfaces. AtlasRuntime builds on those interfaces with context selection, tool and permission controls, resource accounting, and execution evidence.

The project has **two cores**—Context Engineering and Reliable Execution—and **one extension**, Adaptive Delegation. Its product layer comprises a Web Workbench, CLI, API, Patch Review, and Historical Replay. The implementation uses **Python, AnyCode, FastAPI, OpenSandbox, SQLite, DeepSeek API, MCP, and SSE**.

## Engineering challenges

| Challenge | Engineering impact |
|---|---|
| Context growth | Code, tool outputs, and conversation history accumulate across requests. |
| Cache stability | Completion order and historic rewrites can change bytes a provider might reuse. |
| Collaboration | Parallel workers create context, coordination, and integration costs. |
| Execution authority | Model tool arguments need trusted identity, path checks, and observed outcomes. |
| Observability | A final reply cannot establish what ran, how usage settled, or whether the output met the task. |
| Controlled delivery | A sandbox change needs a review boundary before it reaches the original Git worktree. |

## Design objectives

Give each task an explicit, versioned context and deterministic rendering. Keep transforms optional and preserve original artifacts behind scoped references. Use host-controlled delegation, shared budgets, and a durable record of execution. Let users run tasks inside an actual sandbox, review and apply a patch, and inspect recorded evidence through Web and CLI entry points. Evaluate deliverables independently.

## System architecture

![AtlasRuntime architecture showing Workflow, Coding and Main-driven entry points and the coding execution boundary](docs/assets/architecture.svg)

Workflow uses the explicit task-scoped Builder and stable renderer. Coding supports that Builder as an opt-in. Main-driven Direct and Dynamic use the upstream task-prompt builder; Dynamic exposes host-controlled delegation. The tool, sandbox, and patch stages shown in the diagram apply to the relevant coding paths. See the [execution-path matrix](docs/mechanism-registry.md) and [diagram source](docs/assets/architecture.mmd).

## Six technical contributions

### 1. Context and tool engineering

**Problem.** Dependency outputs need deterministic organization and large tool catalogs increase tool-schema overhead.

**Design and implementation.** A versioned `ContextStore` holds `ContextBlock` values typed by `ContextKind`; `ContextRef` resolves specific versions. `AtlasTaskPromptBuilder` composes the `TaskScopedSelector` with `StablePromptRenderer`. Selection covers the current task and direct dependencies. Rendering fixes order, task IDs, versions and delimiters, and records layout, full-prompt and stable-prefix fingerprints. Identity is the default transform; optional ContextPilot uses its external dedup backend. Workflow can opt in to locality placement, using dependencies, capability constraints and a planned handoff/load cost. Explicit Workflow recovery validates an AnyCode checkpoint and compatibility manifest, rebuilds the store and refs, and checks layout and prompt equivalence.

The Tool Catalog separates the native tool surface from keyword or semantic search and `dispatch_action` disclosure, including MCP. Structured handoff stores scoped artifacts behind a bounded preview and paged, producer/consumer-authorized retrieval. Optional Ingress Offloading and experimental Rolling-2 preserve original results with SHA-256 and run/task authorization via `history.read`. Both are off by default. ContextPilot Batch Reorder is historical.

**Evidence and trade-off.** Stable rendering survives completion-order inversion for fixed content. The context instruments record provider input/output and cache hit/miss, peak/cumulative tokens, fingerprints, mapped bytes, reference reads and archive checks where available. Logical locality and stable bytes offer verifiable properties; provider cache reuse and task-success gains remain workload-dependent. Workflow recovery applies to the explicit Workflow API. [Design baseline](docs/design-baseline.md) · [Context evidence](docs/evaluation-contract.md)

### 2. Multi-agent orchestration

**Problem.** A plausible decomposition can still waste budget or produce pieces that are hard to integrate.

**Design and implementation.** Workflow and the evaluation runner support static DAGs. Main-driven Dynamic accepts trusted proposals through `delegate_tasks`. The host router decides admission; placement assigns capable workers on its applicable Workflow path; the Context Plane selects task inputs. Scoped workers run with bounded concurrency and structured handoffs for the Main to integrate.

```mermaid
flowchart LR
    M[Main Agent] --> D[delegate_tasks] --> R[Host Router]
    R -->|DIRECT| I[Main continues]
    R -->|DELEGATE| W[Scoped Workers]
    W --> S[Shared Sandbox] --> H[Structured handoff]
    H --> I --> V[Verification / review]
```

**Evidence and trade-off.** The deterministic Workbench demo admitted two concurrent children and exported their files plus the Main's integration file. Early live routing studies and the Main-driven demo answer different questions. Neither provides a general multi-agent advantage. [Delegation evidence](docs/evaluation-summary.md) · [Demo guide](docs/demo-guide.md)

![Dynamic Workbench run with router admission, two workers and handoff references](docs/assets/demo/03-multi-agent.png)

*Deterministic Demo · Two workers completed and returned references to the Main.*

### 3. Execution governance

**Problem.** A model-proposed call or patch needs independent authority before it can cause effects.

**Design and implementation.** `ScopedWorkerFactory` creates a trusted `ExecutionContext`; capability and Ownership constrain access. `ActionSafetyGate` produces `ALLOW`, `DENY`, or `REQUIRE_HUMAN` against policy and observed identity. Sandbox binding isolates the worktree. Patch Review checks the original Git snapshot and patch digest before a human can Apply or Reject; drift is surfaced as a conflict.

```mermaid
flowchart LR
    C[Tool call] --> I[Trusted worker + Ownership] --> G[Action Safety Gate]
    G -->|DENY| B[Record refusal]
    G -->|REQUIRE_HUMAN| H[Approval gate]
    G -->|ALLOW| E[Durable ledger + sandbox execution]
    H -->|Approved| E
    E --> P[Patch Review] --> A[Apply or Reject]
```

**Evidence and trade-off.** The historical control-plane check recorded 15 allowed, 1 denied and 8 human-gated requests, with zero gate bypasses in that sample. The Direct demo applied one reviewed worktree edit and preserved the Git HEAD and index. These checks cover measured policy paths. [Verification evidence](docs/evaluation-summary.md) · [Demo guide](docs/demo-guide.md)

![Actual unified diff with Apply and Reject controls before application](docs/assets/demo/04-patch-review.png)

*Deterministic Demo · Unified diff and explicit Apply/Reject in the actual product.*

### 4. Resource management

**Problem.** Parallel workers can independently reserve more tokens than one run should spend.

**Design and implementation.** `RunBudgetState` shares a budget across workers. Each provider request is admitted against an estimated reservation and reconciled with reported usage. Turn limits and the audit ledger differentiate measured exhaustion, unknown usage, and integrity errors.

**Evidence and trade-off.** The formal context ablation reconciled 382 completed requests and about 7.73 million system tokens. Estimates guard admission; reported usage drives settlement. The budget is an estimate-based execution limit. [Evaluation contract](docs/evaluation-contract.md)

### 5. Reliability and observability

**Problem.** A tool error may leave an external effect uncertain, while a successful model reply can still yield an incorrect artifact.

**Design and implementation.** The SQLite action ledger preserves action identity, request/result digests, status, and idempotency. Known pre-execution errors and observed no-mutation outcomes carry different semantics from unknown effects, which stop automatic retry. Provider Request Journal, trajectory events, and an independent Oracle preserve separate resource, execution, and correctness evidence.

**Evidence and trade-off.** Historical Replay reads recorded runs and distinguishes unknown fields from measured zero. Workflow checkpoint recovery is explicit. Ordinary coding runs retain execution evidence and review records with their documented recovery boundaries. [Runtime entry points](docs/runtime-entrypoints.md) · [Demo guide](docs/demo-guide.md)

### 6. Product architecture

**Problem.** A useful coding runtime needs an inspectable path from a user task to a Git change.

**Design and implementation.** Workbench, CLI, and API share ApplicationService. Choose Workflow, Coding, Main-driven Direct, or Dynamic as applicable. The live view projects SSE, worker and tool events, and resource counters. The sandbox export becomes a Unified Diff with Apply, Reject, and conflict detection. Historical Replay exposes timelines, context/resource pages and the provider journal.

**Evidence and trade-off.** Actual OpenSandbox demos completed Direct and Dynamic. Direct Apply changed the disposable workspace as reviewed; Dynamic rejection left its original workspace clean. The historical provider trace retains the real terminal run status. [All eight screenshots and walkthrough](docs/demo-guide.md)

![Historical replay of the recorded Dynamic execution with worker lanes and admitted tool events](docs/assets/demo/06-replay.png)

*Deterministic Demo · Historical Replay displays the recorded execution and worker lanes.*

## Engineering highlights

**Situation.** Coding agents accumulate context, multiply coordination costs, and can cause external effects that are hard to audit. **Task.** Build a structured, governed delivery runtime on an existing agent framework. **Action.** Implement explicit context selection and rendering, on-demand tools and artifact handoff, host-controlled delegation, scoped sandbox execution, shared budgets, and Patch Review. **Result.** Deliver an inspectable runtime with a reproducible demo and separately measured engineering trade-offs.

| Evidence | Observed result and scope |
|---|---|
| Stable rendering | Identical layout under inverted completion order; identical fingerprints with identical content. [Stage 2](docs/stages/02-context-runtime-notes.md) |
| Exact-duplicate transform | In one warm-cache workload, provider prompt tokens fell from 19,868 to 18,372, and cache misses from 924 to 836 (−9.52%). [Stage 3](docs/stages/03-contextpilot-notes.md) |
| Progressive tool disclosure | Tool-surface prompt tokens fell from 2,599 to 1,399 (−46.2%) in a schema microbenchmark. [Evidence summary](docs/evaluation-summary.md) |
| Context ablation | 12 valid cells, 382 real requests, and about 7.73M system tokens. A fixed deterministic trace reduced mapped JSON by 18.15% with the same patch and Oracle. The real runs exposed cache, retrieval, and correctness trade-offs, so both mechanisms remain default-off. [Evaluation contract](docs/evaluation-contract.md) |

## Quick start

```powershell
git clone https://github.com/Melon235/AtlasRuntime.git
cd AtlasRuntime
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[app,sandbox]"
.\.venv\Scripts\atlas.exe --help
```

For a zero-paid, isolated demo, [start local OpenSandbox and prepare a disposable workspace](docs/demo-guide.md). Then launch Workbench and visit [localhost:8871](http://127.0.0.1:8871).

```powershell
.\.venv\Scripts\atlas.exe web --provider deterministic --host 127.0.0.1 --port 8871 --runs-root .atlas-demo/runs
```

Choose `main_direct` and the clean demo workspace, enable review, and open Historical Replay from the finished run. The [demo guide](docs/demo-guide.md) includes the matching Direct CLI command, Dynamic's allowed paths, and a read-only replay command. Optional DeepSeek inference uses `.env.example` and may incur charges.

## Repository layout

| Path | Responsibility |
|---|---|
| `src/atlasos/context/`, `placement/`, `durability/` | Versioned context, selection, rendering, placement and recovery |
| `src/atlasos/tools/`, `delegation/` | Tool surface, dispatch, routing and handoff |
| `src/atlasos/actions/`, `ledger/`, `sandbox/` | Authorization, idempotency and isolated execution |
| `src/atlasos/metrics/`, `trajectory/`, `app/` | Resource observations, trace evidence, CLI and Workbench |
| `experiments/`, `tests/`, `docs/` | Evaluation, verification and documentation |

## Release and license

[Release v0.1.0](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.1.0) · [Changelog](CHANGELOG.md) · [Architecture contract](docs/architecture-design-contract.md) · [Portfolio](docs/portfolio.md)

AtlasRuntime's original code is available under the [MIT License](LICENSE). Dependency attribution and license terms are listed in [THIRD_PARTY.md](THIRD_PARTY.md).
