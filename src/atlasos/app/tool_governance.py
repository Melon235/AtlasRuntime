"""Workbench composition of existing M3/M4/M6 and Host-configured MCP clients.

Waiting for a human ends the runner and closes MCP; no waiting Worker or Sandbox is retained.
The in-memory Workbench wake handle is required to resume. Durable records remain inspectable
after process exit, but this app does not introduce automatic crash recovery.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from anycode.identity.context import ExecutionContext
from anycode.types import (
    AgentInfo,
    LLMMessage,
    MCPServerConfig,
    RunnerOptions,
    TextBlock,
    ToolSecurityPolicy,
    ToolUseBlock,
    ToolUseContext,
)

from atlasos.actions import DEFAULT_MAPPINGS, ActionCatalog, ActionMapping, ActionPolicy, ActionRule
from atlasos.actions.binding import action_digest, input_digest
from atlasos.app import workbench_projection as p
from atlasos.app import workbench_result
from atlasos.app.coding import ScriptedAdapter
from atlasos.approvals.models import ApprovalChallenge, ReviewerIdentity
from atlasos.approvals.resume import resume_execution_suspension
from atlasos.approvals.store import SQLiteApprovalStore
from atlasos.ledger import SQLiteActionLedgerStore
from atlasos.remote_mcp import RemoteMCPServer
from atlasos.suspension.batch import ExecutionSuspended
from atlasos.suspension.store import SQLiteSuspensionStore
from atlasos.tools import AtlasToolRuntime
from atlasos.tools.conversation import AtlasAgentRunner, reset_current_task_id, set_current_task_id
from atlasos.tools.mcp_governance import MCPConnection, MCPToolGrant

Scenario = Literal["read", "write", "error", "denied", "slow"]

if TYPE_CHECKING:
    from atlasos.app.workbench import ActiveRun, MCPIntent, Workbench


@dataclass(frozen=True)
class MCPHost:
    """Trusted Python Host configuration; never deserialized from a Workbench request."""

    servers: Callable[[Path], tuple[MCPServerConfig | RemoteMCPServer, ...]]
    grants: dict[str, tuple[MCPToolGrant, ...]]
    scenario_tools: dict[str, tuple[str, str]]
    approval_seconds: float = 600.0
    public_local_review: bool = False
    remote: RemoteMCPServer | None = None


def remote_host(server: RemoteMCPServer) -> MCPHost:
    tools = {t.name: (server.name, t.name) for t in server.tools if t.decision != "DENY"}
    if "main" not in server.allowed_agents or not tools:
        raise ValueError("remote Workbench needs an admitted main agent and tools")
    return MCPHost(
        servers=lambda _: (server,), grants={server.name: ()}, scenario_tools=tools, remote=server
    )


def local_host() -> MCPHost:
    def servers(root: Path) -> tuple[MCPServerConfig, ...]:
        state = root / "local-mcp-state"
        state.mkdir(exist_ok=True)
        return (
            MCPServerConfig(
                name="local",
                transport="stdio",
                command=sys.executable,
                args=["-I", "-m", "atlasos.app.local_mcp_server", "--state", str(state)],
                timeout=5.0,
            ),
        )

    return MCPHost(
        public_local_review=True,
        servers=servers,
        grants={
            "local": (
                MCPToolGrant("read_note", "ALLOW", False),
                MCPToolGrant("write_note", "REQUIRE_HUMAN", True),
                MCPToolGrant("fail_tool", "ALLOW", True),
                MCPToolGrant("slow_tool", "ALLOW", True),
                MCPToolGrant("denied_tool", "DENY", True),
            )
        },
        scenario_tools={
            "read": ("local", "read_note"),
            "write": ("local", "write_note"),
            "error": ("local", "fail_tool"),
            "denied": ("local", "denied_tool"),
            "slow": ("local", "slow_tool"),
        },
    )


def stores(root: Path) -> tuple[SQLiteApprovalStore, SQLiteSuspensionStore]:
    return (
        SQLiteApprovalStore(root / "approvals.db"),
        SQLiteSuspensionStore(root / "suspension.db"),
    )


def append_event(log: p.RunJournal, event: dict[str, Any]) -> None:
    current = p.obj(log.detail()["state"].get("governance"))
    events = [*p.rows(current.get("events")), {**event, "at": p.now()}][-200:]
    value = {**current, "events": events}
    if event["kind"] == "mcp_ready":
        value["tools"] = [
            t for t in p.rows(current.get("tools")) if t["server"] != event["server"]
        ] + event["tools"]
    log.append("governance", value, "mcp_governance")


def approval_view(challenge: ApprovalChallenge, log: p.RunJournal) -> dict[str, Any]:
    tools = p.rows(p.obj(log.detail()["state"].get("governance")).get("tools"))
    tool = next((t for t in tools if t["tool_id"] == challenge.tool_name), {})
    governance = p.obj(log.detail()["state"].get("governance"))
    reviews = p.obj(governance.get("local_reviews", governance.get("demo_reviews")))
    review = p.obj(reviews.get(challenge.approval_id))
    return {
        "approval_id": challenge.approval_id,
        "run_id": challenge.run_id,
        "node_id": challenge.worker_id,
        "call_id": challenge.call_id,
        "profile_id": challenge.profile_id,
        "scope": "general",
        "tool_id": challenge.tool_name,
        "server": tool.get("server"),
        "tool_digest": tool.get("tool_digest"),
        "action_digest": challenge.action_digest,
        "scope_digest": challenge.decision_basis_digest,
        "state": challenge.state,
        "version": challenge.version,
        "created_at": challenge.created_at.isoformat(),
        "resolved_at": challenge.resolved_at.isoformat() if challenge.resolved_at else None,
        "parameters": "Private values are not published; exact action digest binds the input.",
        "review": review if review.get("action_digest") == challenge.action_digest else None,
    }


def publish_local_review(
    log: p.RunJournal, host: MCPHost, suspensions: SQLiteSuspensionStore
) -> None:
    """Opt-in Host projection of the exact local-tool action, never arbitrary tool inputs.

    This only supplies review text. Original M6 still revalidates and dispatches the held action.
    The journal retains the reviewed snapshot after settlement; it is not execution truth.
    """
    if not host.public_local_review:
        return
    reviews = {}
    for held in suspensions.active_for_run(log.run_id):
        if held.worker_id != "main" or held.profile_id != "local-tools":
            continue
        for item in held.pending_invocations:
            args = item.canonical_input
            if (
                item.logical_tool_id != "mcp_local_write_note"
                or item.preflight_outcome != "REQUIRE_HUMAN"
                or not item.approval_id
                or set(args) != {"value"}
                or not isinstance(args["value"], str)
                or not 1 <= len(args["value"]) <= 80
                or input_digest(args) != item.input_digest
                or action_digest(
                    principal="user:local-workbench",
                    agent="agent:main",
                    action=item.action,
                    resource=item.resource,
                    canonical_arguments=args,
                    logical_tool_id=item.logical_tool_id,
                )
                != item.action_digest
            ):
                continue
            reviews[item.approval_id] = {
                "kind": "local_note_write",
                "target": "this Run / local tool note",
                "value": args["value"],
                "effect": "replace the local note and append one local write record",
                "action_digest": item.action_digest,
                "input_digest": item.input_digest,
                "authority": "trusted local-tool Host; exact suspended canonical input",
            }
    if reviews:
        view = p.obj(log.detail()["state"].get("governance"))
        log.append("governance", {**view, "local_reviews": reviews}, "mcp_governance")


def publish_approvals(log: p.RunJournal, approvals: SQLiteApprovalStore) -> None:
    view = p.obj(log.detail()["state"].get("governance"))
    log.append(
        "governance",
        {
            **view,
            "approvals": [
                approval_view(c, log) for c in approvals.list_all() if c.run_id == log.run_id
            ],
        },
        "mcp_governance",
    )


async def execute(workbench: Workbench, run: ActiveRun, intent: MCPIntent) -> str:
    """A real AtlasAgentRunner with a deterministic local adapter; no Provider requests."""
    log = run.journal
    root = log.run_dir
    host = run.profile.mcp_host
    if host is None:
        raise ValueError("Host MCP configuration required")
    approvals, suspensions = stores(workbench.service.runs_root)
    ledger = SQLiteActionLedgerStore(root / "mcp-actions.db")
    connections: list[MCPConnection] = []
    runtime = None
    approved: set[tuple[str, str]] = set()

    def permit() -> bool:
        state = p.obj(log.detail()["state"]["run"])
        return (
            suspensions.run_state(log.run_id) != "CANCELLED"
            and state.get("cancel") != "requested"
            and state.get("status") == "running"
        )

    def emit(event: dict[str, Any]) -> None:
        append_event(log, event)

    try:
        configs = host.servers(root)
        if len({c.name for c in configs}) != len(configs):
            raise ValueError("duplicate MCP server identity")
        for config in configs:
            connection = MCPConnection(
                config,
                host.grants.get(config.name, ()),
                run_id=log.run_id,
                agent_id="main",
                permit=permit,
                emit=emit,
                dispatch_guard=lambda: workbench.lock,
                approval_active=lambda tool, args: (tool, input_digest(args)) in approved,
            )
            connections.append(connection)
            await connection.connect()
        tools = [t for c in connections for t in c.tools]
        definitions = [d for c in connections for d in c.definitions]
        if len({d.name for d in definitions}) != len(definitions):
            raise ValueError("MCP registered-name collision")
        mappings = tuple(
            ActionMapping(t["tool_id"], t["tool_id"], "tool", frozenset({"general"})) for t in tools
        )
        policy = ActionPolicy(
            name="workbench-mcp-host",
            default="DENY",
            rules=tuple(
                ActionRule(id=f"host-{t['tool_id']}", action=t["tool_id"], decision=t["decision"])
                for t in tools
            ),
        )
        runtime = AtlasToolRuntime(
            log.run_id,
            external_tools=definitions,
            action_policy=policy,
            action_catalog=ActionCatalog(DEFAULT_MAPPINGS + mappings),
            action_ledger=ledger,
            state_path=root / "mcp-tool-state.json",
            conversation_path=root / "mcp-conversation.json",
            suspension_store=suspensions,
            approval_store=approvals,
        )
        allowed = tuple(t["tool_id"] for t in tools if t["decision"] != "DENY")
        context = ToolUseContext(
            agent=AgentInfo(name="main", role="main", model="deterministic-mcp"),
            execution_context=ExecutionContext(
                principal="user:local-workbench",
                attributes={
                    "run_id": log.run_id,
                    "task_id": "main",
                    "worker_id": "main",
                    "profile_id": run.profile.id,
                    "worker_profile": run.profile.id,
                    "operating_scope": "general",
                },
            ),
            security_policy=ToolSecurityPolicy(
                allowed_tools=allowed or ("__none__",), allow_shell=False, inherit_environment=False
            ),
        )
        active = suspensions.active_for_run(log.run_id)
        restored = False
        resumed_error = False
        if active:
            if len(active) != 1:
                raise RuntimeError("ambiguous suspension")
            coordinator = runtime.suspension_coordinator
            assert coordinator is not None
            for item in active[0].pending_invocations:
                challenge = approvals.get(item.approval_id) if item.approval_id else None
                if (
                    challenge
                    and challenge.state == "APPROVED"
                    and challenge.run_id == log.run_id
                    and challenge.worker_id == "main"
                    and challenge.suspension_id == active[0].suspension_id
                    and challenge.tool_name == item.logical_tool_id
                    and challenge.action_digest == item.action_digest
                ):
                    approved.add((item.logical_tool_id, item.input_digest))
            outcome = await resume_execution_suspension(
                active[0].suspension_id,
                runtime=runtime,
                coordinator=coordinator,
                context=context,
                owner=runtime.runtime_instance_id,
            )
            approved.clear()
            emit({"kind": "approval_revalidated", "state": outcome.status, "node_id": "main"})
            if outcome.status not in {"settled", "cleared"}:
                return "failed"
            resumed_error = bool(
                outcome.settlement and any(item.is_error for item in outcome.settlement.results)
            )
            if resumed_error:
                emit({"kind": "tool_refused_or_failed", "node_id": "main", "state": "failed"})
            restored = True
        target = host.scenario_tools[intent.scenario]
        tool = next(t for t in tools if (t["server"], t["tool"]) == target)
        args = (
            intent.arguments
            if host.remote
            else (
                {"value": intent.value}
                if intent.scenario == "write"
                else ({"seconds": 3.0} if intent.scenario == "slow" else {})
            )
        )
        adapter = ScriptedAdapter(
            []
            if restored
            else [
                lambda: [
                    ToolUseBlock(
                        id="remote-action" if host.remote else "local-action",
                        name=tool["tool_id"],
                        input=args,
                    )
                ]
            ],
            [0],
        )
        runner = AtlasAgentRunner(
            adapter,
            runtime.registry,
            runtime.executor,
            RunnerOptions(
                model="deterministic-mcp",
                max_turns=3,
                allowed_tools=[d.name for d in definitions],
                agent_name="main",
                agent_role="main",
                tool_security=context.security_policy,
                execution_context=context.execution_context,
            ),
            tool_runtime=runtime,
            suspension_coordinator=runtime.suspension_coordinator,
            hooks=[runtime.conversation_hook()],
        )
        token = set_current_task_id("main")
        try:
            emit({"kind": "agent_started", "node_id": "main"})
            messages = runtime.conversation_store.load("main") if restored else None
            seed = (
                [LLMMessage.model_validate(m) for m in messages]
                if messages
                else [LLMMessage(role="user", content=[TextBlock(text=intent.goal)])]
            )
            result = await runner.run(seed)
        finally:
            reset_current_task_id(token)
        emit({"kind": "agent_completed", "node_id": "main"})
        failures = any(row.state == "UNCERTAIN" for row in ledger.list())
        denied = (not host.remote and intent.scenario == "denied") or any(
            c.state == "REJECTED" for c in approvals.list_all() if c.run_id == log.run_id
        )
        files = (
            [root / "local-mcp-state" / "note.json"]
            if not host.remote and intent.scenario == "write"
            else []
        )
        output = connections[0].last_output if host.remote else result.output
        if host.remote and output is None:
            return "failed"
        workbench_result.save(root, output, files)
        return (
            "failed"
            if resumed_error or failures or denied or result.terminal_phase == "failed"
            else "succeeded"
        )
    except ExecutionSuspended:
        publish_local_review(log, host, suspensions)
        publish_approvals(log, approvals)
        emit({"kind": "approval_waiting", "node_id": "main", "dispatch": False})
        return "waiting_approval"
    except asyncio.CancelledError:
        suspensions.mark_run(log.run_id, "CANCELLED", reason="Workbench cancellation")
        emit({"kind": "mcp_cancelled", "node_id": "main"})
        raise
    finally:
        try:
            _publish_runtime(runtime, log, approvals, ledger, emit)
        finally:
            # Always close owned transports, even if persistence itself has failed.
            # Reverse order is required for nested MCP SDK task groups.
            errors = []
            for connection in reversed(connections):
                try:
                    await connection.close()
                except Exception as error:
                    errors.append(error)
            if errors:
                raise ExceptionGroup("MCP cleanup or journal failed", errors)


def _publish_runtime(
    runtime: AtlasToolRuntime | None,
    log: p.RunJournal,
    approvals: SQLiteApprovalStore,
    ledger: SQLiteActionLedgerStore,
    emit: Callable[[dict[str, Any]], None],
) -> None:
    if runtime is not None:
        gate = runtime.action_safety_gate
        if gate:
            for audit in gate.audits:
                emit(
                    {
                        "kind": "host_decision",
                        "node_id": "main",
                        "decision": audit.decision,
                        "tool_id": audit.tool_name,
                        "reason_codes": list(audit.reason_codes),
                        "executed": audit.executed,
                    }
                )
        publish_approvals(log, approvals)
        rows = [
            {
                "action_id": x.action_id,
                "tool_id": x.tool_name,
                "state": x.state,
                "completion_kind": x.completion_kind,
                "request_digest": x.request_digest,
                "retry_safe": x.retry_safe,
                "node_id": "main",
            }
            for x in ledger.list()
        ]
        log.append("actions", {"records": rows}, "ledger")


def remote_review(workbench: Workbench, run_id: str, approval_id: str) -> dict[str, Any]:
    """Show only the active, digest-bound request to a local reviewer. Never journal the input."""
    from atlasos.app.workbench import WorkbenchError

    workbench._check_run_id(run_id)
    with workbench.lock:
        approvals, suspensions = stores(workbench.service.runs_root)
        held = workbench.pending_mcp.get(run_id)
        challenge = approvals.get(approval_id)
        if held and challenge and challenge.state == "PENDING" and challenge.run_id == run_id:
            run, intent = held
            host = run.profile.mcp_host
            for suspension in suspensions.active_for_run(run_id):
                if (
                    not host
                    or not host.remote
                    or suspension.worker_id != "main"
                    or suspension.profile_id != run.profile.id
                    or suspension.suspension_id != challenge.suspension_id
                ):
                    continue
                for item in suspension.pending_invocations:
                    args = item.canonical_input
                    if (
                        item.approval_id == approval_id
                        and item.logical_tool_id == challenge.tool_name
                        and item.preflight_outcome == "REQUIRE_HUMAN"
                        and input_digest(args)
                        == item.input_digest
                        == input_digest(intent.arguments)
                        and item.action_digest
                        == challenge.action_digest
                        == action_digest(
                            principal="user:local-workbench",
                            agent="agent:main",
                            action=item.action,
                            resource=item.resource,
                            canonical_arguments=args,
                            logical_tool_id=item.logical_tool_id,
                        )
                    ):
                        return {
                            "server": host.remote.name,
                            "tool": intent.scenario,
                            "arguments": args,
                            "action_digest": item.action_digest,
                        }
    raise WorkbenchError(409, "approval", "REVIEW_UNAVAILABLE", "No active remote action.")


def resolve(
    workbench: Workbench,
    run_id: str,
    approval_id: str,
    decision: Literal["APPROVED", "REJECTED"],
    version: int,
) -> dict[str, Any]:
    from atlasos.app.workbench import ActiveRun, WorkbenchError

    workbench._check_run_id(run_id)
    with workbench.lock:
        approvals, suspensions = stores(workbench.service.runs_root)
        challenge = approvals.get(approval_id)
        if challenge is None or challenge.run_id != run_id or challenge.worker_id != "main":
            raise WorkbenchError(404, "approval", "APPROVAL_NOT_FOUND", "Approval unavailable.")
        if suspensions.run_state(run_id) == "CANCELLED":
            raise WorkbenchError(409, "approval", "RUN_CANCELLED", "Run was cancelled.")
        if challenge.state == decision and challenge.state in {"APPROVED", "REJECTED"}:
            return {"state": challenge.state, "resolution_status": "already_resolved"}
        held = workbench.pending_mcp.get(run_id)
        if held is None:
            raise WorkbenchError(
                409, "approval", "WAKE_UNAVAILABLE", "No current-process wake handle."
            )
        old_run, intent = held
        log = old_run.journal
        active = suspensions.active_for_run(run_id)
        if (
            len(active) != 1
            or active[0].suspension_id != challenge.suspension_id
            or not any(i.approval_id == approval_id for i in active[0].pending_invocations)
        ):
            raise WorkbenchError(409, "approval", "STALE_APPROVAL", "No matching active action.")
        state = p.obj(log.detail()["state"]["run"])
        host = old_run.profile.mcp_host
        if state.get("status") != "waiting_approval" or host is None:
            raise WorkbenchError(
                409, "approval", "APPROVAL_EXPIRED", "Approval is no longer active."
            )
        from atlasos.approvals.coordinator import ApprovalCoordinator

        if (suspensions.now() - challenge.created_at).total_seconds() > host.approval_seconds:
            ApprovalCoordinator(approvals).supersede(
                approval_id,
                expected_version=challenge.version,
                reviewer=ReviewerIdentity(actor="user:local-workbench", source="console"),
                reason="approval_expired",
            )
            suspensions.mark_run(run_id, "CANCELLED", reason="approval_expired")
            publish_approvals(log, approvals)
            append_event(log, {"kind": "approval_expired", "node_id": "main"})
            workbench.pending_mcp.pop(run_id)
            log.append("run", {**state, "status": "cancelled", "ended_at": p.now()})
            raise WorkbenchError(409, "approval", "APPROVAL_EXPIRED", "Approval expired.")

        resolution = ApprovalCoordinator(approvals).resolve(
            approval_id,
            expected_version=version,
            decision=decision,
            reviewer=ReviewerIdentity(actor="user:local-workbench", source="console"),
            reason="explicit Workbench decision",
        )
        if resolution.status not in {"resolved", "already_resolved"}:
            raise WorkbenchError(
                409, "approval", "DECISION_CONFLICT", "Approval version/state changed."
            )
        publish_approvals(log, approvals)
        append_event(log, {"kind": "approval_decided", "state": decision, "node_id": "main"})
        # A decision is durable before a resume is scheduled. Existing M6 revalidates everything.
        profile = workbench.profiles.get(old_run.profile.id)
        if profile is None or profile.mcp_host is None:
            raise WorkbenchError(409, "approval", "HOST_REVOKED", "Host profile revoked.")
        run = ActiveRun(log, profile)
        workbench.pending_mcp.pop(run_id)
        workbench.active[run_id] = run
        import threading

        threading.Thread(target=workbench._supervise, args=(run, intent), daemon=True).start()
        return {"state": decision, "resolution_status": resolution.status}


def cancel(workbench: Workbench, run_id: str) -> dict[str, Any]:
    from atlasos.app.workbench import WorkbenchError

    with workbench.lock:
        held = workbench.pending_mcp.get(run_id)
        run = held[0] if held else workbench.active.get(run_id)
        if run is None:
            raise WorkbenchError(409, "cancel", "CANCEL_UNAVAILABLE", "No current-process handle.")
        approvals, suspensions = stores(workbench.service.runs_root)
        suspensions.mark_run(run_id, "CANCELLED", reason="Workbench cancellation")
        from atlasos.approvals.coordinator import ApprovalCoordinator

        for challenge in approvals.list_all():
            if challenge.run_id == run_id and challenge.state == "PENDING":
                ApprovalCoordinator(approvals).supersede(
                    challenge.approval_id,
                    expected_version=challenge.version,
                    reviewer=ReviewerIdentity(actor="user:local-workbench", source="console"),
                    reason="run_cancelled",
                )
        log = run.journal
        publish_approvals(log, approvals)
        append_event(log, {"kind": "cancel_requested", "node_id": "main"})
        state = p.obj(log.detail()["state"]["run"])
        if held:
            workbench.pending_mcp.pop(run_id)
            log.append(
                "run", {**state, "status": "cancelled", "cancel": "closed", "ended_at": p.now()}
            )
        else:
            log.append("run", {**state, "cancel": "requested"})
            if run.loop and run.task:
                run.loop.call_soon_threadsafe(run.task.cancel)
            else:
                run.cancel_receipt = {"run_id": run_id, "status": "requested"}
        return {"run_id": run_id, "status": "cancelled" if held else "requested"}
