"""An opt-in, read-only MCP surface for one trusted node or one Main.

The only native tools are the bound definitions. Dispatch still uses the Atlas
action policy, ToolExecutor and ledger. No shell, workspace or write opt-ins.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from anycode.types import ToolDefinition, ToolSecurityPolicy

from atlasos.actions import DEFAULT_MAPPINGS, ActionCatalog, ActionMapping, ActionPolicy, ActionRule
from atlasos.ledger import SQLiteActionLedgerStore
from atlasos.remote_mcp import RemoteMCPServer
from atlasos.tools.mcp_governance import MCPConnection
from atlasos.tools.read_pulse import keep_read_session, wrap_read
from atlasos.tools.registry import ProviderSafeToolRegistry, provider_tool_name
from atlasos.tools.runtime import AtlasToolRuntime
from atlasos.trajectory.recorder import TrajectoryRecorder

if TYPE_CHECKING:
    from atlasos.planning.read_receipts import ReadReceipts


def read_tools(server: RemoteMCPServer, agent: str) -> tuple[str, ...]:
    """Derive the exact model-facing identities before planning. Recheck after discovery."""
    server = RemoteMCPServer.model_validate(server)
    server.check_progressive()
    names = tuple(
        sorted(
            f"mcp_{server.name}_{grant.name}".replace(".", "_").replace("-", "_")
            for grant in server.tools
            if grant.decision == "ALLOW"
        )
    )
    if (
        agent not in server.allowed_agents
        or not names
        or any(provider_tool_name(name) != name for name in names)
    ):
        raise ValueError("no unambiguous read-only MCP grant for this identity")
    return names


@dataclass(frozen=True)
class ReadScope:
    runtime: AtlasToolRuntime
    registry: ProviderSafeToolRegistry
    security: ToolSecurityPolicy
    events: list[dict[str, Any]]


@asynccontextmanager
async def read_scope(
    server: RemoteMCPServer | None,
    *,
    run_id: str,
    node_id: str,
    agent_id: str,
    run_dir: Path,
    scopes: tuple[str, ...],
    permit: Callable[[], bool],
    recorder: TrajectoryRecorder | None = None,
    receipts: ReadReceipts | None = None,
    keepalive_interval: float | None = 20,
) -> AsyncIterator[ReadScope]:
    names = read_tools(server, agent_id) if server else ()
    if receipts is not None:
        rule = receipts.rules.get(node_id)
        if receipts.run_id != run_id or names != ((rule.tool,) if rule else ()):
            raise ValueError("read scope differs from the Host contract")
    events: list[dict[str, Any]] = []
    conn = None
    runtime = None
    registry = ProviderSafeToolRegistry()
    heartbeats = AsyncExitStack()
    tools: tuple[ToolDefinition, ...] = ()
    try:
        if server:
            from atlasos.tools.mcp_http import RemoteClient

            conn = MCPConnection(
                server,
                run_id=run_id,
                agent_id=agent_id,
                worker_id=node_id,
                permit=permit,
                emit=events.append,
            )
            await conn.connect()
            if tuple(sorted(t.name for t in conn.definitions)) != names:
                raise ValueError("remote tool inventory differs from the Host grant")
            assert isinstance(conn.client, RemoteClient)
            pulse = await heartbeats.enter_async_context(
                keep_read_session(conn.client.send_ping, interval=keepalive_interval)
            )
            tools = tuple(wrap_read(t, pulse, node_id, receipts) for t in conn.definitions)
            for tool in tools:
                registry.register(tool)
        mapped = tuple(ActionMapping(name, name, "tool", frozenset(scopes)) for name in names)
        runtime = AtlasToolRuntime(
            run_id,
            external_tools=tools,
            action_policy=ActionPolicy(
                name="mcp-reads",
                default="DENY",
                rules=tuple(
                    ActionRule(id="read-" + name, action=name, decision="ALLOW") for name in names
                ),
            ),
            action_catalog=ActionCatalog(DEFAULT_MAPPINGS + mapped),
            action_ledger=SQLiteActionLedgerStore(run_dir / "remote-actions.db"),
            trajectory_recorder=recorder,
        )
        yield ReadScope(
            runtime,
            registry,
            ToolSecurityPolicy(
                allowed_tools=names or ("__none__",), allow_shell=False, inherit_environment=False
            ),
            events,
        )
    finally:
        try:
            if runtime:
                await runtime.close()
        finally:
            try:
                await heartbeats.aclose()
            finally:
                if conn:
                    await conn.close()
