"""Host-bound MCP adapters over AnyCode's client, bridge and sole ToolRegistry.

Only the trusted composition constructs these bindings. Discovery and annotations grant nothing.
The MCP SDK owns stdio transport and child cleanup; no protocol or retry loop lives here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from anycode.mcp.bridge import mcp_tool_to_definition
from anycode.mcp.client import MCPClient
from anycode.types import MCPServerConfig, ToolDefinition, ToolResult, ToolUseContext
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaError
from mcp import StdioServerParameters, stdio_client
from pydantic import RootModel, model_validator

from atlasos.actions.binding import canonical_digest


@dataclass(frozen=True)
class MCPToolGrant:
    """A Host grant names an exact discovered tool, never a server-provided risk label."""

    tool: str
    decision: str = "DENY"
    side_effecting: bool = True

    def __post_init__(self) -> None:
        if self.decision not in {"ALLOW", "REQUIRE_HUMAN", "DENY"}:
            raise ValueError("invalid MCP Host decision")


class OwnedStdioClient(MCPClient):
    """Enter/exit MCP SDK task groups in their owning task (AnyCode 0.9.0 adapter).

    Upstream uses wait_for(cm.__aenter__()), moving anyio cancel-scope entry to a child task.
    asyncio.timeout preserves the caller task while retaining the configured startup deadline.
    Discovery, request dispatch, wire validation and disconnect otherwise remain upstream.
    """

    async def _connect_stdio(self, session_cls: type) -> None:
        config = self._config
        if config.command is None:
            raise ValueError("stdio MCP requires a Host command")
        transport = stdio_client(
            StdioServerParameters(command=config.command, args=config.args or [], env=config.env)
        )
        async with asyncio.timeout(config.timeout):
            self._read_stream, self._write_stream = await transport.__aenter__()
            self._transport_cm = transport
            session = session_cls(self._read_stream, self._write_stream)
            await session.__aenter__()
            self._session_cm = session
            await session.initialize()
            self._session = session


def exact_input_model(schema: dict[str, Any]) -> type[RootModel[dict[str, Any]]]:
    """Validate original JSON Schema before M3, without lossy/coercing field conversion."""
    schema = deepcopy(schema)

    def reject_remote(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"$ref", "$dynamicRef"} and not str(child).startswith("#"):
                    raise ValueError("remote schema references are not supported")
                reject_remote(child)
        elif isinstance(value, list):
            for child in value:
                reject_remote(child)

    reject_remote(schema)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)

    class ExactInput(RootModel[dict[str, Any]]):
        @model_validator(mode="before")
        @classmethod
        def validate_schema(cls, value: Any) -> Any:
            if not isinstance(value, dict):
                raise ValueError("MCP arguments must be an object")
            try:
                validator.validate(value)
            except SchemaError as error:
                # Never put the rejected value (possibly private) into an error string.
                raise ValueError("MCP input does not satisfy the discovered schema") from error
            return value

        @classmethod
        def model_json_schema(cls, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return deepcopy(schema)

    return ExactInput


class MCPConnection:
    """A connection owned by one Run/Agent; registration remains AtlasToolRuntime's job."""

    def __init__(
        self,
        config: MCPServerConfig,
        grants: tuple[MCPToolGrant, ...],
        *,
        run_id: str,
        agent_id: str,
        permit: Callable[[], bool],
        emit: Callable[[dict[str, Any]], None],
        dispatch_guard: Callable[[], AbstractContextManager[Any]] = nullcontext,
    ) -> None:
        if config.transport != "stdio":
            raise ValueError("WP2 qualified transport is local stdio only")
        self.config = config
        self.grants = {g.tool: g for g in grants}
        if len(self.grants) != len(grants):
            raise ValueError("duplicate MCP Host grant")
        self.run_id, self.agent_id = run_id, agent_id
        self.permit, self.emit = permit, emit
        self.dispatch_guard = dispatch_guard
        self.client = OwnedStdioClient(config)
        self.identity = canonical_digest(config.model_dump(mode="json"))
        self.tools: list[dict[str, Any]] = []
        self.definitions: list[ToolDefinition] = []

    async def connect(self) -> None:
        await self.client.connect()
        seen = set()
        for info in await self.client.discover_tools():
            grant = self.grants.get(info.name, MCPToolGrant(info.name))
            base = mcp_tool_to_definition(self.config.name, info, self.client)
            if base.name in seen:
                raise ValueError("MCP tool identity collision")
            seen.add(base.name)
            schema_digest = canonical_digest(info.input_schema)
            tool_identity = canonical_digest([self.identity, info.name, schema_digest])
            definition = base.model_copy(
                update={
                    "input_model": exact_input_model(info.input_schema),
                    "description": f"[MCP:{self.config.name}] binding:{tool_identity} "
                    + info.description,
                    "side_effecting": grant.side_effecting,
                    "idempotency_key_field": None,
                    "execute": self._execution(base, info.name, tool_identity),
                }
            )
            self.definitions.append(definition)
            self.tools.append(
                {
                    "server": self.config.name,
                    "server_digest": self.identity,
                    "tool": info.name,
                    "tool_id": base.name,
                    "tool_digest": tool_identity,
                    "schema_digest": schema_digest,
                    "parameters": sorted(info.input_schema.get("properties", {})),
                    "decision": grant.decision,
                    "requires_approval": grant.decision == "REQUIRE_HUMAN",
                    "source": "actual_mcp_discovery",
                    "description": "Server description is untrusted; not published by default.",
                }
            )
        self.emit({"kind": "mcp_ready", "server": self.config.name, "tools": self.tools})

    def _execution(self, base: ToolDefinition, name: str, digest: str):
        async def execute(validated: RootModel[dict[str, Any]], context: ToolUseContext):
            identity = context.execution_context
            attrs = identity.attributes if identity else {}
            if (
                attrs.get("run_id") != self.run_id
                or attrs.get("worker_id") != self.agent_id
                or not self.permit()
            ):
                return ToolResult(
                    data="action_denied: MCP identity or run state", is_error=True, retry_safe=False
                )
            event = {
                "server": self.config.name,
                "tool": name,
                "tool_id": base.name,
                "tool_digest": digest,
                "node_id": self.agent_id,
                "input_digest": canonical_digest(validated.model_dump(mode="json")),
            }
            # Linearize dispatch admission with Workbench cancel, then release before awaiting I/O.
            # A cancellation after this fence is in-flight, never a claim of effect rollback.
            with self.dispatch_guard():
                if not self.permit():
                    return ToolResult(
                        data="action_denied: run cancelled", is_error=True, retry_safe=False
                    )
                self.emit({**event, "kind": "mcp_dispatch"})
            try:
                # Preserve the exact validated object, including null and a legal _placeholder
                # property. Upstream's generic bridge removes that property for synthetic models.
                raw = await self.client.call_tool(name, validated.model_dump(mode="json"))
                if (
                    not isinstance(raw, dict)
                    or not isinstance(raw.get("content"), str)
                    or type(raw.get("is_error")) is not bool
                ):
                    raise ValueError("invalid MCP client result")
                result = ToolResult(data=raw["content"], is_error=raw["is_error"])
            except asyncio.CancelledError:
                self.emit({**event, "kind": "mcp_unknown", "reason": "CANCELLED_AFTER_DISPATCH"})
                raise
            except Exception:
                self.emit({**event, "kind": "mcp_unknown", "reason": "TRANSPORT_ERROR"})
                return ToolResult(
                    data="MCP transport outcome unknown", is_error=True, retry_safe=False
                )
            if not isinstance(result.data, str) or len(result.data.encode()) > 65536:
                result = ToolResult(data="MCP result rejected", is_error=True, retry_safe=False)
            self.emit(
                {
                    **event,
                    "kind": "mcp_failed" if result.is_error else "mcp_completed",
                    "output_digest": canonical_digest(result.data),
                    "effect_state": "unknown" if result.is_error else "reported_completed",
                }
            )
            return result.model_copy(
                update={"retry_safe": False if result.is_error else result.retry_safe}
            )

        return execute

    async def close(self) -> None:
        await self.client.disconnect()
        self.emit(
            {
                "kind": "mcp_closed",
                "server": self.config.name,
                "connected": self.client.is_connected,
            }
        )
