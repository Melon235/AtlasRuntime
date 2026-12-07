# AtlasRuntime product development contract

Read [architecture-design-contract](docs/architecture-design-contract.md), [runtime entry points](docs/runtime-entrypoints.md) and the explicit current Owner task before editing.
Context Engineering and Reliable Execution are equal cores; Adaptive Delegation is a bounded extension.
Read [design-baseline](docs/design-baseline.md) before Context changes. Its Architecture Change Gate remains in force.

AnyCode 0.9.0 owns the loop, DAG scheduler, native workers and tool executor. Prefer adapters; do not reimplement these mechanisms.
Names `atlasos`, `atlas`, `ATLASOS_*` and historical identities are frozen. Optional implementation is not default behavior.
Context selection and rendering stay separate. Cache hits never carry correctness responsibility.

The product main contains source, current tests, minimal fixtures, documentation and safe projections.
Research executors, raw evidence, reference solutions, approvals and process reports remain on local archive refs; see [archive.md](docs/archive.md).
Do not rewrite those records, scores, claims or commits. Archive tags do not back up untracked external evidence.

Work only within the current task. No new framework or evaluation campaign. Evidence before a minimal change.
Preserve uncommitted work. No destructive reset/clean, shared rebase, branch deletion, history rewriting, automatic merging or cherry-picking.
Explicitly stage files; never commit credentials, raw transcripts, database state, .env, .venv or browser profiles.
Remote push, CI execution, PR/merge, tags and releases require separate Owner authorization.

Use Python 3.12 and locked dependencies. From the root:

```sh
uv sync --locked --python 3.12 --extra app --extra mcp --extra dev
uv run --no-sync python tools/public_ci.py quality --output public-checks/quality
uv run --no-sync python tools/public_ci.py tests --output public-checks/tests
uv run --no-sync atlas --help
```

Use fresh output directories. Offline installs require a complete cache; do not change locked versions to avoid a missing package.
Only run the tests relevant to the task. Public product CI is distinct from archived research acceptance.
Failures, skips and not-run items remain explicit; do not weaken tests. The directory-symlink safety test must use a real symlink.
No real Provider or Sandbox calls without explicit bounded Owner authorization. The default `atlas workbench` is read-only and deterministic.
