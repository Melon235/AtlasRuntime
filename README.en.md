<div align="center">

# AtlasRuntime

**Context-aware and Reliable Agent Runtime**

Make context handoffs, tool execution and agent collaboration inspectable and governed.

[**v0.2.0 Release**](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.2.0) · [中文](README.md) · [Quick Start](docs/product/quick-start.md) · [Engineering Case Study](docs/product/engineering-case-study.md) · [Architecture](docs/product/architecture.md)

</div>

Built on **AnyCode 0.9.0**, AtlasRuntime adds an explicit **Context Plane, trusted execution governance and an interactive Workbench** to existing agent-loop and scheduling infrastructure. It supports fixed DAGs, planned DAGs, a single Main, and dynamic delegation.

| Context handoff | Execution governance | Run explanation |
| :--- | :--- | :--- |
| Which inputs reached this node, at which version? | Was this call authorized, and which action was approved? | Which Workers actually ran, and where did failure occur? |
| ContextBlock / Ref, exact bindings, delivery evidence | Host permissions, action ledger, bound approvals | Trace, Context Inspector, read-only Replay |

<p align="center">
  <img src="docs/product/screenshots/dynamic-trace.png" alt="Workbench Trace: Main and Worker waves from an archived real Dynamic run" width="960">
</p>

*The actual Workbench: inspect a recorded real run, expand Worker waves and follow a node into its Context inputs.*

## Three engineering contributions

### 01 · Verifiable context handoffs

A completed dependency does not guarantee that the next node received the information it needs. AtlasRuntime models **execution dependencies** and **content bindings** separately. ContextBlock / ContextRef carries provenance, scope, version and digest, with task-scoped selection and stable rendering.

Context Inspector separates five evidence stages:

```text
Requested → Host granted → Resolved → Rendered → SDK delivered
```

This helps distinguish undeclared evidence, reference-resolution failures and model mistakes after successful delivery. Each stage uses its own records; missing evidence remains Unknown.

[Context model](src/atlasos/context/models.py) · [Resolution](src/atlasos/context/resolve.py) · [Rendering](src/atlasos/context/renderer.py) · [Case study](docs/product/engineering-case-study.md)

### 02 · Tool authority and human approval bound to concrete actions

Discovery, Host authorization, human approval and execution are separate decisions. Approval binds to an action and its input digest; dispatch still checks permissions and records action state. Human approval cannot override a Host denial.

The verified local stdio MCP path uses a deterministic Main to read, pause for review, **write once after approval, and dispatch no write after rejection**. The Workbench exposes the pending input and execution state.

[Action Safety Gate](src/atlasos/actions/gate.py) · [Approval coordinator](src/atlasos/approvals/coordinator.py) · [MCP acceptance tests](tests/integration/test_tool_governance_workbench.py)

### 03 · Bounded, explainable dynamic delegation

Main proposes subtasks; DelegationRouter admits them before Workers start. Explicit handoff returns their results to Main for subsequent decisions.

Trace distinguishes **proposals, admission, actual Worker waves and later Main decisions**. The real case `replay-v1-018` records **2 delegation rounds and 3 Workers**, with request-overlap evidence. Nodes link to requests, tools, context and results.

[Delegation service](src/atlasos/delegation/service.py) · [Router](src/atlasos/delegation/router.py) · [Handoff](src/atlasos/delegation/handoff.py)

## Results that support the design

A representative improvement addressed missing public inputs in the tool-free Planned path:

| Question | Observed result | Scope |
| :--- | :--- | :--- |
| Could known input-gap cases complete after the correction? | **9/10 previously failing conditions passed**, plus 2/2 positive controls | WP0 targeted diagnostics: **11/12 independent Oracle passes** |
| Could fresh Planner proposals use the evidence contract? | **12/12** parsed and admitted by the Host | Real Planner calls, no historical Proposal reuse |
| Did fixed inputs and predecessor bodies reach consumers? | **21/21 fixed-body references; 11/11 predecessor bindings** | Delivery obligations in that WP0 batch |
| Could the product install, start and pass safety checks? | **155/155 product tests**, including a real Windows directory-symlink test | v0.2.0 public CI, plus independent install and Workbench/MCP smoke |

