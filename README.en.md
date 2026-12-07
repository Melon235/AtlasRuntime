<div align="center">

# AtlasRuntime

**Context-aware and Reliable Agent Runtime**

A runtime for software engineering agents, with explicit context, governed actions and adaptive collaboration.

[![Version v0.2.0](docs/assets/architecture/version.svg)](https://github.com/Melon235/AtlasRuntime/releases/tag/v0.2.0)
[![Public product CI](https://github.com/Melon235/AtlasRuntime/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Melon235/AtlasRuntime/actions/workflows/ci.yml)
[![MIT License](docs/assets/architecture/license.svg)](LICENSE)

[中文](README.md) · [Features](#core-features) · [Architecture](#system-architecture) · [Quick Start](#quick-start) · [Documentation](#documentation)

</div>

Built on **AnyCode 0.9.0**, AtlasRuntime adds two engineering cores — **Context Engineering** and **Reliable Execution** — with **Adaptive Delegation** as a bounded extension. [Upstream attribution](docs/anycode-delta.md).

## Core Features

| Capability | What it provides |
| :--- | :--- |
| **Multi-mode Agent Orchestration** | Fixed DAGs, planned DAGs, a single Main and dynamic delegation for different task structures. |
| **Context Engineering** | Versioned blocks and refs, task-scoped selection and deterministic rendering organize agent inputs. |
| **Adaptive Delegation** | Main proposes work on demand; the Router admits bounded, scoped Workers. |
| **Reliable Execution** | Trusted permissions, durable action state and a shared run budget govern execution. |
| **Sandbox Execution** | OpenSandbox integration supports bound workspaces, governed coding and artifact verification. |
| **MCP Integration** | Host-configured MCP tools use the same discovery, disclosure and governed dispatch path. |
| **Human-in-the-loop** | Human decisions bind to concrete actions and input digests, with permissions rechecked before dispatch. |
| **Agent Observability** | Inspect linked traces, context evidence, tools, approvals and safe Replay in the Workbench. |

## System Architecture

Applications enter through four execution modes. The two Atlas cores govern context and action state around AnyCode execution, with shared observation in the Workbench.

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/system-architecture.svg">
  <img src="docs/assets/architecture/system-architecture.svg" alt="System architecture: two Atlas cores, AnyCode foundation and infrastructure adapters" width="800">
</picture>

Context integration is entry-point specific: Workflow uses scoped selection and stable rendering; explicit graphs use frozen bindings; Main keeps native history. [Actual entry points](docs/runtime-entrypoints.md).

## Execution Modes

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/execution-modes.svg">
  <img src="docs/assets/architecture/execution-modes.svg" alt="Static, Planned, Direct and Dynamic execution structures" width="800">
</picture>

| Mode | Best fit | Execution structure |
| :--- | :--- | :--- |
| **Static DAG** | Known, repeatable workflows | User / Host defines a fixed graph |
| **Planned DAG** | Automatic decomposition before execution | Planner proposes; Host validates and freezes |
| **Main-driven Direct** | Tasks handled by one agent | Main owns the model / tool loop |
| **Main-driven Dynamic** | Subtasks discovered during execution | Main proposes; Router admits bounded waves |

[Mode Guide](docs/product/mode-guide.md) covers inputs, supported entry points and real Replay examples.

## Key Engineering Innovations

### 01. Structured Context Plane

Separate logical context from physical prompts. Versioned ContextBlock / ContextRef records retain provenance, scope and digest; the Store holds content, the Selector chooses membership, and the Renderer controls layout. Execution dependencies and content bindings remain distinct, with access tied to trusted consumers.

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/context-plane.svg">
  <img src="docs/assets/architecture/context-plane.svg" alt="Structured Context Plane" width="800">
</picture>

[Context model](src/atlasos/context/models.py) · [Selection](src/atlasos/context/selectors.py) · [Resolution](src/atlasos/context/resolve.py)

### 02. Selective Delegation & Dual-channel Handoff

Separate delegation admission, execution and handoff. The Router checks Main proposals; Workers run within identity, permission and concurrency boundaries. Bounded summaries and durable references return results to Main for on-demand reads and subsequent decisions.

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/dynamic-delegation.svg">
  <img src="docs/assets/architecture/dynamic-delegation.svg" alt="Selective Delegation & Dual-channel Handoff" width="800">
</picture>

[Delegation](src/atlasos/delegation/service.py) · [Handoff](src/atlasos/delegation/handoff.py)

### 03. Governed & Durable Execution

Agents propose actions; the Host retains execution authority. ActionSafetyGate distinguishes allow, human review and denial. The Action Ledger records stable identity and outcomes, shared budgets gate requests, approvals bind to inputs, and uncertain side effects remain explicit.

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/governed-execution.svg">
  <img src="docs/assets/architecture/governed-execution.svg" alt="Governed & Durable Execution" width="800">
</picture>

[Safety gate](src/atlasos/actions/gate.py) · [Shared budget](src/atlasos/budget.py) · [Approval](src/atlasos/approvals/coordinator.py)

### 04. Validated Plan-to-DAG Compilation

Turn probabilistic planning into a typed Plan IR. Host validation checks topology, capabilities and evidence declarations; compilation freezes trusted task specifications, identities and content bindings for the existing scheduler. Invalid plans are rejected before Workers start.

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/plan-compilation.svg">
  <img src="docs/assets/architecture/plan-compilation.svg" alt="Validated Plan-to-DAG Compilation" width="800">
</picture>

[Plan IR](src/atlasos/planning/ir.py) · [Validator](src/atlasos/planning/validator.py) · [Compiler](src/atlasos/planning/compiler.py)

### 05. Context Optimization Before Injection

Optimize membership and organization before injection: task selection, optional exact deduplication, stable prefixes and progressive tool disclosure. Identity is the default transform; ContextPilot deduplication is opt-in. These mechanisms compose at their own integration seams, while Main retains native message history.

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/context-optimization.svg">
  <img src="docs/assets/architecture/context-optimization.svg" alt="Context Optimization Before Injection" width="800">
</picture>

[Transform](src/atlasos/context/transform.py) · [Renderer](src/atlasos/context/renderer.py) · [Tool runtime](src/atlasos/tools/runtime.py)

### 06. Evidence-based Agent Observability

Link Run, Node and Request identities to context-delivery evidence so execution can be traced back to actual inputs. Requested, Granted, Resolved, Rendered and SDK Delivered are evaluated independently: missing records stay Unknown rather than being inferred from references or successful answers.

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/context-delivery.svg">
  <img src="docs/assets/architecture/context-delivery.svg" alt="Evidence-based Agent Observability" width="800">
</picture>

[Observability API](docs/product/architecture.md) · [Evidence cases](docs/product/engineering-case-study.md)

## Engineering Results

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/engineering-results.svg">
  <img src="docs/assets/architecture/engineering-results.svg" alt="WP0 targeted outcomes and v0.2.0 product acceptance" width="800">
</picture>

WP0 revalidated known input-gap conditions across execution identities; it is not a population success rate or a controlled causal estimate. Delivery obligations and product tests use separate denominators.

<picture>
  <source media="(max-width: 600px)" srcset="docs/assets/architecture/mobile/mechanism-results.svg">
  <img src="docs/assets/architecture/mechanism-results.svg" alt="Scoped historical results for tool disclosure, optional deduplication and locality placement" width="800">
</picture>

Historical mechanism studies: M1 tool-surface microbenchmark, E2 exact-duplicate input workload, E3 offline locality plan. These are not current-product end-to-end cost or latency claims; cache effects vary by workload.

- **Dynamic:** 2 real delegation rounds, 3 Workers and observed request overlap (`replay-v1-018`).
- **Local MCP:** one write after approval; zero write dispatch after rejection, using a deterministic Main.

[Per-condition evidence](docs/product/engineering-case-study.md) · [Mechanism baselines and source identities](docs/product/mechanism-evidence.md) · [Release CI](https://github.com/Melon235/AtlasRuntime/actions/runs/47765986506)

## Workbench

**Trace Analyzer** — inspect actual Worker waves and request overlap in a real archived run.

![Dynamic Trace: real first parallel Worker wave](docs/assets/screenshots/trace-focus.png)

**Context Inspector** — inspect each delivery stage, including independently missing evidence.

![Context Inspector: requested, granted, resolved, rendered and delivered](docs/assets/screenshots/context-focus.png)

**Tools & Approvals** — review the exact local action before making a human decision.

![Tools and Approvals: pending action review](docs/assets/screenshots/approval-focus.png)

[Original screenshots and crop provenance](docs/assets/screenshots/README.md). Screenshots are cropped from the actual product; original states are unchanged.

## Quick Start

With Python 3.12 and uv, run from the checkout:

```sh
uv sync --locked --python 3.12 --extra app --extra mcp
uv run --no-sync atlas workbench
```

Open **<http://127.0.0.1:8000/workbench>**. The default is read-only, with no API key, Docker or private evidence needed. Initial installation needs a dependency source or a complete cache.

For interactive local tools and human approval:

```sh
uv run --no-sync atlas workbench local --port 8001
```

This uses a deterministic Main with real local stdio MCP, without Provider or Sandbox calls. For configured live execution, see [Quick Start](docs/product/quick-start.md) and [entry points](docs/runtime-entrypoints.md).

## Documentation

| Start | Understand | Verify |
| :--- | :--- | :--- |
| [Quick Start](docs/product/quick-start.md) | [Architecture](docs/product/architecture.md) | [Engineering cases](docs/product/engineering-case-study.md) |
| [Mode Guide](docs/product/mode-guide.md) | [Context design](docs/design-baseline.md) | [Mechanism evidence](docs/product/mechanism-evidence.md) |
| [Runtime entry points](docs/runtime-entrypoints.md) | [AnyCode attribution](docs/anycode-delta.md) | [Evaluation](docs/evaluation.md) · [Limitations](docs/limitations.md) |

---

**Python 3.12 · FastAPI · SSE · MCP · OpenSandbox integration**

`atlasos` · `atlas` · [MIT License](LICENSE)
