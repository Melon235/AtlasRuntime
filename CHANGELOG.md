# Changelog

## v0.1.0

First public release of AtlasRuntime.

- **Context Engineering** adds versioned task-scoped context, deterministic rendering, optional deduplication, progressive tool disclosure and reference-based handoff. The architecture documents the scope of locality placement and checkpoint recovery. [Architecture decisions](docs/architecture-decisions.md)
- **Reliable Execution** combines trusted tool identity, the action safety gate, Ownership, a durable action ledger, estimated shared budgets and OpenSandbox isolation. Interactive coding includes Patch Review and explicit Apply or Reject.
- **Adaptive Delegation** supports host-admitted workers in Dynamic mode with scoped context and structured artifact handoff. Direct mode offers a single Main execution path.
- **Product and evidence** include the CLI, API, Workbench, Historical Replay, Context / Resource views and the Provider Request Journal. The [demo guide](docs/demo-guide.md) includes eight real Workbench screenshots and deterministic Direct and Dynamic walkthroughs.
- **Defaults and evidence** preserve Append-only operation. Ingress Offloading and experimental Rolling-2 are off by default. [Mechanism registry](docs/mechanism-registry.md) · [Evaluation contract](docs/evaluation-contract.md)
- **Distribution** sets the Python package to 0.1.0, adopts the [MIT License](LICENSE) and adds bilingual documentation and portfolio material. [Third-party notices](THIRD_PARTY.md)
