"""Offline product test support extracted from the archived development tests."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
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

Response = Callable[[list[LLMMessage]], list[Any]]


class DelegationRig:
    """One scripted provider for the Main and every child, keyed by system prompt.

    The Main's system prompt starts with ``ATLAS MAIN AGENT``. A child's prompt embeds the
    objective JSON, so each child is identified by the marker inside its objective.
    """

    def __init__(self) -> None:
        self.main_script: list[Response] = []
        self.child_scripts: dict[str, list[Response]] = {}
        self.requests: list[dict[str, Any]] = []
        self.calls: dict[str, int] = {}
        self.barrier: asyncio.Barrier | None = None
        self.slow_children: dict[str, float] = {}
        self.fail_children: dict[str, str] = {}
        self.child_started: dict[str, asyncio.Event] = {}
        self.usage: dict[str, tuple[int, int, int]] = {
            "main": (100, 40, 10),
            "alpha": (200, 50, 20),
            "beta": (300, 60, 30),
        }
        self.name = "stage-m-scripted"

    # -- provider API ---------------------------------------------------------

    def build(self) -> DelegationRig:
        return self

    def _role(self, system_prompt: str | None) -> str:
        text = system_prompt or ""
        if text.startswith("ATLAS MAIN AGENT"):
            return "main"
        for marker in self.child_scripts:
            if marker in text:
                return marker
        return "unknown"

    def _next(self, role: str, messages: list[LLMMessage], options: LLMChatOptions) -> LLMResponse:
        self.requests.append(
            {
                "role": role,
                "system_prompt": options.system_prompt,
                "messages": [message.model_dump(mode="json") for message in messages],
            }
        )
        turn = self.calls.get(role, 0)
        self.calls[role] = turn + 1
        script = self.main_script if role == "main" else self.child_scripts.get(role, [])
        blocks: list[Any] = (
            script[turn](messages) if turn < len(script) else [TextBlock(text="done")]
        )
        usage_key = role.removeprefix("MARK-").lower()
        input_tokens, cache_read, output_tokens = self.usage.get(usage_key, (1, 0, 1))
        has_tool_use = any(isinstance(block, ToolUseBlock) for block in blocks)
        return LLMResponse(
            id=f"{role}-{turn}",
            content=blocks,
            model=options.model,
            stop_reason="tool_use" if has_tool_use else "end_turn",
            usage=TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_input_tokens=cache_read,
            ),
        )

    async def chat(self, messages: list[LLMMessage], options: LLMChatOptions) -> LLMResponse:
        role = self._role(options.system_prompt)
        started = self.child_started.get(role)
        if started is not None:
            started.set()
        if role in self.slow_children:
            await asyncio.sleep(self.slow_children[role])
        if role in self.fail_children:
            raise RuntimeError(self.fail_children[role])
        if self.barrier is not None and role != "main" and self.calls.get(role, 0) == 0:
            await asyncio.wait_for(self.barrier.wait(), timeout=5)
        return self._next(role, messages, options)

    def stream(self, messages: list[LLMMessage], options: LLMStreamOptions):
        async def _gen():
            response = await self.chat(messages, options)
            for block in response.content:
                if isinstance(block, ToolUseBlock):
                    yield StreamEvent(type="tool_use", data=block)
                elif isinstance(block, TextBlock):
                    yield StreamEvent(type="text", data=block.text)
            yield StreamEvent(type="done", data=response)

        return _gen()

    # -- assertions helpers ---------------------------------------------------

    def main_requests(self) -> list[dict[str, Any]]:
        return [item for item in self.requests if item["role"] == "main"]

    def text_of(self, request: dict[str, Any]) -> str:
        return json.dumps(request, sort_keys=True, ensure_ascii=False)


def _text(text: str) -> Response:
    return lambda _: [TextBlock(text=text)]


def _task(
    key: str,
    objective: str,
    *,
    background: str = "The workspace is a small Python project.",
    profile_id: str = "research_worker",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "key": key,
        "objective": objective,
        "background": background,
        "profile_id": profile_id,
        **extra,
    }
