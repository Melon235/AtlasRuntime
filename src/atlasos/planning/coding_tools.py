"""Scoped file authority for the Host-issued graph workspace."""

from __future__ import annotations

import asyncio
import shlex
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from anycode.contracts.models import PolicyDecision
from anycode.identity.policy import PolicyEnforcer, PolicyRequest
from anycode.runstore.store import FilesystemRunStore
from anycode.sandbox import SandboxCommand
from anycode.tools.executor import ToolExecutor
from anycode.tools.idempotency import SQLiteToolIdempotencyStore
from anycode.types import (
    AgentConfig,
    ExecutionContext,
    LLMToolDef,
    ToolResult,
    ToolSecurityPolicy,
    ToolUseBlock,
    ToolUseContext,
)

from atlasos.actions.policy import ActionPolicy, ActionRule
from atlasos.app.goal_sandbox import GoalSandbox
from atlasos.ledger import SQLiteActionLedgerStore
from atlasos.ledger.identity import ActionIdentityProvider
from atlasos.ownership.manifest import build_manifest
from atlasos.ownership.models import OWNERSHIP_MODE_ENFORCE, PROVENANCE_HOST, OwnedPathDeclaration
from atlasos.ownership.policy import WorkspaceOwnershipPolicy
from atlasos.planning.coding_artifacts import WorkspaceSeal, digest
from atlasos.planning.ir import FrozenExecutionPlan, FrozenPlanNode, PlanError
from atlasos.planning.json_handoff import JSONHandoff, required_json_producers
from atlasos.planning.turns import WorkerTurns
from atlasos.sandbox.models import ProjectSandboxBinding
from atlasos.sandbox.tools import MAX_GOVERNED_FILE_BYTES, RecoveredFileRead
from atlasos.tool_outcomes import KnownToolError
from atlasos.tools.conversation import CURRENT_TASK_ID, AtlasToolAgent
from atlasos.tools.registry import ProviderSafeToolRegistry
from atlasos.tools.runtime import AtlasToolRuntime
from atlasos.trajectory.context import current_call_trajectory
from atlasos.trajectory.models import TrajectoryCorrelation, canonical_digest
from atlasos.trajectory.recorder import TrajectoryRecorder
from atlasos.workers.catalog import WorkerCatalog
from atlasos.workers.factory import ScopedWorkerFactory
from atlasos.workers.models import WorkerAssignment
from atlasos.workers.store import WorkerStore

_MUTATION_TOOLS = frozenset({"file_edit", "file_write"})
GRAPH_FILE_TOOLS = _MUTATION_TOOLS | {"file_read"}
_GRAPH_PRINCIPAL = "host:graph-coding"
_PATH_CHECK = """import os, stat, sys
root, path, cap = sys.argv[1:]
parts = path.split('/')
current = root
for index in range(len(parts) + 1):
    if index:
        current = os.path.join(current, parts[index - 1])
    info = os.lstat(current)
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 1024:
        sys.exit(3)
    if index < len(parts) and not stat.S_ISDIR(info.st_mode):
        sys.exit(3)
    if index == len(parts):
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > int(cap):
            sys.exit(3)
print('REGULAR')
"""


class _NodeToolRegistry(ProviderSafeToolRegistry):
    """Project file arguments for this worker while retaining the original executors."""

    def __init__(self, source: ProviderSafeToolRegistry, node: FrozenPlanNode) -> None:
        super().__init__()
        self.node = node
        for tool in source.list():
            if tool.name in node.allowed_tools:
                self.register(tool)

    def to_tool_defs(self) -> list[LLMToolDef]:
        # The registry renders fresh JSON schemas. Only these model-facing copies are edited.
        definitions = super().to_tool_defs()
        for tool in definitions:
            reads = tool.name == "file_read"
            paths = self.node.read_paths if reads else self.node.write_paths
            access = "read" if reads else "write"
            tool.input_schema["properties"]["path"].update(
                description=f"Exact workspace-relative path from this node's {access} grant.",
                enum=list(paths),
            )
        return definitions


