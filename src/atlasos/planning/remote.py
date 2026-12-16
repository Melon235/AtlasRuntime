"""Read-only MCP composition over the existing Planner, Context Plane and AnyCode executor.

Only the Host can supply the per-node server map. The proposal schema stays unchanged.
The final node consumes declared context only. Writes are separate Workbench actions.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from anycode.runstore.store import FilesystemRunStore
from anycode.tools.executor import ToolExecutor
from anycode.types import AgentConfig, ExecutionContext, LLMToolDef

from atlasos.planning.executor import (
    AdapterFactory,
    PlannedExecutionAdapter,
    PlannedExecutionResult,
)
from atlasos.planning.ir import (
    FrozenExecutionPlan,
    FrozenPlanNode,
    PlanError,
    RawPlanCandidate,
    ValidatedNodeInfo,
)
from atlasos.planning.json_handoff import JSONHandoff
from atlasos.planning.read_receipts import ReadReceipts, ReadTurns
from atlasos.planning.session import PlanningRun
from atlasos.planning.turns import WorkerTurns
from atlasos.remote_mcp import RemoteMCPServer
from atlasos.tools.conversation import CURRENT_TASK_ID, AtlasToolAgent
from atlasos.tools.remote_scope import ReadScope, read_scope, read_tools
from atlasos.trajectory.recorder import TrajectoryRecorder
from atlasos.workers.factory import ScopedWorkerFactory
from atlasos.workers.models import WorkerAssignment
from atlasos.workers.store import WorkerStore


@dataclass(frozen=True)
class RemotePlanResult:
    execution: PlannedExecutionResult
    events: dict[str, list[dict[str, Any]]]
    workers: dict[str, Any]


class RemoteGraphTools:
    """One scoped registry per node; the scheduler and publication gate remain unchanged."""

    def __init__(
        self,
        plan: FrozenExecutionPlan,
        run: PlanningRun,
        root: Path,
        timeout: float,
        keepalive_interval: float | None = 20,
    ):
        self.plan = plan
        self.root = root
        self.worker_timeout = timeout
        self.keepalive_interval = keepalive_interval
        self.read_receipts = (
            ReadReceipts(plan.run_id, run.read_contract) if run.read_contract else None
        )
        self.active: set[str] = set()
        self.scopes: dict[str, ReadScope] = {}
        self.lifecycle: list[str] = []
        self.execution_evidence: dict[str, Any] = {}
        self.json_handoffs: dict[str, JSONHandoff] = {}
        self.closed = False
        self.recorder = TrajectoryRecorder(
            FilesystemRunStore(root / "trajectory"), plan.run_id, model=plan.model
        )
        self.factory = ScopedWorkerFactory(
            model=plan.model,
            provider=plan.provider,
            catalog=run._catalog,
            store=WorkerStore(root / "workers.json"),
            trajectory_recorder=self.recorder,
            # No file, command, delegation or other profile tool is inherited.
            tool_allowlist=frozenset(),
        )
        self.turns = {
            n.node_id: ReadTurns(n.max_turns, n.node_id, self.read_receipts)
            if self.read_receipts
            else WorkerTurns(n.max_turns, closeout=False, ready=lambda: False, handoff=None)
            for n in plan.nodes
        }

    def requests_open(self) -> bool:
        return not self.closed

    def start_node(self, node: FrozenPlanNode):
        if self.closed or node.node_id in self.active:
            raise PlanError("invalid remote worker lifecycle", reason_code="MCP_WORKER_INACTIVE")
        self.active.add(node.node_id)

    async def finish_node(self, node: FrozenPlanNode) -> str | None:
        events = self.scopes[node.node_id].events
        if any(e["kind"] in ("mcp_failed", "mcp_unknown", "mcp_denied") for e in events):
            return "MCP_TOOL_FAILED"
        return None

    async def attach(
        self, stack: AsyncExitStack, node: FrozenPlanNode, server: RemoteMCPServer | None
    ):
        key = node.node_id
        self.scopes[key] = await stack.enter_async_context(
            read_scope(
                server,
                run_id=self.plan.run_id,
                node_id=key,
                agent_id=node.agent_id,
                run_dir=self.root,
                scopes=node.granted_capabilities,
                recorder=self.recorder,
                receipts=self.read_receipts,
                keepalive_interval=self.keepalive_interval,
                permit=lambda: (
                    not self.closed and key in self.active and CURRENT_TASK_ID.get() == key
                ),
            )
        )
        self.definitions_for(node)

    def definitions_for(self, node: FrozenPlanNode) -> tuple[LLMToolDef, ...]:
        defs = tuple(self.scopes[node.node_id].registry.to_tool_defs())
        if tuple(sorted(d.name for d in defs)) != node.allowed_tools:
            raise PlanError("MCP worker tools changed", reason_code="TOOL_SCHEMA_DRIFT")
        return defs

    def build_agent(
        self, config: AgentConfig, node: FrozenPlanNode, **kwargs: Any
    ) -> AtlasToolAgent:
        scope = self.scopes[node.node_id]
        worker = self.factory.create(
            parent_context=ExecutionContext(
                principal="user:mcp-plan", attributes={"run_id": self.plan.run_id}
            ),
            parent_agent="user:mcp-plan",
            assignment=WorkerAssignment(profile_id=node.profile_alias, task=node.objective),
            worker_id=node.node_id,
            task_id=node.node_id,
            _operating_scope=node.granted_capabilities,
        )
        if worker.agent_config.name != node.agent_id:
            raise PlanError(
                "identity differs from the frozen grant", reason_code="UNAUTHORIZED_AGENT"
            )
        typed = config.model_copy(
            update={
                "execution_context": worker.agent_config.execution_context,
                "tool_security": scope.security,
            }
        )
        return AtlasToolAgent(
            typed,
            scope.registry,
            cast(ToolExecutor, scope.runtime.executor),
            hooks=[self.turns[node.node_id], scope.runtime.conversation_hook()],
            conversation_store=scope.runtime.conversation_store,
            tool_runtime=scope.runtime,
            on_unavailable_tool=lambda *_: scope.events.append(
                {"kind": "mcp_denied", "node_id": node.node_id}
            ),
            **kwargs,
        )


async def run_remote_plan(
    run: PlanningRun,
    *,
    model: str,
    servers: Mapping[str, RemoteMCPServer],
    run_dir: Path,
    adapter_factory: AdapterFactory,
    candidate: RawPlanCandidate | None = None,
    worker_timeout: float = 120,
    keepalive_interval: float | None = 20,
) -> RemotePlanResult:
    """Execute an issued proposal or a static graph with explicit, read-only Host grants."""
    if not servers or not 0 < worker_timeout <= 1800 or not callable(adapter_factory):
        raise ValueError("invalid remote plan configuration")
    grants = {key: RemoteMCPServer.model_validate(val) for key, val in servers.items()}
    contract = run.read_contract
    if contract is not None and (
        grants.keys() != contract.nodes.keys()
        or any(
            read_tools(grants[r.node], f"{r.profile}:{r.node}") != (r.tool,) for r in contract.rules
        )
    ):
        raise PlanError("read grant mismatch", reason_code="MCP_SCOPE_DENIED")

    def resolve(info: ValidatedNodeInfo) -> tuple[str, ...]:
        node = info.node
        if (
            info.normalized_read_paths
            or info.normalized_write_paths
            or node.workspace_intent.mode != "read_only"
        ):
            raise PlanError(
                "MCP-only graphs cannot request workspace tools", reason_code="MCP_SCOPE_DENIED"
            )
        server = grants.get(node.node_id)
        if not server:
            return ()
        return read_tools(server, f"{node.profile_alias}:{node.node_id}")

    plan = (
        run.freeze_static(candidate, model=model, host_tools=resolve)
        if candidate is not None
        else run.freeze(model=model, _host_tools=resolve)
    )
    if plan.final_node in grants or set(grants) - {node.node_id for node in plan.nodes}:
        raise PlanError(
            "MCP grants must target existing non-final workers", reason_code="MCP_SCOPE_DENIED"
        )
    await asyncio.to_thread(run_dir.mkdir, mode=0o700, parents=True, exist_ok=False)
    budget = await run._admit_execution(plan)
    try:
        graph = RemoteGraphTools(plan, run, run_dir, worker_timeout, keepalive_interval)
        async with AsyncExitStack() as stack:
            for node in plan.nodes:
                await graph.attach(stack, node, grants.get(node.node_id))
            try:
                result = await PlannedExecutionAdapter()._run_admitted(
                    plan,
                    budget_state=budget,
                    adapter_factory=adapter_factory,
                    on_progress=None,
                    graph_tools=graph,
                    finalize_budget=False,
                )
            finally:
                graph.closed = True
    finally:
        budget.finalize()
    return RemotePlanResult(
        result, {k: s.events for k, s in graph.scopes.items()}, graph.execution_evidence
    )
