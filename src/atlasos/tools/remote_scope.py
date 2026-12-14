"""An opt-in, read-only MCP surface for one trusted node or one Main.

The only native tools are the bound definitions. Dispatch still uses the Atlas
action policy, ToolExecutor and ledger. No shell, workspace or write opt-ins.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from anycode.types import ToolSecurityPolicy

from atlasos.actions import DEFAULT_MAPPINGS, ActionCatalog, ActionMapping, ActionPolicy, ActionRule
from atlasos.ledger import SQLiteActionLedgerStore
from atlasos.remote_mcp import RemoteMCPServer
from atlasos.tools.mcp_governance import MCPConnection
from atlasos.tools.registry import ProviderSafeToolRegistry, provider_tool_name
from atlasos.tools.runtime import AtlasToolRuntime
from atlasos.trajectory.recorder import TrajectoryRecorder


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
) -> AsyncIterator[ReadScope]:
    names = read_tools(server, agent_id) if server else ()
    events: list[dict[str, Any]] = []
    conn = None
    runtime = None
    registry = ProviderSafeToolRegistry()
    try:
        if server:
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
            for tool in conn.definitions:
                registry.register(tool)
        mapped = tuple(ActionMapping(name, name, "tool", frozenset(scopes)) for name in names)
        runtime = AtlasToolRuntime(
            run_id,
            external_tools=conn.definitions if conn else (),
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
            if conn:
                await conn.close()
