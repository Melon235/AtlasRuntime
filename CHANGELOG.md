# Changelog

## v0.1.0-rc1

First repository release candidate, with Python package version `0.1.0rc1`.

### Product and architecture

- Document the two cores, Context Engineering and Reliable Execution, and the Adaptive Delegation
  extension. Retain all six Context Engineering design capabilities and document which entry
  points actually use them. [Architecture decisions](docs/architecture-decisions.md)
- Consolidate the already accepted CLI, Workbench, read-only replay, Main-driven Direct and
  Dynamic modes, reviewed patch application, and trusted public-test contract. The RC preparation
  keeps their existing runtime behavior.
- Record the Append-only default and Owner change gate. Optional deduplication, placement and
  explicit Workflow recovery retain their existing activation and support boundaries.
  [Mechanism registry](docs/mechanism-registry.md)

### Evaluation record

- Preserve the H4 stopped result and F-R v4 integrity stop as historical outcomes.
- Preserve the completed 12-cell Context Engineering ablation. Its four successful deliveries and
  request-level cache evidence document the trade-off between reduced input and successful delivery.
  [Evaluation contract and results](docs/evaluation-contract.md)
- Keep Ingress Offloading and Rolling-2 off by default. ContextPilot Dedup is optional and
  Batch Reorder is historical. Watermark and Adaptive Compaction remain research proposals.

### Owner decisions

- Select the project license before publishing a final distribution or asserting reuse rights.
  [Third-party notices](THIRD_PARTY.md) record dependency provenance and terms.
- Review the release PR and decide whether to merge and publish v0.1.0.
