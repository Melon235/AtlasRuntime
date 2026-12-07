"""Offline product test support extracted from the archived development tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from anycode.types import (
    LLMChatOptions,
    LLMMessage,
    LLMResponse,
    LLMStreamOptions,
    StreamEvent,
    TextBlock,
    TokenUsage,
    ToolUseBlock,
)

from atlasos.planning import ExecutionEdgeSpec, PlanNodeSpec, WorkspaceIntentSpec


class ScriptedWorker:
    name = "graph-offline"

    def __init__(
        self,
        script: list[TextBlock | ToolUseBlock],
        observed: list[tuple[list[LLMMessage], LLMChatOptions]],
    ) -> None:
        self.script = list(script)
        self.observed = observed

    async def chat(self, messages: list[LLMMessage], options: LLMChatOptions) -> LLMResponse:
        self.observed.append((list(messages), options))
        item = self.script.pop(0)
        return LLMResponse(
            id=f"turn-{len(self.observed)}",
            content=[item],
            model=options.model,
            stop_reason="tool_use" if isinstance(item, ToolUseBlock) else "end_turn",
            usage=TokenUsage(input_tokens=20, output_tokens=5),
        )

    async def stream(
        self,
        messages: list[LLMMessage],
        options: LLMStreamOptions,
    ) -> AsyncIterator[StreamEvent]:
        yield StreamEvent(type="done", data=await self.chat(messages, options))


def node(key: str, *, reads: tuple[str, ...] = (), writes: tuple[str, ...] = ()) -> PlanNodeSpec:
    return PlanNodeSpec(
        node_id=key,
        title=key.title(),
        objective=f"Complete {key}",
        profile_alias="coding_worker" if writes else "research_worker",
        workspace_intent=WorkspaceIntentSpec(
            mode="write_paths" if writes else "read_only",
            read_paths=reads,
            paths=writes,
        ),
    )


def edge(source: str, target: str) -> ExecutionEdgeSpec:
    return ExecutionEdgeSpec(source_node=source, target_node=target)


def call(tool: str, **arguments: Any) -> ToolUseBlock:
    return ToolUseBlock(id=tool, name=tool, input=arguments)
