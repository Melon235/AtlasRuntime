# AtlasRuntime engineering portfolio

English | [简体中文](portfolio.zh-CN.md)

## 30-second introduction

I built AtlasRuntime on AnyCode to make coding-agent execution easier to control and audit. A versioned Context Plane organizes the inputs each task sees. The Host decides when to delegate, reserves a shared budget, and authorizes tools inside OpenSandbox. The Workbench takes users from live execution to reviewed Git changes, with replay evidence for each step. The deterministic demo reproduces Direct Apply and two-worker Dynamic Reject. [Live product walkthrough](demo-guide.md)

## Two-minute STAR story

- **Situation.** Coding agents accumulate tool outputs and context. Parallel workers multiply coordination costs. Permission, observed effects and task correctness can diverge from the model's final answer.
- **Task.** Build Context Engineering and Reliable Execution on AnyCode, with Adaptive Delegation as an extension and an inspectable product workflow.
- **Action.** Design versioned context and stable rendering, progressive tool disclosure, scoped handoff, trusted worker identity, runtime authorization, shared request settlement and a durable ledger. Build a Workbench with SSE, patch review and read-only replay.
- **Result.** Deliver an offline-reproducible product demo plus empirical evidence for individual mechanisms and end-to-end trade-offs. Keep Append-only as the default after formal Context ablation. [Design baseline](design-baseline.md) · [Evaluation contract](evaluation-contract.md)

## Five-minute walkthrough

| Time | Topic |
|---|---|
| 0:00–0:40 | Open Workbench; show Direct and Dynamic, trusted workspace selection and review. |
| 0:40–1:35 | Trace the [architecture](assets/architecture.svg) from ApplicationService through the real entry-point-specific Context Plane and AnyCode. |
| 1:35–2:25 | Show Dynamic admission, two Workers and structured handoff. Explain why the Host can choose Direct. |
| 2:25–3:15 | Inspect the reviewed Direct diff, show the actual Apply result and explain the unchanged Git HEAD and index. |
| 3:15–4:05 | Show replay, resource observations and the H4 request journal. Separate completion of individual requests from execution and delivered success. |
| 4:05–5:00 | Compare the schema microbenchmark, fixed deterministic trace and real C0/C1/C2 results. Explain why Ingress Offloading and Rolling-2 remain default-off. |

## Six technical talking points

| Area | Problem → design and implementation → evidence and trade-off |
|---|---|
| Context & tools | Async completion order changes context layout. Versioned refs, direct dependency selection and deterministic rendering stabilize it. Tool search and dispatch shrink the initial tool surface, with a measured 46.2% schema microbenchmark reduction. Additional lookups incur overhead. |
| Multi-agent | Decomposition can cost more than it saves. Host routing admits scoped Workers and uses authorized artifact references. Dynamic completed with two Workers in the demo. This proves the product path under the demonstrated conditions. |
| Governance | Model inputs cannot establish authority. Identity, Ownership, policy and sandbox binding protect actions. Explicit Apply changes a reviewed worktree while preserving the index; isolation is scoped by runtime and configured sandbox policy. |
| Resources | Concurrent requests contend for shared budget. Estimates reserve resources and observed usage settles them. Unknown usage remains visible. Estimate error limits how precisely admission predicts cost. |
| Reliability | Failures can leave effects unknown. Durable identities and a ledger distinguish known errors and uncertain effects. Replay and independent Oracle preserve distinct evidence; explicit Workflow recovery has its own compatibility gate. |
| Product | Users need the entire code delivery path. One ApplicationService connects Web and CLI, SSE, patch exports and replay. Real demos show Apply and Reject on disposable Git workspaces. |

## Resume bullets

- Built AtlasRuntime on AnyCode, implementing a versioned Context Plane, task-scoped selection and deterministic prompt layout for asynchronous execution.
- Introduced progressive disclosure for native and MCP tools, reducing tool-surface prompt tokens 46.2% in a reproducible schema microbenchmark.
- Implemented Host-controlled delegation, scoped OpenSandbox execution, shared admission and settlement, and durable action auditing.
- Shipped an interactive coding Workbench with SSE, Git-bound Patch Review, Apply/Reject, and Historical Replay. Validated Direct Apply and a two-Worker Dynamic run in real OpenSandbox.
- Evaluated optional context policies across 12 real-model cells with 382 completed requests, comparing resource usage, caching, retrieval and independently verified delivery.

[Architecture decisions](architecture-decisions.md) · [Mechanism registry](mechanism-registry.md) · [Release demo](demo-guide.md)