class GraphTools:
    """Build exact worker surfaces and enforce calls using the existing action runtime."""

    def __init__(
        self,
        plan: FrozenExecutionPlan,
        sandbox: GoalSandbox,
        run_dir: Path,
        catalog: WorkerCatalog,
        *,
        seal: Callable[
            [FrozenPlanNode, dict[str, tuple[str, ...]]], Awaitable[WorkspaceSeal | None]
        ],
        worker_timeout: float,
        json_fence_repair: bool = False,
        turn_closeout: bool = False,
    ) -> None:
        self.plan = plan
        self.sandbox = sandbox
        self._seal = seal
        self.worker_timeout = worker_timeout
        self.seal: WorkspaceSeal | None = None
        self._sealing = False
        self.execution_evidence: dict[str, Any] = {}
        self.lifecycle: list[str] = []
        self.completed_writes: dict[str, set[str]] = {}
        self.nodes = {node.node_id: node for node in plan.nodes}
        self.active: set[str] = set()
        self.in_flight: set[asyncio.Task[Any]] = set()
        self.closed = False
        self.uncertain = False
        self.binding_id = sandbox.binding.binding_id
        self.binding_digest = sandbox.sandbox_tools.manager.continuity_digest(
            sandbox.sandbox_tools.task_id
        )
        declarations = tuple(
            OwnedPathDeclaration(
                node.node_id, node.node_id, node.write_paths, provenance=PROVENANCE_HOST
            )
            for node in plan.nodes
        )
        self.manifest = build_manifest(
            run_id=plan.run_id, workspace_root=sandbox.workspace_root, declarations=declarations
        )
        self.ownership = WorkspaceOwnershipPolicy(self.manifest, mode=OWNERSHIP_MODE_ENFORCE)
        self.recorder = TrajectoryRecorder(
            FilesystemRunStore(run_dir / "trajectory"), plan.run_id, model=plan.model
        )
        self.ledger = SQLiteActionLedgerStore(run_dir / "ledger.db")
        self.idempotency = SQLiteToolIdempotencyStore(run_dir / "idempotency.db")
        # Absent until the first successful read, then available once per grant.
        self._read_restart_available: dict[tuple[str, str], bool] = {}
        sandbox.sandbox_tools.configure_governed_files(
            self.check_file,
            claim_read_recovery=(
                self._claim_read_recovery
                if sandbox.config.sandbox.graph_read_offset_recovery
                else None
            ),
        )
        self.runtime = AtlasToolRuntime(
            plan.run_id,
            sandbox_tools=sandbox.sandbox_tools,
            native_allowlist=GRAPH_FILE_TOOLS,
            action_policy=ActionPolicy(
                name="graph-coding",
                default="DENY",
                rules=tuple(
                    ActionRule(id=action, decision="ALLOW", action=f"filesystem.{action}")
                    for action in ("read", "write")
                ),
            ),
            action_external_policy=PolicyEnforcer(self, fail_closed=True),
            action_ledger=self.ledger,
            idempotency_store=self.idempotency,
            trajectory_recorder=self.recorder,
            execution_integrity_mode="record",
            pre_execution_denials_retry_safe=True,
        )
        self._registries = {
            node.node_id: _NodeToolRegistry(self.runtime.registry, node) for node in plan.nodes
        }
        self.factory = ScopedWorkerFactory(
            model=plan.model,
            provider=plan.provider,
            store=WorkerStore(run_dir / "workers.json"),
            catalog=catalog,
            trajectory_recorder=self.recorder,
            available_tools={
                tool for profile in catalog.profiles.values() for tool in profile.base_tools
            },
        )
        self.outcomes: list[dict[str, Any]] = []
        self.failed_operations: dict[str, set[tuple[str, str]]] = {}
        self.json_handoffs = {
            key: JSONHandoff(
                lambda node_id=key: (
                    json_fence_repair
                    and self.requests_open()
                    and node_id in self.active
                    and not self.failed_operations.get(node_id)
                )
            )
            for key in required_json_producers(plan)
        }
        self.turns = {
            node.node_id: WorkerTurns(
                node.max_turns,
                closeout=(
                    turn_closeout
                    and node.profile_alias == "coding_worker"
                    and bool(node.allowed_tools)
                ),
                ready=lambda item=node: self._ready_for_delivery(item),
                handoff=self.json_handoffs.get(node.node_id),
            )
            for node in plan.nodes
        }

    def _ready_for_delivery(self, node: FrozenPlanNode) -> bool:
        return (
            self.requests_open()
            and node.node_id in self.active
            and not self.failed_operations.get(node.node_id)
            and (
                not node.write_paths or any(self.completed_writes.get(p) for p in node.write_paths)
            )
        )

    def requests_open(self) -> bool:
        return not self.closed and not self.uncertain

    def _claim_read_recovery(self, path: str) -> bool:
        """Allow one restart per node and exact grant, never clear a pending failure."""
        node = CURRENT_TASK_ID.get()
        if not node or node not in self.active or not self.requests_open():
            return False
        key = (node, path)
        if not self._read_restart_available.get(key):
            return False
        if ("file_read", path) in self.failed_operations.get(node, ()):
            return False
        self._read_restart_available[key] = False
        return True

    def start_node(self, node: FrozenPlanNode) -> None:
        if not self.requests_open():
            raise PlanError(
                "graph workspace is no longer available", reason_code="WORKSPACE_UNCERTAIN"
            )
        if node.allowed_tools and any(
            self.nodes[active].allowed_tools
            and (node.write_paths or self.nodes[active].write_paths)
            for active in self.active
        ):
            raise PlanError(
                "graph workspace stages overlap", reason_code="WORKSPACE_STAGE_CONFLICT"
            )
        self.active.add(node.node_id)

    async def finish_node(self, node: FrozenPlanNode) -> str | None:
        if self.uncertain:
            raise PlanError("tool effects are uncertain", reason_code="WORKSPACE_UNCERTAIN")
        if node.write_paths:
            if self.in_flight:
                raise PlanError(
                    "file operations survived the Writer", reason_code="WORKSPACE_UNCERTAIN"
                )
            self._sealing = True
            try:
                self.seal = await self._seal(
                    node, {path: tuple(ids) for path, ids in self.completed_writes.items()}
                )
            finally:
                self._sealing = False
            if self.seal is None:
                return "GRAPH_WRITE_MISSING"
            self.lifecycle.append("workspace_sealed")
        if self.failed_operations.get(node.node_id):
            return "GRAPH_TOOL_FAILED"
        if self.turns[node.node_id].issue:
            return "TASK_EXECUTION_FAILED"
        return None

    def definitions_for(self, node: FrozenPlanNode) -> tuple[LLMToolDef, ...]:
        definitions = tuple(self._registries[node.node_id].to_tool_defs())
        if {item.name for item in definitions} != set(node.allowed_tools) or (
            node.node_id == self.plan.final_node and node.allowed_tools
        ):
            raise PlanError(
                "runtime tools differ from the frozen grant", reason_code="TOOL_SCHEMA_DRIFT"
            )
        return definitions

    def build_agent(
        self, config: AgentConfig, node: FrozenPlanNode, **kwargs: Any
    ) -> AtlasToolAgent:
        worker = self.factory.create(
            parent_context=ExecutionContext(
                principal=_GRAPH_PRINCIPAL,
                attributes={"run_id": self.plan.run_id, "binding_id": self.binding_id},
            ),
            parent_agent=_GRAPH_PRINCIPAL,
            assignment=WorkerAssignment(profile_id=node.profile_alias, task=node.objective),
            worker_id=node.node_id,
            task_id=node.node_id,
            _operating_scope=node.granted_capabilities,
        )
        typed = config.model_copy(
            update={
                "execution_context": worker.agent_config.execution_context,
                "tool_security": ToolSecurityPolicy(workspace_root=self.sandbox.workspace_root),
            }
        )
        handoff = self.json_handoffs.get(node.node_id)
        return AtlasToolAgent(
            typed,
            self._registries[node.node_id],
            cast(ToolExecutor, self),
            hooks=[
                *([handoff] if handoff else []),
                self.turns[node.node_id],
                self.runtime.conversation_hook(),
            ],
            output_validators=[handoff] if handoff else None,
            conversation_store=self.runtime.conversation_store,
            tool_runtime=self.runtime,
            on_unavailable_tool=self.record_unavailable_tool,
            **kwargs,
        )

    def record_unavailable_tool(
        self, block: ToolUseBlock, correlation: TrajectoryCorrelation
    ) -> None:
        reason = "GRAPH_TOOL_NOT_GRANTED"
        path = block.input.get("path")
        identity = {
            "run_id": self.plan.run_id,
            "node_id": correlation.task_id,
            "worker_id": correlation.worker_id,
            "tool": block.name,
            "binding_id": self.binding_id,
            "call_id": block.id,
            "model_response_id": correlation.model_response_id,
            "ordinal": correlation.ordinal,
        }
        occurrence_id = canonical_digest(identity)
        self.outcomes.append(
            {
                **identity,
                "occurrence_id": occurrence_id,
                "path": path if isinstance(path, str) and len(path) <= 512 else None,
                "authorization": "denied",
                "status": "denied_before_execution",
                "reason": reason,
                "dispatched": False,
                "sandbox_operation": False,
            }
        )
        self.recorder.record_action_decision(
            phase="preflight",
            decision="DENY",
            decision_source="registry",
            tool_id=block.name,
            call_id=block.id,
            occurrence_id=occurrence_id,
            policy_rule_id=None,
            decision_basis_digest=self.plan.plan_digest,
            action_digest=occurrence_id,
            input_digest=canonical_digest(block.input),
            tool_binding_digest="",
            reason_codes=(reason,),
            scope_alignment=None,
            reviewer_verdict=None,
            external_policy_outcome=None,
            correlation=correlation.model_copy(update={"sandbox_binding_id": self.binding_id}),
        )

    async def check_file(self, binding: ProjectSandboxBinding, logical: str) -> bool:
        if (
            self.closed
            or self.uncertain
            or binding.binding_id != self.binding_id
            or not logical.startswith(binding.workspace_root + "/")
        ):
            return False
        path = logical.removeprefix(binding.workspace_root + "/")
        arguments = [binding.workspace_root, path, str(MAX_GOVERNED_FILE_BYTES)]
        command = "python3 -I -B -c " + shlex.join([_PATH_CHECK, *arguments])
        observed = await self.sandbox.sandbox_tools.provider.execute(
            binding.sandbox_handle,
            SandboxCommand(command=command, cwd=binding.workspace_root, timeout_seconds=10),
        )
        if not (observed.ok and observed.exit_code == 0 and observed.stdout.strip() == "REGULAR"):
            return False
        if self.seal is not None and not self._sealing:
            expected = dict(self.seal.file_digests).get(path)
            file = await self.sandbox.sandbox_tools.provider.read_file(
                binding.sandbox_handle, logical
            )
            if not file.ok or file.data is None or expected != digest(file.data):
                self.uncertain = True
                return False
        return True

    def _authorized(
        self,
        context: ExecutionContext | None,
        tool: str,
        path: object,
        *,
        agent: str | None = None,
    ) -> bool:
        if self.closed or self.uncertain or context is None:
            return False
        attrs = context.attributes
        worker = attrs.get("atlas_worker")
        task = CURRENT_TASK_ID.get()
        node = self.nodes.get(task) if task else None
        return bool(
            node
            and node.node_id != self.plan.final_node
            and task in self.active
            and (agent is None or agent == node.agent_id)
            and context.principal == _GRAPH_PRINCIPAL
            and attrs.get("run_id") == self.plan.run_id
            and attrs.get("task_id") == task
            and attrs.get("worker_id") == task
            and attrs.get("profile_id") == node.profile_alias
            and attrs.get("binding_id") == self.binding_id
            and isinstance(worker, dict)
            and worker.get("operating_scope") == list(node.granted_capabilities)
            and self.manifest.is_valid()
            and tool in node.allowed_tools
            and isinstance(path, str)
            and path in (node.read_paths if tool == "file_read" else node.write_paths)
        )

    async def decide(self, request: PolicyRequest) -> PolicyDecision:
        args = request.input.get("canonical_arguments")
        path = args.get("path") if isinstance(args, dict) else None
        tool = str(request.input.get("tool_name", ""))
        if self._authorized(request.context, tool, path):
            return await self.ownership.decide(request)
        return PolicyDecision(
            id=uuid4().hex,
            run_id=request.run_id,
            task_id=request.task_id,
            outcome="deny",
            policy_version="graph-coding-v1",
            correlation_id=request.correlation_id,
            reason_codes=("GRAPH_SCOPE_DENIED",),
        )

    async def execute(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        context: ToolUseContext,
        *,
        idempotency_key: str | None = None,
    ) -> ToolResult:
        node_id = CURRENT_TASK_ID.get()
        path = arguments.get("path")
        correlation = current_call_trajectory()
        audit = {
            "run_id": self.plan.run_id,
            "node_id": node_id,
            "worker_id": node_id,
            "tool": tool_name,
            "path": path if isinstance(path, str) and len(path) <= 512 else None,
            "binding_id": self.binding_id,
            "call_id": correlation.call_id if correlation else None,
            "model_response_id": correlation.model_response_id if correlation else None,
            "ordinal": correlation.ordinal if correlation else None,
        }
        if not self._authorized(
            context.execution_context, tool_name, path, agent=context.agent.name
        ):
            self.outcomes.append(
                {
                    **audit,
                    "authorization": "denied",
                    "status": "denied_before_execution",
                    "reason": "GRAPH_SCOPE_DENIED",
                    "dispatched": False,
                    "sandbox_operation": False,
                }
            )
            return KnownToolError(
                data="Graph file authority denied the call.", phase="REJECTED_BEFORE_EXECUTION"
            )
        current = asyncio.current_task()
        assert current is not None and node_id is not None and isinstance(path, str)
        self.in_flight.add(current)
        try:
            result = await self.runtime.executor.execute(
                tool_name, arguments, context, idempotency_key=idempotency_key
            )
            errors = self.failed_operations.setdefault(node_id, set())
            if isinstance(result, RecoveredFileRead):
                audit["recovery"] = "READ_OFFSET_RANGE"
            if result.is_error:
                errors.add((tool_name, path))
                if tool_name != "file_read" and result.retry_safe is not True:
                    self.uncertain = True
            else:
                if tool_name in _MUTATION_TOOLS:
                    record = self.ledger.latest_for_key_hash(
                        ActionIdentityProvider.key_hash(idempotency_key or "")
                    )
                    if (
                        record is None
                        or record.state != "COMPLETED"
                        or record.completion_kind != "EXECUTED_SUCCESS"
                        or record.run_id != self.plan.run_id
                        or record.task_id != node_id
                        or record.worker_id != node_id
                        or record.tool_name != tool_name
                        or record.resource != f"filesystem:{path}"
                    ):
                        self.uncertain = True
                        raise PlanError(
                            "completed write lacks ledger evidence", reason_code="LEDGER_DRIFT"
                        )
                    audit["action_id"] = record.action_id
                    self.completed_writes.setdefault(path, set()).add(record.action_id)
                    # A confirmed write resolves a failed mutation of the same file even when
                    # the Worker switches between the two licensed mutation tools.
                    errors.difference_update((name, path) for name in _MUTATION_TOOLS)
                else:
                    self._read_restart_available.setdefault((node_id, path), True)
                    errors.discard((tool_name, path))
            self.outcomes.append(
                {
                    **audit,
                    "status": "failed" if result.is_error else "completed",
                    "uncertain": self.uncertain,
                }
            )
            return result
        except BaseException:
            self.uncertain |= tool_name != "file_read"
            self.outcomes.append({**audit, "status": "interrupted", "uncertain": self.uncertain})
            raise
        finally:
            self.in_flight.discard(current)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        pending = tuple(self.in_flight)
        for operation in pending:
            if not operation.cancelling():
                operation.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        try:
            await self.runtime.close()
        finally:
            await self.idempotency.teardown()
        self.lifecycle.append("tool_runtime_closed")
