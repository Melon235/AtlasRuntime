"""Host-owned entry points for Static and Planned Graph Coding."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from anycode.types import ExecutionContext, LLMAdapter, OrchestratorEvent

from atlasos.app.goal_sandbox import GoalSandbox, GoalSandboxOptions
from atlasos.budget import RunBudgetState
from atlasos.config import AtlasConfig
from atlasos.ownership.paths import OwnershipPathError
from atlasos.planning.coding_artifacts import (
    WorkspaceSeal,
    digest,
    host_source_facts,
    seal_workspace,
)
from atlasos.planning.coding_oracle import GraphOracle, GraphOracleResult
from atlasos.planning.coding_tools import GRAPH_FILE_TOOLS, GraphTools
from atlasos.planning.executor import (
    AdapterFactory,
    PlannedExecutionAdapter,
    PlannedExecutionResult,
)
from atlasos.planning.explorer import RepositoryExplorer, RepoSnapshot, _read_git
from atlasos.planning.ir import (
    PORTABLE_ID_PATTERN,
    FrozenExecutionPlan,
    FrozenPlanNode,
    PlanError,
    PlanRequest,
    RawPlanCandidate,
    ValidatedNodeInfo,
)
from atlasos.planning.paths import portable_path
from atlasos.planning.planner import PlannerConfig
from atlasos.planning.session import PlanningRun
from atlasos.sandbox.tools import TOOL_ERROR_MODE_CORRECTED
from atlasos.workers.catalog import DEFAULT_PROFILES, WorkerCatalog

Mode = Literal["static", "planned"]
_BINDING_TASK = "graph-coding-workspace"


@dataclass(frozen=True)
class GraphCodingResult:
    mode: Mode
    execution: PlannedExecutionResult
    sandbox: dict[str, Any]
    seal: WorkspaceSeal | None
    verification: GraphOracleResult
    semantically_verified: bool


def _stage_source(snapshot: RepoSnapshot, directory: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        GIT_ALLOW_PROTOCOL="file",
        GIT_NO_LAZY_FETCH="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
    )
    for args in (
        ("init", "--quiet", "--template="),
        ("fetch", "--quiet", "--no-tags", "--", str(snapshot.root_dir), snapshot.commit_sha),
        ("checkout", "--quiet", "--detach", snapshot.commit_sha),
    ):
        try:
            subprocess.run(
                ["git", "-C", str(directory), "-c", "core.autocrlf=false", *args],
                env=env,
                capture_output=True,
                timeout=30,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise PlanError(
                "could not stage the pinned local Git source", reason_code="SNAPSHOT_STAGING_FAILED"
            ) from error
    actual = _read_git(directory, "rev-parse", "HEAD", "HEAD^{tree}").decode("ascii").splitlines()
    if actual != [snapshot.commit_sha, snapshot.tree_sha] or _read_git(
        directory, "status", "--porcelain=v1", "--untracked-files=all", "--ignored=matching"
    ):
        raise PlanError(
            "private Git source failed baseline verification", reason_code="SNAPSHOT_DRIFT"
        )


async def _owned[T](operation: Coroutine[Any, Any, T], *, cancel: bool = True) -> T:
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if cancel and not task.done():
            task.cancel()
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()
        raise


def _seal_intact(seal: WorkspaceSeal) -> bool:
    expected = dict(seal.file_digests)
    try:
        return digest(seal.patch_path.read_bytes()) == seal.patch_digest and all(
            digest((seal.candidate_root / path).read_bytes()) == expected[path]
            for path in seal.changed_paths
        )
    except OSError:
        return False


class GraphCodingRun:
    """One Host-issued plan and its private workspace, budget and evidence."""

    def __init__(
        self,
        request: PlanRequest,
        *,
        explorer: RepositoryExplorer,
        limit_tokens: int,
        run_dir: Path,
        sandbox: GoalSandboxOptions,
        config: AtlasConfig | None = None,
        catalog: WorkerCatalog | None = None,
        approved_evidence_ids: Iterable[str] | None = None,
        protected_paths: Iterable[str] = (),
        worker_timeout: float = 120,
    ) -> None:
        if re.fullmatch(PORTABLE_ID_PATTERN, request.run_id) is None:
            raise PlanError("Graph run ID must be portable", reason_code="INVALID_RUN_ID")
        try:
            portable_path(request.run_id)
        except OwnershipPathError as error:
            raise PlanError(
                "Graph run ID names a reserved path", reason_code="INVALID_RUN_ID"
            ) from error
        snapshot = explorer.snapshot
        root = run_dir.resolve()
        if (
            not 0 < worker_timeout <= 3600
            or sandbox.retain_on_failure
            or sandbox.provider not in {"fake", "opensandbox"}
            or sandbox.workspace_root != snapshot.workspace_root
            or sandbox.workspace_root != "/workspace/project"
            or root.is_relative_to(snapshot.root_dir)
            or snapshot.root_dir.is_relative_to(root)
        ):
            raise PlanError(
                "incompatible private sandbox configuration", reason_code="SANDBOX_CONFIG"
            )
        self._snapshot = snapshot
        self._run_dir = root
        self._options = sandbox
        self._config = config or AtlasConfig()
        self._protected = frozenset(portable_path(path) for path in protected_paths)
        self._worker_timeout = worker_timeout
        if not self._protected <= snapshot.tracked_files:
            raise PlanError(
                "protected file is outside the snapshot", reason_code="GRAPH_PATH_DENIED"
            )
        self._regular = frozenset(
            file.path for file in snapshot.files if file.mode in {"100644", "100755"}
        )
        # Resolve once before compilation. Explicit catalogs and other agent modes
        # retain their own limits. The frozen plan and worker factory share this one.
        self._catalog = catalog or WorkerCatalog(
            tuple(
                profile.model_copy(
                    update={"max_turns": self._config.scheduler.graph_coding_max_turns}
                )
                if profile.profile_id == "coding_worker"
                else profile
                for profile in DEFAULT_PROFILES
            )
        )
        self._run = PlanningRun(
            request,
            explorer=explorer,
            limit_tokens=limit_tokens,
            catalog=self._catalog,
            approved_evidence_ids=approved_evidence_ids,
            json_reply_hint=self._config.context.graph_json_reply_hint,
        )
        self._mode: Mode | None = None

    def prepare_static(self, candidate: RawPlanCandidate, *, model: str) -> FrozenExecutionPlan:
        self._check_final_role(candidate)
        plan = self._run.freeze_static(candidate, model=model, host_tools=self._tools_for)
        self._check_stages(plan)
        self._mode = "static"
        return plan

    async def prepare_planned(
        self,
        *,
        planner_adapter: LLMAdapter,
        model: str,
        planner_config: PlannerConfig | None = None,
    ) -> FrozenExecutionPlan:
        if self._mode is not None:
            raise PlanError("this run already issued its plan", reason_code="PLAN_ALREADY_ISSUED")
        proposal = await self._run.propose(
            adapter=planner_adapter, config=planner_config, _governed_coding=True
        )
        if proposal.success and proposal.candidate is not None:
            self._check_final_role(proposal.candidate)
        plan = self._run.freeze(model=model, _host_tools=self._tools_for)
        self._check_stages(plan)
        self._mode = "planned"
        return plan

    @staticmethod
    def _check_final_role(candidate: RawPlanCandidate) -> None:
        for node in candidate.nodes:
            intent = node.workspace_intent
            if node.node_id == candidate.final_node and (
                intent.mode != "read_only" or intent.read_paths or intent.paths
            ):
                raise PlanError(
                    "the Graph Final node cannot request workspace tools",
                    reason_code="FINAL_WORKSPACE_ACCESS_DENIED",
                )

    def _tools_for(self, info: ValidatedNodeInfo) -> tuple[str, ...]:
        reads = set(info.normalized_read_paths)
        writes = set(info.normalized_write_paths)
        for path in reads | writes:
            try:
                portable_path(path)
            except OwnershipPathError as error:
                raise PlanError(
                    "graph needs exact file paths", reason_code="GRAPH_PATH_DENIED"
                ) from error
            if path not in self._regular or any(
                part.casefold() == ".git" for part in path.split("/")
            ):
                raise PlanError(
                    "graph needs tracked regular files", reason_code="GRAPH_PATH_DENIED"
                )
        if writes & self._protected or not writes <= reads:
            raise PlanError(
                "writer needs unprotected exact read and write grants",
                reason_code="GRAPH_PATH_DENIED",
            )
        profile = self._catalog.resolve(info.node.profile_alias)
        if (reads or writes) and profile.operating_scope[0] not in info.granted_capabilities:
            raise PlanError(
                "profile scope is outside the frozen grant", reason_code="GRAPH_TOOLS_DENIED"
            )
        requested = {"file_read"} if reads else set()
        if writes:
            if profile.operating_scope[0] != "coding":
                raise PlanError("write requires coding scope", reason_code="GRAPH_TOOLS_DENIED")
            requested.update({"file_edit", "file_write"} & set(profile.base_tools))
            if len(requested) == 1:
                raise PlanError(
                    "profile has no structured mutation", reason_code="GRAPH_TOOLS_DENIED"
                )
        if not requested <= GRAPH_FILE_TOOLS.intersection(profile.base_tools):
            raise PlanError(
                "profile does not grant the requested file tools", reason_code="GRAPH_TOOLS_DENIED"
            )
        return tuple(sorted(requested))

    @staticmethod
    def _check_stages(plan: FrozenExecutionPlan) -> None:
        writers = [node for node in plan.nodes if node.write_paths]
        if not writers:
            return
        writer = writers[0]
        predecessors: dict[str, set[str]] = {node.node_id: set() for node in plan.nodes}
        for edge in plan.scheduler_edges:
            predecessors[edge.target_node].add(edge.source_node)
        for node in sorted(plan.nodes, key=lambda item: item.wave_level):
            direct = predecessors[node.node_id].copy()
            for earlier in direct:
                predecessors[node.node_id].update(predecessors[earlier])
        for node in plan.nodes:
            if node == writer or not node.read_paths:
                continue
            if (
                node.node_id not in predecessors[writer.node_id]
                and writer.node_id not in predecessors[node.node_id]
            ):
                raise PlanError(
                    "reader is unordered relative to writer",
                    reason_code="UNORDERED_WORKSPACE_ACCESS",
                )

    async def execute(
        self,
        plan: FrozenExecutionPlan,
        *,
        worker_adapter_factory: AdapterFactory,
        oracle: GraphOracle | None = None,
        on_progress: Callable[[OrchestratorEvent], None] | None = None,
    ) -> GraphCodingResult:
        if (
            self._mode is None
            or not callable(worker_adapter_factory)
            or (oracle is not None and not callable(oracle))
        ):
            raise PlanError(
                "this run is not configured for execution", reason_code="INVALID_EXECUTION_CONFIG"
            )
        budget = await self._run._admit_execution(plan)
        return await _owned(
            self._execute(plan, budget, worker_adapter_factory, on_progress, self._mode, oracle)
        )

    async def _execute(
        self,
        plan: FrozenExecutionPlan,
        budget: RunBudgetState,
        adapter_factory: AdapterFactory,
        on_progress: Callable[[OrchestratorEvent], None] | None,
        mode: Mode,
        oracle: GraphOracle | None,
    ) -> GraphCodingResult:
        try:
            self._run_dir.mkdir(parents=True, exist_ok=False)
        except OSError:
            budget.finalize()
            raise
        sandbox: GoalSandbox | None = None
        tools: GraphTools | None = None
        baseline: dict[str, Any] | None = None
        cleanup: str = "not_created"
        failure: str | None = None
        staging: TemporaryDirectory[str] | None = None
        host_before: str | None = None
        host_after: str | None = None
        lifecycle: list[str] = []
        cleanup_failure: str | None = None
        verification = GraphOracleResult(tests_executed=0)
        execution: PlannedExecutionResult | None = None
        semantically_verified = False
        try:
            host_before = await asyncio.to_thread(host_source_facts, self._snapshot)
            staging = TemporaryDirectory(prefix="source-", dir=self._run_dir)
            source = Path(staging.name)
            await _owned(asyncio.to_thread(_stage_source, self._snapshot, source), cancel=False)
            # Graph requires the tools' known-no-mutation outcome; legacy callers retain their mode.
            sandbox = GoalSandbox(
                replace(
                    self._options, source_repo=source, tool_error_mode=TOOL_ERROR_MODE_CORRECTED
                ),
                config=self._config,
                run_id=plan.run_id,
                run_dir=self._run_dir,
            )
            await sandbox.start(
                task_id=_BINDING_TASK,
                context=ExecutionContext(
                    principal="host:graph-coding", attributes={"run_id": plan.run_id}
                ),
                worker_id="host:graph-coding",
                _pinned_source=True,
            )
            baseline = await self._verify_baseline(sandbox)
            sandbox_tools = sandbox.sandbox_tools
            lifecycle.append("baseline_verified")
            check_paths = self._protected | {
                path for node in plan.nodes for path in node.read_paths
            }

            async def seal(
                node: FrozenPlanNode, actions: dict[str, tuple[str, ...]]
            ) -> WorkspaceSeal | None:
                return await seal_workspace(
                    sandbox_tools,
                    snapshot=self._snapshot,
                    staging=source,
                    run_dir=self._run_dir,
                    write_paths=node.write_paths,
                    check_paths=check_paths,
                    actions_by_path=actions,
                )

            tools = GraphTools(
                plan,
                sandbox,
                self._run_dir,
                self._catalog,
                seal=seal,
                worker_timeout=self._worker_timeout,
                json_fence_repair=self._config.context.graph_json_fence_repair,
                turn_closeout=self._config.scheduler.graph_turn_closeout,
            )
            (self._run_dir / "frozen-plan.json").write_text(plan.canonical_json, encoding="utf-8")
            execution = await PlannedExecutionAdapter()._run_admitted(
                plan,
                budget_state=budget,
                adapter_factory=adapter_factory,
                on_progress=on_progress,
                finalize_budget=False,
                graph_tools=tools,
            )
            await tools.close()
            if oracle is not None and tools.seal is not None and execution.status == "succeeded":
                tools.lifecycle.append("oracle_started")
                try:
                    async with asyncio.timeout(self._worker_timeout):
                        observed = await oracle(tools.seal)
                except TimeoutError:
                    verification = GraphOracleResult(
                        tests="inconclusive",
                        oracle="inconclusive",
                        test_errors=("verification timed out",),
                    )
                else:
                    verification = observed.with_observed_tests(tools.seal)
                    if verification.test_execution and verification.test_execution.junit:
                        (self._run_dir / "public-tests.junit.xml").write_bytes(
                            verification.test_execution.junit
                        )
                if not await asyncio.to_thread(_seal_intact, tools.seal):
                    raise PlanError(
                        "independent verification changed trusted artifacts",
                        reason_code="ORACLE_ARTIFACT_DRIFT",
                    )
                tools.lifecycle.append("oracle_finished")
        except BaseException as error:
            failure = error.reason_code if isinstance(error, PlanError) else type(error).__name__
            raise
        finally:
            try:
                try:
                    if tools is not None:
                        try:
                            await tools.close()
                        finally:
                            lifecycle.extend(tools.lifecycle)
                finally:
                    try:
                        if sandbox is not None:
                            if sandbox.evidence.destroyed or await sandbox.close(
                                failed=failure is not None
                            ):
                                cleanup = "destroyed"
                                lifecycle.append("sandbox_destroyed")
                            elif sandbox.evidence.created:
                                cleanup = "unknown"
                    finally:
                        if staging is not None:
                            staging.cleanup()
                        if host_before is not None:
                            host_after = await asyncio.to_thread(host_source_facts, self._snapshot)
                if cleanup == "unknown" and failure is None:
                    raise PlanError(
                        "sandbox destruction is unconfirmed", reason_code="SANDBOX_CLEANUP_FAILED"
                    )
            except Exception as error:
                cleanup_failure = type(error).__name__
                if cleanup != "destroyed":
                    cleanup = "unknown"
                if failure is None:
                    raise PlanError(
                        "sandbox cleanup failed", reason_code="SANDBOX_CLEANUP_FAILED"
                    ) from error
            finally:
                settled = budget.finalize()
                lifecycle.append("budget_finalized")
                semantically_verified = bool(
                    failure is None
                    and cleanup_failure is None
                    and cleanup == "destroyed"
                    and host_before is not None
                    and host_before == host_after
                    and execution
                    and execution.status == "succeeded"
                    and tools
                    and tools.seal
                    and not tools.recorder.recording_failures
                    and verification.passed_for(tools.seal)
                )
                evidence = {
                    "run_id": plan.run_id,
                    "mode": mode,
                    "plan_digest": plan.plan_digest,
                    "snapshot": {
                        "commit": self._snapshot.commit_sha,
                        "tree": self._snapshot.tree_sha,
                    },
                    "baseline": baseline,
                    "sandbox": sandbox.evidence.as_dict() if sandbox else None,
                    "cleanup": cleanup,
                    "failure": failure,
                    "cleanup_failure": cleanup_failure,
                    "budget": settled,
                    "actions": tools.outcomes if tools else [],
                    "ownership_digest": tools.manifest.digest if tools else None,
                    "lifecycle": lifecycle,
                    "host_workspace": {
                        "before": host_before,
                        "after": host_after,
                        "unchanged": host_before == host_after if host_after is not None else None,
                    },
                    "execution": tools.execution_evidence if tools else None,
                    "seal": tools.seal.evidence() if tools and tools.seal else None,
                    "patch_status": (
                        "verified"
                        if semantically_verified
                        else ("unverified" if tools and tools.seal else "not_produced")
                    ),
                    "verification": verification.model_dump(mode="json"),
                    "semantically_verified": semantically_verified,
                    "ledger": [row.model_dump(mode="json") for row in tools.ledger.list()]
                    if tools
                    else [],
                    "trajectory_failures": tools.recorder.recording_failures if tools else None,
                }
                (self._run_dir / "graph-run.json").write_text(
                    json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
                )
        assert execution is not None
        return GraphCodingResult(
            mode,
            replace(execution, budget=settled),
            evidence,
            tools.seal if tools else None,
            verification,
            semantically_verified,
        )

    async def _verify_baseline(self, sandbox: GoalSandbox) -> dict[str, Any]:
        observation = await sandbox.run_public_command(
            'git rev-parse HEAD "HEAD^{tree}" && '
            "git status --porcelain=v1 --untracked-files=all --ignored=matching"
        )
        binding = sandbox.binding
        if (
            binding.source_commit != self._snapshot.commit_sha
            or binding.workspace_root != self._snapshot.workspace_root
            or not observation["ok"]
            or observation["exit_code"] != 0
            or observation["output_truncated"]
            or observation["output"].splitlines()
            != [self._snapshot.commit_sha, self._snapshot.tree_sha]
        ):
            raise PlanError(
                "sandbox baseline differs from the pin", reason_code="SANDBOX_BASELINE_DRIFT"
            )
        return {
            "binding_id": binding.binding_id,
            "sandbox_id": binding.sandbox_handle.id,
            "commit": self._snapshot.commit_sha,
            "tree": self._snapshot.tree_sha,
            "clean": True,
        }
