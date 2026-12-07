# AtlasRuntime v0.2.0

AtlasRuntime is a context-aware agent runtime for software engineering, with governed execution, adaptive delegation, and built-in observability. Built on AnyCode 0.9.0.

## Product capabilities

- Four execution modes: Static DAG, Planned DAG, Main-driven Direct and Main-driven Dynamic.
- Context Plane with explicit blocks/references, scoped selection, exact version/digest checks and stable rendering.
- Governed execution, shared budgets, scoped workers, durable action state and trusted approval continuation.
- Adaptive delegation with Router admission and bounded Worker waves.
- Workbench with Agent Trace Analyzer, Context Inspector, Mode Guide and Tools & Approvals.
- MCP integration with Host-controlled tools and Human-in-the-loop review. Discovery does not grant authority; approval does not override Host denial.

## Installation and usage

Python 3.12. Install the attached wheel with app/mcp dependencies:

```sh
python -m pip install "atlasos-0.2.0-py3-none-any.whl[app,mcp]"
atlas workbench
atlas workbench local --port 8001
```

Or from the exact release checkout:

```sh
uv sync --locked --python 3.12 --extra app --extra mcp
uv run --no-sync atlas workbench
```

Open http://127.0.0.1:8000/workbench. The default is read-only and requires no Provider key or Sandbox. Local execution uses a deterministic Agent and a real local stdio MCP server; local write actions require review. `atlas web --local-mcp` remains an explicit configured entry point. Local review values are visible; do not enter secrets.

## Evidence and limits

All four modes have repeated real success paths. The complete same-version 114-condition matrix was not completed; Final Core V1/V2 remain STOPPED. WP0's 11/12 Oracle passes are targeted diagnostics, not a general success rate. Net Context Token/cost benefits remain unproven.

MCP acceptance covers local stdio with a deterministic Main, not model-selected tool correctness. The Host MCP process is not a Worker Sandbox. Cross-process automatic approval recovery remains unverified. Historical Replay never re-executes tasks; missing evidence remains Unknown.

The existing v0.1.0 and master history are preserved. Private development archive tags are not published. This release does not claim removal of previously public history. No PyPI upload is part of this release.