**The task improvement is a targeted revalidation of known failures across execution identities, not a general success rate or a controlled causal estimate.** Product tests and model-task outcomes have separate denominators. [Per-condition evidence](docs/product/engineering-case-study.md) · [Release CI](https://github.com/Melon235/AtlasRuntime/actions/runs/47765986506) · [Full evaluation scope](docs/evaluation.md)

## Try it locally

With Python 3.12 and uv, run from the checkout:

```sh
uv sync --locked --python 3.12 --extra app --extra mcp
uv run --no-sync atlas workbench
```

Open **<http://127.0.0.1:8000/workbench>**. The default is read-only and needs no API key, Docker or private evidence directory. Initial installation needs an available dependency source or a complete cache.

1. **Trace**: select the Dynamic example and inspect Main, two Worker waves and actual calls.
2. **Context**: select the Planned example and follow input sources through the five-stage delivery chain.
3. **Mode Guide**: compare the four execution modes and their required inputs.

To exercise local tools and human approval:

```sh
uv run --no-sync atlas workbench local --port 8001
```

This path uses a deterministic Agent and real local stdio MCP, with no Provider or Sandbox calls. Configured real execution uses [`atlas web` / `atlas run`](docs/runtime-entrypoints.md). Local review inputs are visible in the UI; do not enter secrets.

<details>
<summary><strong>Context Inspector and human approval screenshots</strong></summary>

![Context Inspector: separately recorded request, authorization, resolution, rendering and delivery](docs/product/screenshots/context.png)

![Tools & Approvals: inspect a bound action and review its execution](docs/product/screenshots/approval.png)

</details>

## Four modes, shared engineering foundations

| Mode | Decomposition owner | Topology determined | Fits | Real Replay |
| :--- | :--- | :--- | :--- | :--- |
| **Static DAG** | User / Host | Before execution | Known repeatable workflows | `replay-v1-048` |
| **Planned DAG** | Planner, validated by Host | Frozen before execution | Tasks decomposable up front | `replay-wp0-075` |
| **Direct** | One Main | During execution | Single-agent tasks | `replay-v1-004` |
| **Dynamic** | Main proposal, Router admission | On-demand delegation | Emerging subtasks | `replay-v1-018` |

Choose by task structure and coordination cost. Static needs manual planning; Planned adds a planning call; Dynamic adds delegation and aggregation. See the [Mode Guide](docs/product/mode-guide.md) for actual entry points and boundaries.

## From design to source

```mermaid
flowchart LR
    Task[Software engineering task] --> Mode[Static / Planned / Direct / Dynamic]
    Mode --> Native[AnyCode execution foundation]
    Context[Atlas Context Plane<br/>Select / Authorize / Bind / Render] <--> Native
    Native --> Governance[Atlas execution governance<br/>Permissions / Action state / Approvals]
    Governance --> Tools[Tools / MCP / Sandbox adapters]
    Native -.Run events.-> UI[Workbench<br/>Trace / Context / Mode Guide]
    Context -.Delivery evidence.-> UI
    Governance -.Action and approval state.-> UI
```

*Conceptual responsibilities. Context Plane integration varies by entry point; Main's native message history remains distinct.*

| Responsibility | Ownership |
| :--- | :--- |
| Agent Loop, native DAG Scheduler, ToolRegistry / ToolExecutor | AnyCode 0.9.0 |
| Explicit Context Plane, trusted authorization, scoped Workers, shared budget, bound actions and approvals | AtlasRuntime |
| Workbench, Trace Analyzer, Context Inspector, Mode Guide, safe Replay | AtlasRuntime |
| Model services, Sandbox infrastructure, MCP protocol and SDK | Third-party integrations |

[Architecture](docs/product/architecture.md) · [Attribution](docs/anycode-delta.md) · [Case study](docs/product/engineering-case-study.md) · [Evaluation](docs/evaluation.md) · [Boundaries](docs/limitations.md)

---

**Python 3.12 · FastAPI · SSE · MCP · OpenSandbox integration**
Distribution/import `atlasos`, CLI `atlas`. [v0.2.0 released](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.2.0). [MIT License](LICENSE).
