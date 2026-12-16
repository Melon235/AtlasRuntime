"""Planned DAG execution seam over AnyCode 0.9.0, Context Core, and RunBudgetState.

Phase 0/1 confirmed that AnyCode 0.9.0 invokes wave tasks even when a predecessor failed in
``TaskQueue``. ``PlannedExecutionEngine`` subclasses ``AtlasContextEngine`` and installs a
pre-run gate in ``_run_wave_task`` that:

1. Verifies all predecessors in ``scheduler_edges`` (execution edges + producer context bindings)
   reached terminal ``completed`` status before any model or tool request is started; otherwise
   fails the task with ``BLOCKED_DEPENDENCY``.
2. Publishes and authorizes required/optional ``ContextBindingSpec`` inputs through
   ``RunScopedContextStore``, ``ContextAuthorization``, ``ContextResolver``, and
   ``render_context_view`` before invoking the agent; missing required context fails with
   ``MISSING_REQUIRED_CONTEXT`` and zero model/tool calls.
3. Enforces the frozen node's Host system prompt, tool allowlist, max turns, and shared
   ``RunBudgetState`` without mutating or re-planning the frozen plan.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Literal, get_args

from anycode import TeamConfig
from anycode.core.agent import Agent
from anycode.plugins.registry import register_provider_factory
from anycode.providers.resilience import ProviderUnavailableError
from anycode.security.redaction import safe_exception_message
from anycode.tasks.queue import TaskQueue
from anycode.types import (
    AgentConfig,
    AgentRunResult,
    Handoff,
    LLMAdapter,
    LLMChatOptions,
    LLMMessage,
    LLMResponse,
    LLMStreamOptions,
    LLMToolDef,
    OrchestratorConfig,
    OrchestratorEvent,
    RouteDecision,
    StopReasonCode,
    StreamEvent,
    Task,
    TextBlock,
    TokenUsage,
    ToolUseBlock,
)
from pydantic import BaseModel

from atlasos.budget import (
    BudgetReservation,
    RunBudgetExhausted,
    RunBudgetHook,
    RunBudgetState,
    prompt_tokens_from_usage,
)
from atlasos.context.fingerprints import context_content_digest
from atlasos.context.models import (
    ContextBlock,
    ContextCorrupt,
    ContextDenied,
    ContextError,
    ContextKind,
    ContextMissing,
    ContextScope,
    ContextScopeMismatch,
    ScopedContextRef,
)
from atlasos.context.resolve import ContextAuthorization, ContextRequest, ContextResolver
from atlasos.context.store import RunScopedContextStore
from atlasos.context.view_renderer import render_context_view
from atlasos.integrations.anycode_engine import AtlasContextEngine
from atlasos.metrics.fingerprint import full_prompt_hash
from atlasos.planning.coding_tools import GraphTools
from atlasos.planning.compiler import PLANNED_ADAPTER_PROVIDER
from atlasos.planning.delivery import DeliveryError, PreparedDelivery, prepare_delivery
from atlasos.planning.ir import (
    PLANNED_CONTEXT_POLICY_ID,
    ContextBindingSpec,
    FrozenExecutionPlan,
    FrozenPlanNode,
    PlanError,
)
from atlasos.planning.json_handoff import JSONHandoff
from atlasos.planning.read_receipts import ReadReceipts
from atlasos.planning.session import PlanningRun
from atlasos.planning.turns import WorkerTurns
from atlasos.tools.conversation import CURRENT_TASK_ID, reset_current_task_id, set_current_task_id

if TYPE_CHECKING:
    from atlasos.planning.remote import RemoteGraphTools

_EMPTY_USAGE = TokenUsage(input_tokens=0, output_tokens=0)

AdapterFactory = Callable[[str], LLMAdapter]
_ACTIVE_PLANNED_DISPATCH: ContextVar[Callable[[str], LLMAdapter] | None] = ContextVar(
    "atlasos_planned_adapter_dispatch", default=None
)


async def _planned_provider_factory(**_: Any) -> LLMAdapter:
    dispatch = _ACTIVE_PLANNED_DISPATCH.get()
    if dispatch is None:
        raise RuntimeError("planned adapter dispatch called outside an active execution session")
    node_id = CURRENT_TASK_ID.get()
    if not node_id:
        raise RuntimeError("planned adapter dispatch requires an active trusted node_id")
    return dispatch(node_id)


register_provider_factory(PLANNED_ADAPTER_PROVIDER, _planned_provider_factory)


@dataclass(frozen=True)
class NodeExecutionRecord:
    """Auditable per-node execution and gate record."""

    node_id: str
    title: str
    agent_id: str
    status: str
    reason_code: str | None
    blocked_by: tuple[str, ...]
    published_ports: tuple[str, ...]
    context_evidence: dict[str, Any] | None
    first_adapter_request: dict[str, Any] | None
    output: str | None
    token_usage: TokenUsage
    delivery_issue: str | None = None
    worker_stop_reason: str | None = None


@dataclass(frozen=True)
class PlannedExecutionResult:
    """Normalized outcome of executing one ``FrozenExecutionPlan``."""

    run_id: str
    plan_digest: str
    status: str
    final_output: str
    nodes: dict[str, NodeExecutionRecord]
    execution_order: tuple[str, ...]
    budget: dict[str, Any]
    snapshot_identity: dict[str, str]
    host_resolved_grants: dict[str, dict[str, Any]]
    dependency_admission: dict[str, dict[str, Any]]
    execution_usage: dict[str, Any]
    failure_code: str | None = None
    failure_message: str | None = None


class _UnsentRequestMismatch(PlanError):
    pre_send = True


class _InvalidWorkerUsage(PlanError):
    def __init__(self) -> None:
        super().__init__("Worker usage missing or invalid", reason_code="PROVIDER_USAGE_UNKNOWN")


@dataclass
class _WorkerRequestEvidence:
    """Record the disposition applied to one request in the shared budget."""

    transport: Literal["stream", "chat"]
    max_tokens: int
    stop_reason: str | None = None
    terminal_digest: str | None = None
    reservation: BudgetReservation | None = None
    settlement: Literal["pending", "reported", "written_off", "released", "rejected"] = "pending"
    usage: TokenUsage | None = None
    reason_code: str | None = None
    received_event: bool = False
    request_sha256: str | None = None
    tool_names: tuple[str, ...] = ()
    turn: int | None = None
    turn_phase: str | None = None
    admission_rejection: dict[str, int] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "transport": self.transport,
            **({"turn": self.turn, "turn_phase": self.turn_phase} if self.turn is not None else {}),
            **(
                {"admission_rejection": self.admission_rejection}
                if self.admission_rejection
                else {}
            ),
            "max_tokens": self.max_tokens,
            "stop_reason": self.stop_reason,
            **(
                {"request_sha256": self.request_sha256, "tool_names": list(self.tool_names)}
                if self.request_sha256 is not None
                else {}
            ),
            "reservation_id": self.reservation.request_id if self.reservation else None,
            "reserved_tokens": self.reservation.reserved_tokens if self.reservation else None,
            "settlement": self.settlement,
            "reason_code": self.reason_code,
            "input_tokens": prompt_tokens_from_usage(self.usage)
            if self.usage is not None
            else None,
            "output_tokens": self.usage.output_tokens if self.usage is not None else None,
        }


class _PlannedObservedAdapter:
    """Check frozen identity and observe actual requests at the registered Adapter."""

    def __init__(
        self,
        adapter: LLMAdapter,
        *,
        node: FrozenPlanNode,
        model: str,
        max_tokens: int,
        expected_user_text: Callable[[], str | None],
        sink: dict[str, dict[str, Any]],
        error_sink: dict[str, tuple[str, str]],
        budget_state: RunBudgetState,
        requests: list[_WorkerRequestEvidence],
        expected_tools: tuple[LLMToolDef, ...] = (),
        capture_request_identity: bool = False,
        request_allowed: Callable[[], bool] | None = None,
        json_handoff: JSONHandoff | None = None,
        turns: WorkerTurns | None = None,
    ) -> None:
        self._adapter = adapter
        self._node = node
        self._model = model
        self._max_tokens = max_tokens
        self._expected_user_text = expected_user_text
        self._expected_tools = expected_tools
        self._capture_request_identity = capture_request_identity
        self._request_allowed = request_allowed
        self._json_handoff = json_handoff
        self._turns = turns
        self._sink = sink
        self._error_sink = error_sink
        self._budget = budget_state
        # Use the same prompt estimate as the existing budget hook. Reservation ownership
        # belongs to this adapter because AnyCode can make two calls in one turn.
        self._estimate = RunBudgetHook(
            budget_state,
            worker=node.agent_id,
            model=model,
            system_prompt=node.system_prompt,
            completion_reserve=max_tokens,
            tool_definitions=(
                json.dumps(
                    [tool.model_dump(mode="json") for tool in expected_tools], sort_keys=True
                )
                if expected_tools
                else None
            ),
        ).estimate_prompt_tokens
        self._estimate_text_only = RunBudgetHook(
            budget_state,
            worker=node.agent_id,
            model=model,
            system_prompt=node.system_prompt,
            completion_reserve=max_tokens,
        ).estimate_prompt_tokens
        self._requests = requests

    @property
    def name(self) -> str:
        return self._adapter.name

    def _observe(self, messages: list[LLMMessage], options: LLMChatOptions) -> None:
        if self._request_allowed is not None and not self._request_allowed():
            raise _UnsentRequestMismatch(
                "graph workspace is fenced",
                reason_code="WORKSPACE_UNCERTAIN",
            )
        system_digest = context_content_digest(options.system_prompt or "")
        if (
            system_digest != self._node.system_prompt_sha256
            or options.model != self._model
            or options.max_tokens != self._max_tokens
            or tuple(options.tools or ()) != self._expected_tools
        ):
            raise _UnsentRequestMismatch(
                "outgoing Worker options differ from the frozen Host spec",
                reason_code="REQUEST_IDENTITY_DRIFT",
            )
        if self._node.node_id in self._sink:
            return
        expected_user = self._expected_user_text()
        first_user = next((m for m in messages if m.role == "user"), None)
        if (
            expected_user is None
            or first_user is None
            or len(first_user.content) != 1
            or not isinstance(first_user.content[0], TextBlock)
            or first_user.content[0].text != expected_user
        ):
            raise _UnsentRequestMismatch(
                "outgoing Worker input differs from the authorized rendering",
                reason_code="REQUEST_IDENTITY_DRIFT",
            )
        self._sink[self._node.node_id] = {
            "boundary": "registered_llm_adapter",
            "hash_covers": ["system_prompt", "messages", "tool_definitions"],
            "message_system_tools_sha256": full_prompt_hash(
                options.system_prompt, messages, options.tools
            ),
            "model": options.model,
            "model_matches_host": True,
            "user_text_sha256": context_content_digest(expected_user),
            "user_matches_render": True,
            "system_matches_host": True,
        }

    @asynccontextmanager
    async def _reserve_request[T: LLMChatOptions](
        self,
        transport: Literal["stream", "chat"],
        messages: list[LLMMessage],
        options: T,
    ) -> AsyncIterator[tuple[_WorkerRequestEvidence, T]]:
        request = _WorkerRequestEvidence(transport, self._max_tokens)
        if self._turns is not None:
            request.turn = self._turns.used
            request.turn_phase = self._turns.phase
        text_only = request.turn_phase == "text_only"
        estimate = self._estimate_text_only if text_only else self._estimate
        self._requests.append(request)
        try:
            reservation = await self._budget.admit(
                worker=self._node.agent_id,
                prompt_estimate=estimate(messages),
                completion_reserve=self._max_tokens,
            )
        except RunBudgetExhausted as error:
            request.settlement = "rejected"
            request.reason_code = "BUDGET_EXHAUSTED"
            # Capture this admission before yielding to any concurrent worker.
            rejection = self._budget.last_admission_rejection or {}
            if rejection.get("worker") == self._node.agent_id:
                request.admission_rejection = {
                    key: rejection[key]
                    for key in (
                        "used_tokens",
                        "reserved_tokens",
                        "written_off_tokens",
                        "remaining_tokens",
                        "raw_prompt_estimate",
                        "scaled_prompt_estimate",
                        "completion_reserve",
                        "estimated_tokens",
                    )
                    if type(rejection.get(key)) is int and rejection[key] >= 0
                }
            message = safe_exception_message(error)
            self._error_sink[self._node.node_id] = (request.reason_code, message)
            # AnyCode treats this exception as terminal instead of trying a chat fallback.
            raise ProviderUnavailableError(self.name, message) from error
        except asyncio.CancelledError:
            request.settlement = "rejected"
            request.reason_code = "REQUEST_CANCELLED"
            raise

        request.reservation = reservation
        try:
            self._observe(messages, options)
            # Check the full frozen grant before narrowing the outgoing surface.
            outgoing = options.model_copy(update={"tools": None}) if text_only else options
            request.tool_names = tuple(tool.name for tool in outgoing.tools or ())
            request.request_sha256 = full_prompt_hash(
                outgoing.system_prompt, messages, outgoing.tools
            )
            yield request, outgoing
        except (Exception, asyncio.CancelledError, GeneratorExit) as error:
            code = error.reason_code if isinstance(error, PlanError) else "PROVIDER_FAILURE"
            message = safe_exception_message(error)
            self._error_sink[self._node.node_id] = (code, message)
            if request.settlement == "pending":
                request.reason_code = code
                if getattr(error, "pre_send", False) is True and not request.received_event:
                    await self._budget.abandon(reservation, reason=code)
                    request.settlement = "released"
                else:
                    await self._budget.write_off(reservation, reason=code)
                    request.settlement = "written_off"
            if isinstance(error, (_UnsentRequestMismatch, _InvalidWorkerUsage)) or (
                self._json_handoff and self._json_handoff.attempted and isinstance(error, Exception)
            ):
                # A Host rejection or invalid terminal response can't be repaired by resending.
                raise ProviderUnavailableError(self.name, message) from error
            raise

    async def _settle_response(
        self, request: _WorkerRequestEvidence, response: LLMResponse
    ) -> None:
        reason = response.stop_reason
        request.stop_reason = (
            reason
            if reason in ("end_turn", "tool_use", "max_tokens", "content_filter")
            else "unknown"
        )
        if reason == "end_turn" and not any(isinstance(b, ToolUseBlock) for b in response.content):
            text = "".join(b.text for b in response.content if isinstance(b, TextBlock))
            # Reject malformed text at delivery, without losing reported usage.
            with suppress(UnicodeEncodeError):
                request.terminal_digest = context_content_digest(text)
        usage = getattr(response, "usage", None)
        if not isinstance(usage, TokenUsage):
            raise _InvalidWorkerUsage()
        counts = (
            usage.input_tokens,
            usage.cache_read_input_tokens,
            usage.cache_creation_input_tokens,
            usage.output_tokens,
        )
        # AnyCode uses an all-zero TokenUsage when the Provider omits usage.
        if any(type(value) is not int or value < 0 for value in counts) or not any(counts):
            raise _InvalidWorkerUsage()
        reservation = request.reservation
        assert reservation is not None
        assert request.settlement == "pending"
        prompt, output = sum(counts[:3]), counts[3]
        try:
            await self._budget.settle(reservation, prompt_tokens=prompt, completion_tokens=output)
        except asyncio.CancelledError:
            # The known response survives cancellation at settlement. Settle is idempotent.
            await self._budget.settle(reservation, prompt_tokens=prompt, completion_tokens=output)
            request.usage = usage
            request.settlement = "reported"
            raise
        request.usage = usage
        request.settlement = "reported"
        self._error_sink.pop(self._node.node_id, None)

    async def chat(self, messages: list[LLMMessage], options: LLMChatOptions) -> LLMResponse:
        async with self._reserve_request("chat", messages, options) as (request, outgoing):
            response = await self._adapter.chat(messages, outgoing)
            await self._settle_response(request, response)
            return response

    async def stream(
        self, messages: list[LLMMessage], options: LLMStreamOptions
    ) -> AsyncIterator[StreamEvent]:
        async with self._reserve_request("stream", messages, options) as (request, outgoing):
            async for event in self._adapter.stream(messages, outgoing):
                if event.type == "error":
                    if isinstance(event.data, Exception):
                        raise event.data
                    raise RuntimeError("Worker adapter produced a stream error")
                request.received_event = True
                if event.type == "done":
                    if not isinstance(event.data, LLMResponse) or request.usage is not None:
                        raise _InvalidWorkerUsage()
                    await self._settle_response(request, event.data)
                yield event
            if request.usage is None:
                raise PlanError(
                    "Worker stream ended without usage", reason_code="PROVIDER_USAGE_UNKNOWN"
                )


def _settled_worker_usage(requests: list[_WorkerRequestEvidence]) -> TokenUsage:
    reported = [request.usage for request in requests if request.usage is not None]
    return TokenUsage(
        input_tokens=sum(usage.input_tokens for usage in reported),
        output_tokens=sum(usage.output_tokens for usage in reported),
        cache_read_input_tokens=sum(usage.cache_read_input_tokens for usage in reported),
        cache_creation_input_tokens=sum(usage.cache_creation_input_tokens for usage in reported),
    )


def _context_error_code(error: ContextError) -> str:
    if isinstance(error, ContextDenied):
        return "CONTEXT_DENIED"
    if isinstance(error, ContextScopeMismatch):
        return "CONTEXT_SCOPE_MISMATCH"
    if isinstance(error, ContextCorrupt):
        return "CONTEXT_CORRUPT"
    if isinstance(error, ContextMissing):
        return "MISSING_REQUIRED_CONTEXT"
    return "CONTEXT_INVALID"


class PlannedExecutionEngine(AtlasContextEngine):
    """AnyCode seam enforcing predecessor terminal success, context authz, and frozen bounds."""

    def __init__(
        self,
        config: OrchestratorConfig,
        *,
        frozen_plan: FrozenExecutionPlan,
        store: RunScopedContextStore,
        evidence_refs: dict[str, ScopedContextRef],
        budget_state: RunBudgetState,
        graph_tools: GraphTools | RemoteGraphTools | None = None,
    ) -> None:
        super().__init__(
            config,
            prompt_builder=self._build_planned_prompt,
            tool_runtime=None,
            budget_state=None,
            compaction=None,
            checkpoint_store=None,
        )
        self._frozen_plan = frozen_plan
        self._store = store
        self._evidence_refs = dict(evidence_refs)
        self._planned_budget_state = budget_state
        self._graph_tools = graph_tools

        self._nodes_by_id = {node.node_id: node for node in frozen_plan.nodes}
        self._nodes_by_title = {node.title: node for node in frozen_plan.nodes}
        self._nodes_by_agent = {node.agent_id: node for node in frozen_plan.nodes}
        self._id_by_title = {node.title: node.node_id for node in frozen_plan.nodes}

        predecessors: dict[str, set[str]] = {node.node_id: set() for node in frozen_plan.nodes}
        for edge in frozen_plan.scheduler_edges:
            predecessors[edge.target_node].add(edge.source_node)
        self._predecessors = {k: tuple(sorted(v)) for k, v in predecessors.items()}

        bindings_by_consumer: dict[str, list[ContextBindingSpec]] = {
            node.node_id: [] for node in frozen_plan.nodes
        }
        bindings_by_producer: dict[str, list[ContextBindingSpec]] = {}
        for binding in frozen_plan.context_bindings:
            bindings_by_consumer[binding.consumer_node].append(binding)
            if binding.producer_node is not None:
                bindings_by_producer.setdefault(binding.producer_node, []).append(binding)
        self._bindings_by_producer = {k: tuple(v) for k, v in bindings_by_producer.items()}
        self._bindings_by_consumer = {k: tuple(v) for k, v in bindings_by_consumer.items()}

        self._published_ports: dict[tuple[str, str], ScopedContextRef] = {}
        self._published_task_outputs: dict[str, ScopedContextRef] = {}
        self._prepared_prompts: dict[str, str] = {}
        self._context_evidence: dict[str, dict[str, Any]] = {}
        self._first_adapter_requests: dict[str, dict[str, Any]] = {}
        self._adapter_errors: dict[str, tuple[str, str]] = {}
        self._worker_requests: dict[str, list[_WorkerRequestEvidence]] = {}
        self._node_records: dict[str, NodeExecutionRecord] = {}
        self._execution_order: list[str] = []

    def prepared_prompt(self, node_id: str) -> str | None:
        return self._prepared_prompts.get(node_id)

    def node_records(self) -> dict[str, NodeExecutionRecord]:
        return dict(self._node_records)

    def execution_order(self) -> tuple[str, ...]:
        return tuple(self._execution_order)

    def first_adapter_requests(self) -> dict[str, dict[str, Any]]:
        return self._first_adapter_requests

    def adapter_errors(self) -> dict[str, tuple[str, str]]:
        return self._adapter_errors

    def worker_requests(self, node_id: str) -> list[_WorkerRequestEvidence]:
        return self._worker_requests.setdefault(node_id, [])

    def _build_planned_prompt(self, task: Task, queue: TaskQueue) -> str:
        del queue
        node = self._nodes_by_title.get(task.title)
        if node is None:
            raise PlanError(f"unknown task title {task.title!r}", reason_code="UNKNOWN_NODE")
        prompt = self._prepared_prompts.get(node.node_id)
        if prompt is None:
            raise PlanError(
                f"task {node.node_id!r} reached prompt builder without prepared context",
                reason_code="CONTEXT_NOT_PREPARED",
            )
        return prompt

    def build_agent(
        self,
        config: AgentConfig | dict[str, object],
        *,
        output_schema: type[BaseModel] | None = None,
    ) -> Agent:
        typed = AgentConfig.model_validate(config) if isinstance(config, dict) else config
        frozen_node = self._nodes_by_agent.get(typed.name)
        if frozen_node is None:
            raise PlanError(
                f"agent {typed.name!r} is outside the frozen plan",
                reason_code="UNAUTHORIZED_AGENT",
            )
        if (
            typed.model != self._frozen_plan.model
            or typed.provider != self._frozen_plan.provider
            or typed.max_tokens != self._frozen_plan.max_tokens
            or typed.system_prompt != frozen_node.system_prompt
            or typed.max_turns != frozen_node.max_turns
            or typed.tools != list(frozen_node.allowed_tools)
        ):
            raise PlanError(
                "AnyCode agent differs from the frozen Worker spec",
                reason_code="AGENT_CONFIG_DRIFT",
            )
        if self._graph_tools is not None:
            return self._graph_tools.build_agent(typed, frozen_node, output_schema=output_schema)
        return super().build_agent(typed, output_schema=output_schema)

    async def _run_wave_task(
        self,
        task: Task,
        queue: TaskQueue,
        team: Any,
        route_decision: RouteDecision | None = None,
        handoffs: list[Handoff] | None = None,
    ) -> tuple[str, AgentRunResult] | None:
        node = self._nodes_by_title.get(task.title)
        if node is None:
            queue.fail(task.id, f"UNKNOWN_NODE: {task.title!r}")
            return None

        # Gate 1: Verify every scheduler predecessor reached terminal "completed" status.
        live_by_id = {
            self._id_by_title[item.title]: item
            for item in queue.list()
            if item.title in self._id_by_title
        }
        blocked_preds = [
            pred_id
            for pred_id in self._predecessors[node.node_id]
            if live_by_id.get(pred_id) is None
            or live_by_id[pred_id].status != "completed"
            or pred_id not in self._node_records
            or self._node_records[pred_id].status != "completed"
        ]
        if blocked_preds:
            message = f"BLOCKED_DEPENDENCY: blocked by predecessors {sorted(blocked_preds)}"
            queue.fail(task.id, message)
            self._node_records[node.node_id] = NodeExecutionRecord(
                node_id=node.node_id,
                title=node.title,
                agent_id=node.agent_id,
                status="blocked_dependency",
                reason_code="BLOCKED_DEPENDENCY",
                blocked_by=tuple(sorted(blocked_preds)),
                published_ports=(),
                context_evidence=None,
                first_adapter_request=None,
                output=message,
                token_usage=_EMPTY_USAGE,
            )
            return (
                node.agent_id,
                AgentRunResult(
                    success=False,
                    output=message,
                    messages=[],
                    token_usage=_EMPTY_USAGE,
                    tool_calls=[],
                ),
            )

        token = set_current_task_id(node.node_id)
        try:
            # Gate 2: Publish node task block & authorize/resolve all context bindings via Core.
            try:
                rendered_user_text = self._prepare_node_context(node)
            except ContextError as error:
                reason_code = _context_error_code(error)
                message = f"{reason_code}: {error}"
                queue.fail(task.id, message)
                self._node_records[node.node_id] = NodeExecutionRecord(
                    node_id=node.node_id,
                    title=node.title,
                    agent_id=node.agent_id,
                    status="failed",
                    reason_code=reason_code,
                    blocked_by=(),
                    published_ports=(),
                    context_evidence=None,
                    first_adapter_request=None,
                    output=message,
                    token_usage=_EMPTY_USAGE,
                )
                return (
                    node.agent_id,
                    AgentRunResult(
                        success=False,
                        output=message,
                        messages=[],
                        token_usage=_EMPTY_USAGE,
                        tool_calls=[],
                    ),
                )

            self._prepared_prompts[node.node_id] = rendered_user_text

            # Gate 3: Pre-check shared run budget before starting worker/model.
            if self._planned_budget_state.stop_reason is not None:
                message = f"BUDGET_EXHAUSTED: {self._planned_budget_state.stop_reason}"
                queue.fail(task.id, message)
                self._node_records[node.node_id] = NodeExecutionRecord(
                    node_id=node.node_id,
                    title=node.title,
                    agent_id=node.agent_id,
                    status="failed",
                    reason_code="BUDGET_EXHAUSTED",
                    blocked_by=(),
                    published_ports=(),
                    context_evidence=self._context_evidence.get(node.node_id),
                    first_adapter_request=None,
                    output=message,
                    token_usage=_EMPTY_USAGE,
                )
                return (
                    node.agent_id,
                    AgentRunResult(
                        success=False,
                        output=message,
                        messages=[],
                        token_usage=_EMPTY_USAGE,
                        tool_calls=[],
                    ),
                )

            self._execution_order.append(node.node_id)
            graph = self._graph_tools
            if graph is None:
                outcome = await super()._run_wave_task(task, queue, team, route_decision, handoffs)
            else:
                graph.start_node(node)
                try:
                    async with asyncio.timeout(graph.worker_timeout):
                        outcome = await super()._run_wave_task(
                            task, queue, team, route_decision, handoffs
                        )
                except TimeoutError:
                    message = "Graph worker exceeded its Host time limit."
                    self._adapter_errors[node.node_id] = ("GRAPH_WORKER_TIMEOUT", message)
                    outcome = (
                        node.agent_id,
                        AgentRunResult(
                            success=False,
                            output=message,
                            messages=[],
                            tool_calls=[],
                            token_usage=_EMPTY_USAGE,
                        ),
                    )
        finally:
            if self._graph_tools is not None:
                self._graph_tools.active.discard(node.node_id)
            reset_current_task_id(token)

        if outcome is None:
            self._node_records[node.node_id] = NodeExecutionRecord(
                node_id=node.node_id,
                title=node.title,
                agent_id=node.agent_id,
                status="failed",
                reason_code="UNASSIGNED_TASK",
                blocked_by=(),
                published_ports=(),
                context_evidence=self._context_evidence.get(node.node_id),
                first_adapter_request=self._first_adapter_requests.get(node.node_id),
                output=None,
                token_usage=_EMPTY_USAGE,
            )
            return None

        assignee, agent_result = outcome
        native_stop = agent_result.stop_reason.code if agent_result.stop_reason else None
        adapter_error = self._adapter_errors.pop(node.node_id, None)
        if self._graph_tools is not None:
            graph_error = await self._graph_tools.finish_node(node)
            if graph_error and adapter_error is None:
                adapter_error = (graph_error, graph_error.replace("_", " ").lower())
            handoff = self._graph_tools.json_handoffs.get(node.node_id)
            if (
                handoff
                and handoff.attempted
                and adapter_error is None
                and not handoff.accepts_correction(agent_result.output)
            ):
                adapter_error = ("CONTEXT_INVALID", "JSON correction was not an exact restatement")
        delivery: PreparedDelivery | None = None
        delivery_issue: str | None = None
        requests = self.worker_requests(node.node_id)
        bindings = self._bindings_by_producer.get(node.node_id)
        original_output = agent_result.output
        reads: ReadReceipts | None = getattr(self._graph_tools, "read_receipts", None)
        if adapter_error is None and agent_result.success and (bindings or reads is not None):
            # Stage the complete set before making even one reference visible.
            terminal = requests[-1] if requests and requests[-1].settlement == "reported" else None
            try:
                delivery = prepare_delivery(
                    node,
                    bindings or (),
                    original_output,
                    stop_reason=terminal.stop_reason if terminal else None,
                    terminal_digest=terminal.terminal_digest if terminal else None,
                )
                if reads is not None:
                    reads.verify(node.node_id, original_output)
            except DeliveryError as error:
                delivery = None
                delivery_issue = error.issue
                adapter_error = (error.reason_code, str(error))

        reason_code: str | None = None
        if adapter_error is not None:
            reason_code, message = adapter_error
            agent_result = agent_result.model_copy(update={"success": False, "output": message})
            queue.fail(task.id, message)
        elif not agent_result.success:
            reason_code = "TASK_EXECUTION_FAILED"
        elif delivery is not None:
            self._publish_delivery(node, delivery)

        self._node_records[node.node_id] = NodeExecutionRecord(
            node_id=node.node_id,
            title=node.title,
            agent_id=node.agent_id,
            status="completed" if agent_result.success else "failed",
            reason_code=reason_code,
            blocked_by=(),
            published_ports=tuple(sorted(delivery.ports)) if delivery else (),
            delivery_issue=delivery_issue,
            worker_stop_reason=(
                native_stop
                if native_stop is None or native_stop in get_args(StopReasonCode)
                else "unknown"
            ),
            context_evidence=self._context_evidence.get(node.node_id),
            first_adapter_request=self._first_adapter_requests.get(node.node_id),
            output=(original_output if delivery_issue and reads is None else agent_result.output),
            token_usage=_settled_worker_usage(requests),
        )
        return assignee, agent_result

    def _publish_delivery(self, node: FrozenPlanNode, delivery: PreparedDelivery) -> None:
        task_ref = None
        if delivery.task_output is not None:
            task_ref = self._store.append_exact(
                ContextBlock(
                    block_id=f"task-output:{node.node_id}",
                    kind=ContextKind.DEPENDENCY_OUTPUT,
                    content=delivery.task_output,
                    version=1,
                    source=f"anycode_task:{node.node_id}",
                    task_id=node.node_id,
                    owner_agent_id=node.agent_id,
                ),
                producer_id=node.agent_id,
            )
        port_refs: dict[tuple[str, str], ScopedContextRef] = {}
        for name, content in delivery.ports.items():
            ref = self._store.append_exact(
                ContextBlock(
                    block_id=f"port-output:{node.node_id}:{name}",
                    kind=ContextKind.DEPENDENCY_OUTPUT,
                    content=content,
                    version=1,
                    source=f"planned_port:{node.node_id}.{name}",
                    task_id=f"{node.node_id}.{name}",
                    owner_agent_id=node.agent_id,
                ),
                producer_id=node.agent_id,
            )
            port_refs[(node.node_id, name)] = ref
        if task_ref is not None:
            self._published_task_outputs[node.node_id] = task_ref
        self._published_ports.update(port_refs)

    def _prepare_node_context(self, node: FrozenPlanNode) -> str:
        scope = self._store.scope
        own_ref = self._store.append_exact(
            ContextBlock(
                block_id=f"task:{node.node_id}",
                kind=ContextKind.TASK,
                content=node.objective,
                version=1,
                source="atlas_planned_node",
                task_id=node.node_id,
                owner_agent_id=node.agent_id,
            ),
            producer_id="host:plan-compiler",
        )
        required_refs: list[ScopedContextRef] = [own_ref]
        optional_refs: list[ScopedContextRef] = []
        grants: set[ScopedContextRef] = {own_ref}
        optional_port_omissions: list[dict[str, str]] = []

        for binding in self._bindings_by_consumer[node.node_id]:
            if binding.source_kind == "evidence_ref":
                assert binding.evidence_id is not None
                if binding.evidence_id not in node.evidence_handles:
                    raise ContextDenied(
                        f"evidence {binding.evidence_id!r} not granted to {node.node_id!r}"
                    )
                ev_ref = self._evidence_refs.get(binding.evidence_id)
                if ev_ref is None:
                    if binding.required:
                        raise ContextMissing(
                            f"required pinned evidence {binding.evidence_id!r} is missing"
                        )
                    optional_port_omissions.append(
                        {
                            "input_slot": binding.input_slot,
                            "evidence_id": binding.evidence_id,
                            "reason": "optional_evidence_not_published",
                        }
                    )
                    continue
                grants.add(ev_ref)
                (required_refs if binding.required else optional_refs).append(ev_ref)
            elif binding.source_kind == "task_output":
                assert binding.producer_node is not None
                out_ref = self._published_task_outputs.get(binding.producer_node)
                if out_ref is None:
                    if binding.required:
                        raise ContextMissing(
                            f"required task output from {binding.producer_node!r} was not published"
                        )
                    optional_port_omissions.append(
                        {
                            "input_slot": binding.input_slot,
                            "producer_node": binding.producer_node,
                            "output_port": "__task_output__",
                            "reason": "optional_task_output_not_published",
                        }
                    )
                    continue
                grants.add(out_ref)
                (required_refs if binding.required else optional_refs).append(out_ref)
            else:
                assert binding.producer_node is not None and binding.output_port is not None
                source_port = (binding.producer_node, binding.output_port)
                port_ref = self._published_ports.get(source_port)
                if port_ref is None:
                    if binding.required:
                        raise ContextMissing(
                            f"required producer port {binding.producer_node}.{binding.output_port} "
                            "was not published"
                        )
                    optional_port_omissions.append(
                        {
                            "input_slot": binding.input_slot,
                            "producer_node": binding.producer_node,
                            "output_port": binding.output_port,
                            "reason": "optional_port_not_published",
                        }
                    )
                    continue
                grants.add(port_ref)
                (required_refs if binding.required else optional_refs).append(port_ref)

        consumer_id = json.dumps([node.node_id, node.agent_id], separators=(",", ":"))
        authority = ContextAuthorization(
            scope=scope,
            consumer_id=consumer_id,
            policy_id=PLANNED_CONTEXT_POLICY_ID,
            grants=frozenset(grants),
        )
        request = ContextRequest(
            scope=scope,
            consumer_id=consumer_id,
            required=tuple(required_refs),
            optional=tuple(optional_refs),
        )
        view = ContextResolver(self._store, authority=authority).resolve(request)
        rendered = render_context_view(view, task_title=node.title)
        self._context_evidence[node.node_id] = {
            "protocol": "unified_v1",
            "node_id": node.node_id,
            "agent_id": node.agent_id,
            "policy_id": view.policy_id,
            "requested_refs": [asdict(ref) for ref in (*required_refs, *optional_refs)],
            "resolved_refs": [asdict(ref) for ref in view.resolved_refs],
            "rendered_refs": [asdict(ref) for ref in rendered.rendered_refs],
            "omissions": [asdict(item) for item in view.omissions],
            "optional_port_omissions": optional_port_omissions,
            "view_fingerprint": view.fingerprint,
            "render_fingerprint": rendered.fingerprint,
        }
        return rendered.user_text


class PlannedExecutionAdapter:
    """Host entrypoint executing a verified ``FrozenExecutionPlan`` once."""

    async def run(
        self,
        frozen_plan: FrozenExecutionPlan,
        *,
        run: PlanningRun,
        adapter_factory: AdapterFactory,
        on_progress: Callable[[OrchestratorEvent], None] | None = None,
    ) -> PlannedExecutionResult:
        if run.read_contract is not None:
            raise PlanError(
                "use run_remote_plan for contracted reads", reason_code="MCP_SCOPE_DENIED"
            )
        if not callable(adapter_factory):
            raise PlanError(
                "invalid Host execution configuration", reason_code="INVALID_EXECUTION_CONFIG"
            )
        budget_state = await run._admit_execution(frozen_plan)
        return await self._run_admitted(
            frozen_plan,
            budget_state=budget_state,
            adapter_factory=adapter_factory,
            on_progress=on_progress,
        )

    async def _run_admitted(
        self,
        frozen_plan: FrozenExecutionPlan,
        *,
        budget_state: RunBudgetState,
        adapter_factory: AdapterFactory,
        on_progress: Callable[[OrchestratorEvent], None] | None,
        finalize_budget: bool = True,
        graph_tools: GraphTools | RemoteGraphTools | None = None,
    ) -> PlannedExecutionResult:
        snapshot_identity = {
            "snapshot_id": frozen_plan.snapshot_id,
            "commit_sha": frozen_plan.request.repo_snapshot.commit_sha,
            "snapshot_digest": frozen_plan.snapshot_digest,
        }
        host_resolved_grants = {
            node.node_id: {
                "agent_id": node.agent_id,
                "profile_alias": node.profile_alias,
                "granted_capabilities": list(node.granted_capabilities),
                "allowed_tools": list(node.allowed_tools),
                "workspace_intent_mode": node.workspace_intent_mode,
                "read_paths": list(node.read_paths),
                "write_paths": list(node.write_paths),
                "evidence_handles": list(node.evidence_handles),
            }
            for node in frozen_plan.nodes
        }

        # Step 3: Populate RunScopedContextStore with Host-pinned evidence only.
        scope = ContextScope(frozen_plan.run_id)
        store = RunScopedContextStore(scope)
        evidence_refs: dict[str, ScopedContextRef] = {}
        for ev_id, ev in sorted(frozen_plan.pinned_evidence.items()):
            ev_content = (
                f"[{ev.path}:{ev.start_line}-{ev.end_line} sha256={ev.content_sha256}]\n"
                f"{ev.excerpt}"
            )
            evidence_refs[ev_id] = store.append_exact(
                ContextBlock(
                    block_id=f"evidence:{ev_id}",
                    kind=ContextKind.DEPENDENCY_OUTPUT,
                    content=ev_content,
                    version=1,
                    source=(
                        f"repo_snapshot:{ev.snapshot_id}:{ev.path}:{ev.start_line}-{ev.end_line}"
                    ),
                    task_id=f"evidence:{ev_id}",
                    owner_agent_id="host:repo-explorer",
                ),
                producer_id="host:repo-explorer",
            )

        engine = PlannedExecutionEngine(
            OrchestratorConfig(
                max_concurrency=frozen_plan.request.host_policy_snapshot.max_concurrency,
                on_progress=on_progress,
            ),
            frozen_plan=frozen_plan,
            store=store,
            evidence_refs=evidence_refs,
            budget_state=budget_state,
            graph_tools=graph_tools,
        )

        def _dispatch(node_id: str) -> LLMAdapter:
            frozen_node = frozen_plan.node(node_id)
            try:
                raw_adapter = adapter_factory(node_id)
            except Exception as error:
                engine.adapter_errors()[node_id] = (
                    "PROVIDER_FAILURE",
                    safe_exception_message(error),
                )
                raise
            return _PlannedObservedAdapter(
                raw_adapter,
                node=frozen_node,
                model=frozen_plan.model,
                max_tokens=frozen_plan.max_tokens,
                expected_user_text=lambda: engine.prepared_prompt(node_id),
                sink=engine.first_adapter_requests(),
                error_sink=engine.adapter_errors(),
                budget_state=budget_state,
                requests=engine.worker_requests(node_id),
                expected_tools=graph_tools.definitions_for(frozen_node) if graph_tools else (),
                capture_request_identity=graph_tools is not None,
                request_allowed=graph_tools.requests_open if graph_tools else None,
                json_handoff=graph_tools.json_handoffs.get(node_id) if graph_tools else None,
                turns=graph_tools.turns[node_id] if graph_tools else None,
            )

        token = _ACTIVE_PLANNED_DISPATCH.set(_dispatch)
        cancellation = False
        try:
            tasks, agents = frozen_plan.execution_specs()
            team = engine.create_team(
                frozen_plan.team_name, TeamConfig(name=frozen_plan.team_name, agents=agents)
            )
            team_result = await engine.run_tasks(team, tasks)
        except asyncio.CancelledError:
            cancellation = True
            raise
        finally:
            try:
                await engine.close()
            finally:
                if graph_tools is not None:
                    records = engine.node_records()
                    started = set(engine.execution_order())
                    graph_tools.execution_evidence = {
                        node.node_id: {
                            "status": records[node.node_id].status
                            if node.node_id in records
                            else (
                                ("cancelled" if cancellation else "interrupted")
                                if node.node_id in started
                                else "not_started"
                            ),
                            "reason_code": records[node.node_id].reason_code
                            if node.node_id in records
                            else None,
                            "delivery_issue": records[node.node_id].delivery_issue
                            if node.node_id in records
                            else None,
                            "worker_id": node.node_id,
                            "worker_execution": graph_tools.turns[node.node_id].evidence(
                                records[node.node_id].worker_stop_reason
                                if node.node_id in records
                                else None
                            ),
                            "agent_id": node.agent_id,
                            "profile": node.profile_alias,
                            "allowed_tools": node.allowed_tools,
                            "granted_capabilities": node.granted_capabilities,
                            "read_paths": node.read_paths,
                            "write_paths": node.write_paths,
                            "tool_definitions": [
                                item.model_dump(mode="json")
                                for item in graph_tools.definitions_for(node)
                            ],
                            "context": engine._context_evidence.get(node.node_id),
                            "json_handoff": (
                                {
                                    "issue": check.issue,
                                    "attempted": check.attempted,
                                    "status": check.status,
                                }
                                if (check := graph_tools.json_handoffs.get(node.node_id))
                                else None
                            ),
                            "first_adapter_request": engine.first_adapter_requests().get(
                                node.node_id
                            ),
                            "requests": [
                                req.as_dict() for req in engine.worker_requests(node.node_id)
                            ],
                        }
                        for node in frozen_plan.nodes
                    }
                    graph_tools.lifecycle.append("workers_reaped")

                _ACTIVE_PLANNED_DISPATCH.reset(token)
                budget_snapshot = (
                    budget_state.finalize() if finalize_budget else budget_state.as_dict()
                )

        records = engine.node_records()
        all_completed = (
            team_result.success
            and len(records) == len(frozen_plan.nodes)
            and all(rec.status == "completed" for rec in records.values())
        )
        final_record = records.get(frozen_plan.final_node)
        final_output = (
            (final_record.output or "")
            if all_completed and final_record is not None and final_record.status == "completed"
            else ""
        )

        failure_code: str | None = None
        failure_message: str | None = None
        if not all_completed:
            for rec in records.values():
                if rec.status != "completed" and rec.reason_code is not None:
                    failure_code = rec.reason_code
                    failure_message = (
                        f"Context delivery failed ({rec.delivery_issue})"
                        if rec.delivery_issue
                        else rec.output
                    )
                    break
            if failure_code is None:
                failure_code = "EXECUTION_FAILED"
                failure_message = "one or more planned nodes did not complete"

        dependency_admission = {
            node_id: {
                # A bad correction fails after this worker consumed its authorized context.
                "admitted": rec.status in ("completed", "failed")
                and (
                    rec.first_adapter_request is not None
                    or rec.reason_code
                    not in (
                        "BLOCKED_DEPENDENCY",
                        "MISSING_REQUIRED_CONTEXT",
                        "CONTEXT_DENIED",
                        "CONTEXT_SCOPE_MISMATCH",
                        "CONTEXT_CORRUPT",
                        "CONTEXT_INVALID",
                    )
                ),
                "status": rec.status,
                "reason_code": rec.reason_code,
                "blocked_by": list(rec.blocked_by),
                "delivery_issue": rec.delivery_issue,
            }
            for node_id, rec in sorted(records.items())
        }
        usage_by_node: dict[str, dict[str, Any]] = {}
        for node_id, rec in sorted(records.items()):
            requests = engine.worker_requests(node_id)
            unknown = sum(request.settlement == "written_off" for request in requests)
            known = sum(request.settlement == "reported" for request in requests)
            known_input = prompt_tokens_from_usage(rec.token_usage)
            known_output = rec.token_usage.output_tokens
            usage_by_node[node_id] = {
                "worker_stop_reason": rec.worker_stop_reason,
                "usage_status": ("mixed" if known else "unknown")
                if unknown
                else ("reported" if known else "not_sent"),
                "input_tokens": None if unknown else known_input,
                "output_tokens": None if unknown else known_output,
                "known_input_tokens": known_input,
                "known_output_tokens": known_output,
                "unknown_requests": unknown,
                "requests": [request.as_dict() for request in requests],
            }
        known_input = sum(usage["known_input_tokens"] for usage in usage_by_node.values())
        known_output = sum(usage["known_output_tokens"] for usage in usage_by_node.values())
        unknown_requests = sum(usage["unknown_requests"] for usage in usage_by_node.values())
        execution_usage = {
            "input_tokens": None if unknown_requests else known_input,
            "output_tokens": None if unknown_requests else known_output,
            "known_input_tokens": known_input,
            "known_output_tokens": known_output,
            "unknown_requests": unknown_requests,
            "by_node": usage_by_node,
        }
        return PlannedExecutionResult(
            run_id=frozen_plan.run_id,
            plan_digest=frozen_plan.plan_digest,
            status="succeeded" if all_completed else "failed",
            final_output=final_output,
            nodes=records,
            execution_order=engine.execution_order(),
            budget=budget_snapshot,
            snapshot_identity=snapshot_identity,
            host_resolved_grants=host_resolved_grants,
            dependency_admission=dependency_admission,
            execution_usage=execution_usage,
            failure_code=failure_code,
            failure_message=failure_message,
        )
