"""Keep one live, read-only MCP session open while a worker thinks."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from anycode.types import ToolDefinition, ToolResult, ToolUseContext

if TYPE_CHECKING:
    from atlasos.planning.read_receipts import ReadReceipts


class ReadSessionLost(RuntimeError):
    """The caller must stop without replaying a possibly dispatched call."""


class ReadPulse:
    def __init__(self) -> None:
        self._healthy = True
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def dispatch(self) -> AsyncIterator[None]:
        async with self._lock:
            if not self._healthy:
                raise ReadSessionLost("MCP_READ_SESSION_LOST")
            yield

    def stop(self) -> None:
        self._healthy = False

    async def maintain(
        self, ping: Callable[[], Awaitable[object]], interval: float, ping_timeout: float
    ) -> None:
        while True:
            await asyncio.sleep(interval)
            async with self._lock:
                try:
                    async with asyncio.timeout(ping_timeout):
                        await ping()
                except asyncio.CancelledError:
                    self.stop()
                    raise
                except Exception:
                    self._healthy = False
                    return


@asynccontextmanager
async def keep_read_session(
    ping: Callable[[], Awaitable[object]], *, interval: float | None = 20, ping_timeout: float = 5
) -> AsyncIterator[ReadPulse]:
    """Start after initialize and stop before closing the SDK session."""
    if interval is not None and not (interval > 0 and math.isfinite(interval)):
        raise ValueError("invalid MCP heartbeat timing")
    if not (ping_timeout > 0 and math.isfinite(ping_timeout)):
        raise ValueError("invalid MCP heartbeat timing")
    pulse = ReadPulse()
    worker = asyncio.create_task(pulse.maintain(ping, interval, ping_timeout)) if interval else None
    try:
        yield pulse
    finally:
        pulse.stop()
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


def wrap_read(
    tool: ToolDefinition, pulse: ReadPulse, node: str, book: ReadReceipts | None
) -> ToolDefinition:
    """Keep the registered native tool's schema, policy, approval and ledger path."""

    async def execute(validated: Any, context: ToolUseContext) -> ToolResult:
        try:
            async with pulse.dispatch():
                if book is not None:
                    book.begin(node, tool.name, validated)
                result = await tool.execute(validated, context)
                if book is not None:
                    book.returned(node, result)
                return result
        except ReadSessionLost:
            return ToolResult(data="MCP_READ_SESSION_LOST", is_error=True, retry_safe=False)

    return tool.model_copy(update={"execute": execute})
