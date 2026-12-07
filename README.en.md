# AtlasRuntime

AtlasRuntime is a context-aware agent runtime for software engineering, with governed execution, adaptive delegation, and built-in observability.

[中文](README.md) · [Quick Start](docs/product/quick-start.md) · [Architecture](docs/product/architecture.md) · [Mode Guide](docs/product/mode-guide.md)

Built on **AnyCode 0.9.0**. Context Engineering and Reliable Execution are equal cores; Adaptive Delegation is a bounded extension.

## Quick start

With Python 3.12 and uv, run from the checkout:

```sh
uv sync --locked --python 3.12 --extra app --extra mcp
uv run --no-sync atlas workbench
```

Open <http://127.0.0.1:8000/workbench>. The default is read-only and needs no API key, Docker or private evidence directory.
A first installation may need network access; offline installation requires a complete cache.

```sh
uv run --no-sync atlas workbench local --port 8001
```

Local execution uses a deterministic Agent and a real stdio MCP server: read, pause for review, write once after approval, dispatch nothing after rejection.
It uses no real Provider or Sandbox. Local review input is visible in the UI; do not enter secrets or personal data.
Configured real execution remains available through `atlas web` / `atlas run`; see [entry points](docs/runtime-entrypoints.md).

## Capabilities

- **Context Engineering**: explicit blocks and references, task-scoped selection, exact versions and digests, authorization and stable rendering.
- **Agent Orchestration**: Static DAG, Planned DAG, Main-driven Direct and Main-driven Dynamic.
- **Reliable Execution**: scoped workers, shared budget, action safety, durable action state, Sandbox binding and trusted approval continuation.
- **Adaptive Delegation**: Main proposals, Router admission, bounded Worker waves and structured handoff.
- **Tool Governance / Human-in-the-loop**: discovery grants no authority; approval cannot override Host denial and is not proof of execution.
- **Observability**: inspect actual execution, context delivery and evidence gaps through the Workbench.

## Workbench

Overview selects runs. Trace shows nodes, requests, tools, Worker waves and observable failure stages.
Context independently displays Requested → Host granted → Resolved → Rendered → SDK delivered.
Mode Guide explains inputs and real entry points. Tools & Approvals shows bound actions and review state.
Node details reuse recorded usage, cost and duration; there is no separate Token Analyzer.

![Actual Dynamic Worker waves in Historical Replay](docs/product/screenshots/dynamic-trace.png)

![Bound local MCP action and human approval](docs/product/screenshots/approval.png)

Historical Replay and Deterministic Execution are distinct. Live Execution requires actual Provider execution evidence;
configuration alone does not prove a live request. Missing provenance stays Unknown. N/A means the obligation does not apply.

## Four runtime modes

| Mode | Who determines the topology? | Fits | Cost / limit |
|---|---|---|---|
| Static DAG | User / Host before execution | Known repeated workflows | Manual planning |
| Planned DAG | Planner, then Host validation and freezing | Tasks decomposable before execution | Extra Planner call; plan quality |
| Main-driven Direct | One Main loop | Single-agent tasks | Main maintains the task state |
| Main-driven Dynamic | Main and Router during execution | Emerging subtasks | Coordination; may never delegate |

Scheduling edges are not content bindings. Logical parallelism is not observed concurrency.
No mode is claimed universally superior; manual Static planning is not included in model costs.

## Architecture and ownership

AnyCode owns the native Agent Loop, AgentRunner, DAG scheduler, ToolRegistry / ToolExecutor and native state facilities.
AtlasRuntime adds the Context Plane, trusted authorization, durable action state, governed handoff and observability.
It does not claim ownership of upstream execution infrastructure, models, the MCP protocol or Sandbox technology.
See the [architecture diagram](docs/product/architecture.md), [design contract](docs/architecture-design-contract.md) and [attribution](docs/anycode-delta.md).

## Engineering results and limits

All four modes have repeated real success paths. WP0 passed the independent Oracle in 11 of 12 targeted diagnostic conditions:
9/10 known-gap cases and 2/2 positive controls. Exact evidence delivery, multi-wave Dynamic delegation and governed Coding have named evidence.
These results do not establish a general success rate or net Context Token / cost savings.

The original 114-condition plan was covered across versions and batches. Final Core V1 and V2 are STOPPED;
a full same-version matrix is incomplete. Local MCP acceptance used a deterministic Main, and cross-process automatic approval wake is unverified.
The external GitHub Issue is prepared, not solved. See [evaluation](docs/evaluation.md) and [limitations](docs/limitations.md).

## Documentation and version

- [Install and use](docs/product/quick-start.md) · [Runtime entry points](docs/runtime-entrypoints.md)
- [Design contract](docs/architecture-design-contract.md) · [Mode Guide](docs/product/mode-guide.md)
- [Product CI](docs/product/ci-proposal.md) · [Release checklist](docs/product/release-checklist.md)
- [Archive policy](docs/archive.md) · [Documentation index](docs/README.md)

Package version **0.1.0**, distribution/import `atlasos`, CLI `atlas`. [MIT License](LICENSE).
Local main preparation is not a remote release. Existing release tags remain unchanged.
