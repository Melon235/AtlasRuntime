# Architecture assets

These are editable, self-contained SVGs, not screenshots of a graph editor. They use native SVG text, paths and rectangles, a fixed light canvas, system Arial/Helvetica fallback, navy execution lines and teal content links. No scripts, remote fonts, embedded credentials or external image dependencies are used.

The README uses `<picture>` to select the `mobile/` vertical layouts at widths up to 600 px. Desktop diagrams preserve the four-panel comparison; mobile layouts retain the same responsibilities and branches with larger relative text. SVG titles provide accessible names and README images provide alt text.

| Diagram | Source of architectural claims |
| --- | --- |
| [System](system-architecture.svg) | [Architecture contract](../../architecture-design-contract.md), [entry points](../../runtime-entrypoints.md) |
| [Modes](execution-modes.svg) | [Mode Guide](../../product/mode-guide.md) |
| [Context Plane](context-plane.svg) | [models](../../../src/atlasos/context/models.py), [selectors](../../../src/atlasos/context/selectors.py), [resolver](../../../src/atlasos/context/resolve.py) |
| [Delegation](dynamic-delegation.svg) | [service](../../../src/atlasos/delegation/service.py), [handoff](../../../src/atlasos/delegation/handoff.py) |
| [Governed execution](governed-execution.svg) | [gate](../../../src/atlasos/actions/gate.py), [budget](../../../src/atlasos/budget.py), [approvals](../../../src/atlasos/approvals/coordinator.py) |
| [Plan compilation](plan-compilation.svg) | [IR](../../../src/atlasos/planning/ir.py), [validator](../../../src/atlasos/planning/validator.py), [compiler](../../../src/atlasos/planning/compiler.py) |
| [Optimization](context-optimization.svg) | [Design baseline](../../design-baseline.md), [transform](../../../src/atlasos/context/transform.py), [renderer](../../../src/atlasos/context/renderer.py) |
| [Delivery evidence](context-delivery.svg) | [Product architecture](../../product/architecture.md), [case study](../../product/engineering-case-study.md) |
| [Task/product results](engineering-results.svg) | [Case study](../../product/engineering-case-study.md) |
| [Mechanism results](mechanism-results.svg) | [Frozen baselines and units](../../product/mechanism-evidence.md) |

Diagrams show responsibilities and supported paths, not a universal runtime call graph. Defaults, optional mechanisms and entry-specific context seams remain defined by the linked source and contracts. Any future metric edit must also update its scoped evidence page; never infer a new benchmark result from a changed diagram.
