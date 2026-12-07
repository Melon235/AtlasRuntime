"""Main-driven delegation service: run admitted children and return a bounded projection.

What this module is responsible for
-----------------------------------
* **Identity**: only the delegation authority may delegate. The check reads the trusted
  ``ExecutionContext`` (``atlas_role``, ``delegation_depth``, ``atlas_worker``, ``task_id``), so a
  child that somehow reaches the tool is refused by the runtime, not by a prompt.
* **Bounded concurrency**: children run behind their own semaphore, never through the AnyCode agent
  pool. The Main's tool call already owns a pool slot, so waiting for a pool slot here would
  deadlock at ``max_concurrency=1``.
* **Isolation**: a child receives its assignment text only. Its conversation is stored under its
  own task id, and the Main receives a bounded summary plus an opaque reference.
* **Failure semantics**: timeout, cancellation, refusal and model failure are distinct terminal
  states. A failed child never fails the batch and never raises into the Main's loop.

What it is *not* responsible for: admission (``DelegationRouter``), authorization of individual
tool calls (M3 gate), write scope (R1-1 ownership), or prompt construction (worker renderer).
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from anycode.security.redaction import safe_exception_message
from anycode.types import (
    AgentConfig,
    ExecutionContext,
    ProviderResilienceConfig,
    ToolResult,
    ToolSecurityPolicy,
)

from atlasos.budget import RunBudgetHook, RunBudgetState
from atlasos.context.models import ContextError
from atlasos.context.view_renderer import RenderedContextView
from atlasos.delegation.dynamic_context import DynamicContextAdapter, DynamicPreparationError
from atlasos.delegation.handoff import (
    DELEGATE_READ_TOOL,
    DelegatedResultIndex,
    DelegatedResultReader,
    caller_from_context,
)
from atlasos.delegation.models import (
    MAX_TOOL_RESULT_CHARS,
    REASON_INVALID_PLAN,
    REASON_NESTED_DELEGATION,
    REASON_ROUND_LIMIT_EXCEEDED,
    REASON_RUNTIME_UNAVAILABLE,
    ChildOutcome,
    ChildStatus,
    DelegatedTaskSpec,
    DelegateTasksInput,
    DelegationBatch,
    DelegationCaller,
    DelegationDecision,
    DelegationEvidence,
    DelegationRoute,
    DelegationTotals,
)
from atlasos.delegation.ownership import DelegatedOwnershipPolicy
from atlasos.delegation.router import (
    DelegationPlanContext,
    DelegationRouter,
    ProfileFacts,
)
from atlasos.delegation.usage import UsageAttributionHook
from atlasos.handoff import HandoffError, HandoffStore
from atlasos.tools.conversation import AtlasToolAgent, reset_current_task_id, set_current_task_id
from atlasos.workers import ScopedWorkerFactory, WorkerAssignment, WorkerCatalog, WorkerInstance
from atlasos.workers.models import WorkerConfigurationError
from atlasos.workers.store import WorkerStore

#: Tools that make a profile write-capable. Mirrors the R1-1 classifier vocabulary.
_WRITE_TOOLS = frozenset({"file_write", "file_edit", "bash"})


@dataclass(frozen=True)
class DelegationLimits:
    """Effective limits for one run. Values come from ``config.delegation``."""

    max_parallel_children: int = 2
    max_children_per_call: int = 2
    max_delegation_rounds: int = 4
    child_timeout_seconds: float = 300.0
    child_max_turns: int = 6
    result_preview_chars: int = 900

    def as_dict(self) -> dict[str, object]:
        return {
            "max_parallel_children": self.max_parallel_children,
            "max_children_per_call": self.max_children_per_call,
            "max_delegation_rounds": self.max_delegation_rounds,
            "child_timeout_seconds": self.child_timeout_seconds,
            "child_max_turns": self.child_max_turns,
            "result_preview_chars": self.result_preview_chars,
        }


class DelegationService:
    """Run admitted subworkers for one delegation authority."""

    def __init__(
        self,
        *,
        run_id: str,
        run_dir: str | Path,
        model: str,
        provider: str | None,
        parent_context: ExecutionContext,
        parent_task_id: str,
        parent_agent: str,
        tool_runtime: Any,
        worker_catalog: WorkerCatalog | None = None,
        worker_store: WorkerStore | None = None,
        handoff_store: HandoffStore | None = None,
        handoff_index: DelegatedResultIndex | None = None,
        reader: DelegatedResultReader | None = None,
        limits: DelegationLimits | None = None,
        budget_state: RunBudgetState | None = None,
        tool_security: ToolSecurityPolicy | None = None,
        provider_resilience: ProviderResilienceConfig | None = None,
        ownership: DelegatedOwnershipPolicy | None = None,
        granted_write_paths: dict[str, tuple[str, ...]] | None = None,
        available_tools: Iterable[str] | None = None,
        worker_tool_allowlist: frozenset[str] | None = None,
        router: DelegationRouter | None = None,
        trajectory_recorder: Any | None = None,
        clock: Callable[[], datetime] | None = None,
        dynamic_context: DynamicContextAdapter | None = None,
    ) -> None:
        self.run_id = run_id
        self.run_dir = Path(run_dir)
        self.model = model
        self.provider = provider
        self.parent_context = parent_context
        self.parent_task_id = parent_task_id
        self.parent_agent = parent_agent
        self.tool_runtime = tool_runtime
        self.catalog = worker_catalog or WorkerCatalog()
        self.limits = limits or DelegationLimits()
        self.budget_state = budget_state
        self.tool_security = tool_security
        self.provider_resilience = provider_resilience
        self.ownership = ownership
        self.granted_write_paths = dict(granted_write_paths or {})
        self.router = router or DelegationRouter()
        self.dynamic_context = dynamic_context
        self._dynamic_round_lock = asyncio.Lock()
        if dynamic_context is not None and (
            dynamic_context.scope.run_id != run_id
            or dynamic_context.parent_task_id != parent_task_id
        ):
            raise ValueError("Dynamic Context must match the delegation run and parent")
        self._clock = clock or (lambda: datetime.now(UTC))
        self.worker_store = worker_store or WorkerStore(self.run_dir / "workers.json")
        self.handoff_store = handoff_store or HandoffStore(
            self.run_dir / "handoffs",
            run_id=run_id,
            producer_scoped_refs=dynamic_context is not None,
        )
        self.handoff_index = handoff_index or DelegatedResultIndex(
            run_id=run_id, path=self.run_dir / "delegation" / "handoffs.json"
        )
        self.reader = reader or DelegatedResultReader(
            store=self.handoff_store,
            index=self.handoff_index,
            parent_task_id=parent_task_id,
            parent_agent=parent_agent,
            require_run_binding=dynamic_context is not None,
        )
        if dynamic_context is not None and (
            not self.reader.require_run_binding
            or self.reader.store is not self.handoff_store
            or self.reader.index is not self.handoff_index
            or self.reader.parent_task_id != parent_task_id
            or self.reader.parent_agent != parent_agent
            or self.handoff_store.run_id != run_id
            or not self.handoff_store.producer_scoped_refs
        ):
            raise ValueError("Dynamic Context requires a run-bound handoff reader for its parent")
        self.factory = ScopedWorkerFactory(
            model=model,
            provider=provider,
            store=self.worker_store,
            catalog=self.catalog,
            available_tools=available_tools,
            tool_allowlist=worker_tool_allowlist,
            trajectory_recorder=trajectory_recorder,
            clock=self._clock,
        )
        self._rounds = 0
        self._identity_denials = 0
        self._batches: list[DelegationBatch] = []
        self._started_at: datetime | None = None
        self._finished_at: datetime | None = None
        self._active_children = 0
        self._max_active_children = 0
        self._internal_failure: str | None = None
        self.internal_error: dict[str, str] | None = None

    # -- public entry ---------------------------------------------------------

    async def delegate(self, request: DelegateTasksInput, context: Any) -> ToolResult:
        """Tool entry point. Never raises; every outcome becomes a ``ToolResult``."""

        caller = caller_from_context(context)
        denial = self._identity_denial(caller)
        if denial is not None:
            self._identity_denials += 1
            return ToolResult(data=_refusal_payload(denial, None), is_error=True)
        if self.dynamic_context is None and self._rounds >= self.limits.max_delegation_rounds:
            decision = self._static_decision(
                request, REASON_ROUND_LIMIT_EXCEEDED, "GATE_M_ROUND_LIMIT"
            )
            return ToolResult(data=_refusal_payload(REASON_ROUND_LIMIT_EXCEEDED, decision))
        batch = await self.run_batch(request)
        if REASON_ROUND_LIMIT_EXCEEDED in batch.decision.reason_codes:
            return ToolResult(data=_refusal_payload(REASON_ROUND_LIMIT_EXCEEDED, batch.decision))
        data, truncated = self.render(batch)
        rendered = batch.model_copy(
            update={"result_chars": len(data), "result_truncated": truncated}
        )
        if self._batches and self._batches[-1] is batch:
            self._batches[-1] = rendered
        return ToolResult(data=data, is_error=self._internal_failure is not None)

    async def run_batch(self, request: DelegateTasksInput) -> DelegationBatch:
        """Admission, worker creation, concurrent execution, and evidence assembly."""
        if self.dynamic_context is None:
            return await self._run_batch(request)
        # Keep each wave concurrent. Separate tool calls share the round limit and catalog.
        async with self._dynamic_round_lock:
            if self._internal_failure is not None:
                decision = self._static_decision(
                    request, REASON_RUNTIME_UNAVAILABLE, "GATE_M_WORKER_LIFECYCLE"
                )
                return DelegationBatch(round=self._rounds, route=decision.route, decision=decision)
            if self._rounds >= self.limits.max_delegation_rounds:
                decision = self._static_decision(
                    request, REASON_ROUND_LIMIT_EXCEEDED, "GATE_M_ROUND_LIMIT"
                )
                return DelegationBatch(round=self._rounds, route=decision.route, decision=decision)
            self._max_active_children = 0
            return await self._run_batch(request)

    async def _run_batch(self, request: DelegateTasksInput) -> DelegationBatch:
        self._rounds += 1
        if self._started_at is None:
            self._started_at = self._clock()
        context = self.plan_context()
        dynamic = self.dynamic_context
        if dynamic is not None and dynamic.independent_consumption is not None:
            consumption = self._independent_consumption_keys(request)
            context = replace(context, independent_consumption_keys=consumption)
        decision = self.router.decide(request, context=context)
        if context.independent_consumption_keys:
            decision = decision.model_copy(
                update={"routing_evidence": ("host_contract", "disclosed_completed_predecessor")}
            )
        # ``perf_counter`` rather than ``monotonic``: on Windows the latter is ~15.6 ms coarse,
        # which is too coarse to observe that two children actually overlapped.
        batch_start = time.perf_counter()
        if not decision.admitted:
            batch = DelegationBatch(round=self._rounds, route=decision.route, decision=decision)
            self._batches.append(batch)
            return batch

        admitted_keys = decision.admitted_specs()
        specs = [spec for spec in request.tasks if spec.key in admitted_keys]
        views: dict[str, RenderedContextView] = {}
        if self.dynamic_context is None and any(spec.context_refs for spec in specs):
            refusal = self._static_decision(request, REASON_INVALID_PLAN, "GATE_M_CONTEXT")
            batch = DelegationBatch(round=self._rounds, route=refusal.route, decision=refusal)
            self._batches.append(batch)
            return batch
        if self.dynamic_context is not None:
            try:
                views = self.dynamic_context.prepare_wave(
                    [(self._worker_id(spec), spec) for spec in specs]
                )
            except DynamicPreparationError as error:
                return self._preparation_failure(
                    decision, specs, error.worker_id, error.code, str(error)
                )
            except Exception:  # noqa: BLE001 - no task has started; preserve the wave's terminal state
                return self._internal_preparation_failure(decision, specs)
        workers = []
        creating_worker_id = None
        try:
            for spec in specs:
                creating_worker_id = self._worker_id(spec)
                workers.append(self._create_worker(spec, views.get(creating_worker_id)))
        except (WorkerConfigurationError, ValueError) as error:
            if self.dynamic_context is not None:
                return self._preparation_failure(
                    decision,
                    specs,
                    creating_worker_id,
                    "worker_configuration_error",
                    "the admitted worker could not be configured",
                )
            refusal = self._static_decision(
                request,
                REASON_INVALID_PLAN,
                "GATE_M_PROPOSAL",
                detail=safe_exception_message(error),
            )
            batch = DelegationBatch(round=self._rounds, route=refusal.route, decision=refusal)
            self._batches.append(batch)
            return batch
        except Exception:  # noqa: BLE001 - no task has started; preserve the wave's terminal state
            if self.dynamic_context is None:
                raise
            return self._internal_preparation_failure(decision, specs)

        outcomes = await self._execute(workers, specs, views, decision, batch_start=batch_start)
        return self._record_execution(decision, outcomes)

    def _record_execution(
        self, decision: DelegationDecision, outcomes: list[ChildOutcome]
    ) -> DelegationBatch:
        batch = DelegationBatch(
            round=self._rounds,
            route=decision.route,
            decision=decision,
            children=tuple(outcomes),
            totals=_totals(outcomes),
            batch_span_ms=max((outcome.finished_offset_ms for outcome in outcomes), default=0.0),
            max_observed_concurrency=self._max_active_children,
        )
        self._batches.append(batch)
        return batch

    def _preparation_failure(
        self,
        decision: DelegationDecision,
        specs: list[DelegatedTaskSpec],
        failed_worker_id: str | None,
        code: str,
        message: str,
    ) -> DelegationBatch:
        denied = []
        for spec in specs:
            worker_id = self._worker_id(spec)
            affected = failed_worker_id is None or worker_id == failed_worker_id
            denied.append(
                ChildOutcome(
                    key=spec.key,
                    worker_id=worker_id,
                    profile_id=spec.profile_id,
                    status=ChildStatus.DENIED,
                    success=False,
                    error_code=code if affected else "context_wave_denied",
                    error_message=(
                        message if affected else "another child in this wave failed preparation"
                    ),
                )
            )
        batch = DelegationBatch(
            round=self._rounds, route=decision.route, decision=decision, children=tuple(denied)
        )
        self._batches.append(batch)
        return batch

    def _internal_preparation_failure(
        self, decision: DelegationDecision, specs: list[DelegatedTaskSpec]
    ) -> DelegationBatch:
        self._internal_failure = "Dynamic worker wave could not be prepared"
        return self._preparation_failure(
            decision, specs, None, "delegation_internal_error", self._internal_failure
        )

    # -- plan context ---------------------------------------------------------

    def _independent_consumption_keys(self, request: DelegateTasksInput) -> frozenset[str]:
        dynamic = self.dynamic_context
        if dynamic is None or dynamic.independent_consumption is None:
            return frozenset()
        requirement = dynamic.independent_consumption
        # Only earlier completed children whose outputs were published for this parent can prove
        # the declared input. This runs under the existing wave serialization lock.
        eligible = {
            (child.worker_id, child.ref_id)
            for batch in self._batches
            for child in batch.children
            if child.success
            and child.status == ChildStatus.COMPLETED
            and child.key in requirement.producer_keys
        }
        proven = set()
        for spec in request.tasks:
            try:
                selected = dynamic.preflight_consumption(spec)
            except ContextError:
                # An otherwise admissible proposal still reaches the original prepare_wave
                # diagnostics. A ref-only proposal obtains no routing evidence from an invalid ref.
                continue
            if selected and all(
                item in eligible
                and self.handoff_index.lookup(item[1])
                == {
                    "run_id": self.run_id,
                    "parent_task_id": self.parent_task_id,
                    "parent_agent": self.parent_agent,
                    "worker_id": item[0],
                    "key": item[0].rsplit(":", 1)[-1],
                }
                for item in selected
            ):
                proven.add(spec.key)
        return frozenset(proven)

    def plan_context(self) -> DelegationPlanContext:
        profiles = {
            profile_id: ProfileFacts(
                profile_id=profile_id,
                base_tools=tuple(profile.base_tools),
                read_only=not (_WRITE_TOOLS & set(profile.base_tools)),
                can_delegate=bool(profile.can_delegate),
            )
            for profile_id, profile in self.catalog.profiles.items()
        }
        return DelegationPlanContext(
            run_id=self.run_id,
            parent_task_id=self.parent_task_id,
            max_children=self.limits.max_children_per_call,
            profiles=profiles,
            granted_write_paths={
                profile_id: tuple(paths) for profile_id, paths in self.granted_write_paths.items()
            },
            workspace_root=self._workspace_root(),
        )

    def evidence(self) -> DelegationEvidence:
        return DelegationEvidence(
            run_id=self.run_id,
            enabled=True,
            limits=self.limits.as_dict(),
            batches=tuple(self._batches),
            totals=_totals([child for batch in self._batches for child in batch.children]),
            started_at=self._started_at,
            finished_at=self._finished_at or self._clock(),
        )

    def reader_metrics(self) -> dict[str, int]:
        return self.reader.metrics()

    async def aclose(self) -> None:
        """Freeze the evidence clock. Children are reaped by :meth:`_execute` on cancellation."""

        if self.dynamic_context is not None:
            async with self._dynamic_round_lock:
                self._finished_at = self._clock()
            return
        self._finished_at = self._clock()

    @property
    def internal_failure(self) -> str | None:
        return self._internal_failure

    @property
    def rounds(self) -> int:
        return self._rounds

    @property
    def identity_denials(self) -> int:
        return self._identity_denials

    # -- identity -------------------------------------------------------------

    def _identity_denial(self, caller: DelegationCaller) -> str | None:
        if not caller.is_main:
            return REASON_NESTED_DELEGATION
        if caller.task_id != self.parent_task_id:
            return REASON_NESTED_DELEGATION
        if caller.root != self.run_id and (
            self.dynamic_context is not None or caller.root is not None
        ):
            return REASON_NESTED_DELEGATION
        if self.tool_runtime is None:
            return REASON_RUNTIME_UNAVAILABLE
        return None

    # -- workers --------------------------------------------------------------

    def _worker_id(self, spec: DelegatedTaskSpec) -> str:
        return f"{self.parent_task_id}:r{self._rounds}:{spec.key}"

    def _create_worker(
        self, spec: DelegatedTaskSpec, view: RenderedContextView | None
    ) -> WorkerInstance:
        worker_id = self._worker_id(spec)
        worker = self.factory.create(
            parent_context=self.parent_context,
            parent_agent=self.parent_agent,
            assignment=WorkerAssignment(
                profile_id=spec.profile_id,
                task=spec.objective,
                context=spec.background,
            ),
            worker_id=worker_id,
            task_id=worker_id,
            rendered_view=view,
        )
        if self.dynamic_context is not None:
            self.dynamic_context.record_system_prompt(worker_id, worker.rendered_context)
        if self.ownership is not None:
            # Exactly the declared paths, which the router already proved are inside the Host
            # grant. A child that declares nothing owns nothing and is read-only by construction.
            self.ownership.declare(
                worker_id=worker.worker_id,
                task_id=worker.record.task_id,
                paths=tuple(spec.write_paths),
            )
        return worker

    def _build_agent(
        self, worker: WorkerInstance, usage: UsageAttributionHook
    ) -> tuple[AtlasToolAgent, RunBudgetHook | None]:
        config = worker.agent_config.model_copy(
            update={
                "max_turns": min(worker.profile.max_turns, self.limits.child_max_turns),
                "tool_security": self.tool_security,
                "provider_resilience": (
                    self.provider_resilience or worker.agent_config.provider_resilience
                ),
            }
        )
        budget_hook: RunBudgetHook | None = None
        hooks: list[Any] = []
        if self.budget_state is not None:
            budget_hook = RunBudgetHook(
                self.budget_state,
                worker=worker.worker_name,
                model=config.model,
                system_prompt=config.system_prompt,
                tool_definitions=_child_tool_definitions_text(config, self.tool_runtime),
                completion_reserve=config.max_tokens,
            )
            hooks.append(budget_hook)
        hooks.append(self.tool_runtime.conversation_hook())
        # Last, so the estimate-based admission and the conversation snapshot stay first; this
        # hook only observes the provider-reported usage.
        hooks.append(usage)
        agent = AtlasToolAgent(
            config,
            self.tool_runtime.registry,
            self.tool_runtime.executor,
            hooks=hooks,
            conversation_store=self.tool_runtime.conversation_store,
            tool_runtime=self.tool_runtime,
            budget_hook=budget_hook,
        )
        return agent, budget_hook

    # -- execution ------------------------------------------------------------

    async def _execute(
        self,
        workers: list[WorkerInstance],
        specs: list[DelegatedTaskSpec],
        views: dict[str, RenderedContextView],
        decision: DelegationDecision,
        *,
        batch_start: float,
    ) -> list[ChildOutcome]:
        gate = asyncio.Semaphore(self.limits.max_parallel_children)
        tasks = [
            asyncio.create_task(
                self._one_child(
                    worker, spec, views.get(worker.worker_id), gate=gate, batch_start=batch_start
                ),
                name=f"delegate:{worker.worker_id}",
            )
            for worker, spec in zip(workers, specs, strict=True)
        ]
        wave = asyncio.gather(*tasks)
        try:
            # Dynamic owns worker cancellation and the wait for their cleanup.
            return list(await (wave if self.dynamic_context is None else asyncio.shield(wave)))
        except (Exception, asyncio.CancelledError) as error:
            cancellation = error if isinstance(error, asyncio.CancelledError) else None
            if self.dynamic_context is None and cancellation is None:
                raise
            for task in tasks:
                if not task.done():
                    task.cancel()
            cleanup = asyncio.gather(*tasks, return_exceptions=True)
            if self.dynamic_context is None:
                await cleanup
                raise
            if cancellation is None:
                self._internal_failure = "Dynamic worker wave stopped after an internal error"
                self.internal_error = {
                    "type": type(error).__name__,
                    "message": safe_exception_message(error),
                }
            # Hold the same join through repeated parent cancellations. Only the owner above
            # cancels workers, and this scope cannot exit until their cleanup has finished.
            while True:
                try:
                    results = await asyncio.shield(cleanup)
                    break
                except asyncio.CancelledError as parent_cancel:
                    if cancellation is None:
                        cancellation = parent_cancel
            wave.exception()  # Observe the original gather even if its shield was cancelled.
            outcomes = []
            for spec, result in zip(specs, results, strict=True):
                if isinstance(result, ChildOutcome):
                    outcomes.append(result)
                    continue
                child_cancelled = isinstance(result, asyncio.CancelledError)
                outcomes.append(
                    ChildOutcome(
                        key=spec.key,
                        worker_id=self._worker_id(spec),
                        profile_id=spec.profile_id,
                        status=ChildStatus.CANCELLED if child_cancelled else ChildStatus.FAILED,
                        success=False,
                        error_code="child_cancelled"
                        if child_cancelled
                        else "delegation_internal_error",
                        error_message=(
                            "the worker wave was cancelled"
                            if child_cancelled
                            else "an internal error stopped the worker wave"
                        ),
                    )
                )
            if cancellation is not None:
                self._record_execution(decision, outcomes)
                raise cancellation from (None if cancellation is error else error)
            return outcomes

    async def _one_child(
        self,
        worker: WorkerInstance,
        spec: DelegatedTaskSpec,
        view: RenderedContextView | None,
        *,
        gate: asyncio.Semaphore,
        batch_start: float,
    ) -> ChildOutcome:
        async with gate:
            started = time.perf_counter() - batch_start
            self._active_children += 1
            self._max_active_children = max(self._max_active_children, self._active_children)
            token = set_current_task_id(worker.record.task_id)
            status = ChildStatus.FAILED
            success = False
            stop_reason: str | None = None
            turns = 0
            tool_calls = 0
            output = ""
            error_code: str | None = None
            error_message: str | None = None
            usage = UsageAttributionHook()
            budget_hook: RunBudgetHook | None = None
            try:
                agent, budget_hook = self._build_agent(worker, usage)
                result = await asyncio.wait_for(
                    agent.run(view.user_text if view is not None else spec.objective),
                    timeout=self.limits.child_timeout_seconds,
                )
                success = bool(result.success)
                stop_reason = result.stop_reason.code if result.stop_reason is not None else None
                turns = sum(1 for message in result.messages if message.role == "assistant")
                tool_calls = len(result.tool_calls)
                output = result.output or ""
                if success and not result.messages and not output:
                    # ``AgentRunner.stream`` converts a provider failure into an ``error`` event and
                    # returns without a ``done`` event; ``Agent`` then reports an empty run whose
                    # ``stop_reason`` is ``None``, which reads as success. No turn completed, so
                    # this is a failure and must not be reported as an empty answer.
                    success = False
                    error_code = "child_no_result"
                    error_message = "the model loop ended without completing a turn"
                status = ChildStatus.COMPLETED if success else ChildStatus.FAILED
                if not success:
                    error_code = error_code or stop_reason or "child_unsuccessful"
            except TimeoutError:
                status = ChildStatus.TIMEOUT
                error_code = "child_timeout"
                error_message = (
                    f"child exceeded {self.limits.child_timeout_seconds:g}s and was cancelled"
                )
            except asyncio.CancelledError:
                status = ChildStatus.CANCELLED
                error_code = "child_cancelled"
                error_message = "child was cancelled with its parent run"
                raise
            except Exception as error:  # noqa: BLE001 - a child failure is data, not control flow
                status = ChildStatus.FAILED
                error_code = "child_error"
                error_message = (
                    safe_exception_message(error)
                    if self.dynamic_context is None
                    else "the child could not complete execution"
                )
            finally:
                reset_current_task_id(token)
                self._active_children -= 1
                if (
                    self.dynamic_context is not None
                    and budget_hook is not None
                    and (reservation := budget_hook.outstanding) is not None
                ):
                    await budget_hook.state.write_off(
                        reservation, reason="Dynamic worker exited with unknown request usage"
                    )
                finished = time.perf_counter() - batch_start

            ref_id = None
            if self.dynamic_context is None:
                ref_id = self._store_result(spec, worker, output)
            elif success:
                try:
                    ref_id = self._store_result(spec, worker, output)
                except (HandoffError, OSError, ContextError, UnicodeError):
                    status, success = ChildStatus.FAILED, False
                    error_code = "handoff_publication_failed"
                    error_message = "completed output could not be published and verified"
            disclosed_output = output if self.dynamic_context is None or ref_id is not None else ""
            summary = bound_summary(disclosed_output, self.limits.result_preview_chars)
            # Attribution comes from the hook because AnyCode's usage merge discards cache
            # counters; a child that made no completed request reports zeros, never a guess.
            tokens = {
                "prompt_tokens": usage.cache_miss_tokens,
                "total_prompt_tokens": usage.prompt_tokens,
                "cache_hit_tokens": usage.cache_hit_tokens,
                "cache_miss_tokens": usage.cache_miss_tokens,
                "completion_tokens": usage.completion_tokens,
            }
            return ChildOutcome(
                key=spec.key,
                worker_id=worker.worker_id,
                profile_id=worker.profile.profile_id,
                status=status,
                success=success,
                stop_reason=stop_reason,
                turns=turns,
                tool_calls=tool_calls,
                started_offset_ms=round(started * 1000.0, 3),
                finished_offset_ms=round(finished * 1000.0, 3),
                output_chars=len(disclosed_output),
                summary=summary,
                summary_chars=len(summary),
                ref_id=ref_id,
                error_code=error_code,
                error_message=error_message,
                **tokens,
            )

    def _store_result(
        self, spec: DelegatedTaskSpec, worker: WorkerInstance, output: str
    ) -> str | None:
        if not output.strip():
            return None
        ref = self.handoff_store.put(
            producer_key=f"delegate:{worker.worker_id}",
            producer_title=f"{spec.key} ({worker.profile.profile_id})",
            content=output,
        )
        context_ref = (
            self.dynamic_context.stage_output(worker.worker_id, ref)
            if self.dynamic_context is not None
            else None
        )
        self.handoff_index.record(
            ref_id=ref.ref_id,
            parent_task_id=self.parent_task_id,
            parent_agent=self.parent_agent,
            worker_id=worker.worker_id,
            key=spec.key,
        )
        if self.dynamic_context is not None and context_ref is not None:
            self.dynamic_context.disclose_output(worker.worker_id, context_ref, ref.ref_id)
        return ref.ref_id

    # -- rendering ------------------------------------------------------------

    def render(self, batch: DelegationBatch) -> tuple[str, bool]:
        return render_batch(
            batch,
            context_disclosure=(
                self.dynamic_context.output_disclosure if self.dynamic_context is not None else None
            ),
        )

    def _static_decision(
        self,
        request: DelegateTasksInput,
        reason: str,
        gate: str,
        *,
        detail: str | None = None,
    ) -> DelegationDecision:
        from atlasos.delegation.models import ChildAdmission

        policy = self.router.policy_for(self.limits.max_children_per_call)
        return DelegationDecision(
            route=DelegationRoute.DIRECT,
            reason_codes=(reason,),
            blocked_gates=(gate,),
            children=tuple(
                ChildAdmission(
                    key=spec.key,
                    profile_id=spec.profile_id,
                    admitted=False,
                    reason_codes=(reason,),
                )
                for spec in request.tasks
            ),
            policy_version=policy.version,
            policy_digest=policy.digest(),
            frozen_decision={"detail": detail} if detail is not None else None,
        )

    def _workspace_root(self) -> str:
        policy = self.tool_security
        if policy is not None and policy.workspace_root:
            return policy.workspace_root
        return ""


def _child_tool_definitions_text(config: AgentConfig, tool_runtime: Any) -> str | None:
    """Serialize the child's real tool surface for the budget estimate.

    ``AgentRunner`` sends exactly the registry definitions allowed by ``config.tools``; the same
    filter is applied here so the prompt estimate includes the schemas the provider bills.
    """

    allowed = set(config.tools or ())
    definitions = [
        definition
        for definition in tool_runtime.registry.to_tool_defs()
        if definition.name in allowed
    ]
    if not definitions:
        return None
    return json.dumps(
        [
            {
                "name": definition.name,
                "description": definition.description,
                "input_schema": definition.input_schema,
            }
            for definition in definitions
        ],
        default=str,
        sort_keys=True,
    )


def bound_summary(output: str, limit: int) -> str:
    """Bounded, deterministic projection of a child result for the Main's conversation.

    The returned string never exceeds ``limit`` characters: the truncation notice is part of the
    budget, so a caller can treat ``limit`` as a hard cap rather than an approximation.
    """

    text = output.strip()
    if len(text) <= limit:
        return text
    marker = "\n[... more characters behind a reference]"
    keep = max(0, limit - len(marker))
    return text[:keep].rstrip() + marker


def _totals(outcomes: Iterable[ChildOutcome]) -> DelegationTotals:
    items = list(outcomes)
    return DelegationTotals(
        children_started=sum(1 for item in items if item.status is not ChildStatus.DENIED),
        children_completed=sum(1 for item in items if item.status is ChildStatus.COMPLETED),
        children_failed=sum(1 for item in items if item.status is ChildStatus.FAILED),
        children_timed_out=sum(1 for item in items if item.status is ChildStatus.TIMEOUT),
        children_cancelled=sum(1 for item in items if item.status is ChildStatus.CANCELLED),
        prompt_tokens=sum(item.prompt_tokens for item in items),
        total_prompt_tokens=sum(item.total_prompt_tokens for item in items),
        cache_hit_tokens=sum(item.cache_hit_tokens for item in items),
        cache_miss_tokens=sum(item.cache_miss_tokens for item in items),
        completion_tokens=sum(item.completion_tokens for item in items),
    )


def render_batch(
    batch: DelegationBatch,
    *,
    context_disclosure: Callable[[str], dict[str, Any] | None] | None = None,
) -> tuple[str, bool]:
    """Render one batch as a bounded JSON tool result.

    Three deterministic tiers, so the Main never receives a child transcript by accident:

    1. full projection (summaries included);
    2. summaries dropped, references kept;
    3. children reduced to ``key/status/ref_id``.
    """

    tiers = (
        _payload(batch, tier=1, context_disclosure=context_disclosure),
        _payload(batch, tier=2, context_disclosure=context_disclosure),
        _payload(batch, tier=3, context_disclosure=context_disclosure),
    )
    for index, payload in enumerate(tiers):
        text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        if len(text) <= MAX_TOOL_RESULT_CHARS:
            return text, index > 0
    return text[:MAX_TOOL_RESULT_CHARS], True


def _payload(
    batch: DelegationBatch,
    *,
    tier: int,
    context_disclosure: Callable[[str], dict[str, Any] | None] | None,
) -> dict[str, Any]:
    children: list[dict[str, Any]] = []
    for child in batch.children:
        context = context_disclosure(child.worker_id) if context_disclosure is not None else None
        extra = {"context": context} if context is not None else {}
        if tier == 3:
            children.append(
                {"key": child.key, "status": child.status.value, "ref_id": child.ref_id, **extra}
            )
            continue
        entry: dict[str, Any] = {
            "key": child.key,
            "worker_id": child.worker_id,
            "profile_id": child.profile_id,
            "status": child.status.value,
            "success": child.success,
            "stop_reason": child.stop_reason,
            "turns": child.turns,
            "tool_calls": child.tool_calls,
            "started_offset_ms": child.started_offset_ms,
            "finished_offset_ms": child.finished_offset_ms,
            "prompt_tokens": child.prompt_tokens,
            "total_prompt_tokens": child.total_prompt_tokens,
            "cache_hit_tokens": child.cache_hit_tokens,
            "cache_miss_tokens": child.cache_miss_tokens,
            "completion_tokens": child.completion_tokens,
            "output_chars": child.output_chars,
            "ref_id": child.ref_id,
            "error_code": child.error_code,
            "error_message": child.error_message,
            **extra,
        }
        entry["summary"] = child.summary if tier == 1 else ""
        if tier == 2:
            entry["summary_omitted"] = True
        children.append(entry)
    payload: dict[str, Any] = {
        "route": batch.route.value,
        "reason_codes": list(batch.decision.reason_codes),
        "blocked_gates": list(batch.decision.blocked_gates),
        "policy_version": batch.decision.policy_version,
        "max_wave_width": batch.decision.max_wave_width,
        "max_observed_concurrency": batch.max_observed_concurrency,
        "children": children,
    }
    refs = [child.ref_id for child in batch.children if child.ref_id]
    if refs:
        payload["handoff"] = {
            "tool": DELEGATE_READ_TOOL,
            "refs": refs,
            "note": (
                "Each summary above is a bounded projection. Call delegate.read with a ref_id and "
                "an offset to page through the complete child output."
            ),
        }
    if batch.route is DelegationRoute.DIRECT:
        payload["next"] = (
            "No subworker was created. Complete this work yourself; if the plan was refused, "
            "change the plan (independent, read-only, context-supplied subtasks) or proceed."
        )
    return payload


def _refusal_payload(reason: str, decision: DelegationDecision | None) -> str:
    payload: dict[str, Any] = {
        "route": DelegationRoute.DIRECT.value,
        "reason_codes": [reason],
        "children": [],
    }
    if decision is not None:
        payload["blocked_gates"] = list(decision.blocked_gates)
        payload["policy_version"] = decision.policy_version
    payload["next"] = "No subworker was created. Continue in this agent loop."
    return json.dumps(payload, sort_keys=True)


__all__ = [
    "DelegationLimits",
    "DelegationService",
    "bound_summary",
    "render_batch",
]
