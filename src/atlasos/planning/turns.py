"""Observe native AnyCode turns and reserve the last coding turn for delivery."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NoReturn

from anycode.types import AgentInfo, LLMMessage, LLMResponse, TextBlock, ToolUseBlock

from atlasos.planning.ir import PlanError
from atlasos.planning.json_handoff import JSONHandoff

_REMINDERS = {
    "remind": (
        "3 turns left including this one. Avoid exploratory reads. Finish the required "
        "changes and checks, then return the requested deliverable."
    ),
    "finish_tools": (
        "2 turns left including this one. This is the last opportunity to use tools. "
        "Finish essential work now. Do not repeat successful writes. The next turn is text only."
    ),
    "text_only": (
        "Final turn. No tools. Return only the requested deliverable in its exact format "
        "using confirmed results. If work is incomplete, reply exactly ATLAS_INCOMPLETE."
    ),
}


class WorkerTurns:
    """A per-node hook. Transport fallback within a turn does not advance the clock."""

    def __init__(
        self,
        limit: int,
        *,
        closeout: bool,
        ready: Callable[[], bool],
        handoff: JSONHandoff | None,
    ) -> None:
        self.limit = limit
        self.closeout = closeout and limit >= 4
        self._ready = ready
        self._handoff = handoff
        self.used = 0
        self.phase = "normal"
        self.issue: str | None = None

    def evidence(self, stop_reason: str | None) -> dict[str, Any]:
        return {
            "max_turns": self.limit,
            "turns_used": self.used,
            "stop_reason": stop_reason,
            "closeout_enabled": self.closeout,
            "phase": self.phase,
            "closeout_issue": self.issue,
        }

    def _reject(self, issue: str) -> NoReturn:
        self.issue = issue
        raise PlanError("Coding handoff failed: " + issue, reason_code="TASK_EXECUTION_FAILED")

    async def before_turn(self, messages: list[LLMMessage], context: AgentInfo) -> list[LLMMessage]:
        self.used += 1
        if not self.closeout:
            return messages
        self.phase = {3: "remind", 2: "finish_tools", 1: "text_only"}.get(
            self.limit - self.used + 1, "normal"
        )
        if self.phase == "text_only" and not self._ready():
            self._reject("work_pending")
        # An exact JSON restatement already has its own validator instruction.
        if self.phase == "normal" or (self._handoff and self._handoff.attempted):
            return messages
        return [
            *messages,
            LLMMessage(role="user", content=[TextBlock(text=_REMINDERS[self.phase])]),
        ]

    async def after_turn(self, response: LLMResponse, context: AgentInfo) -> LLMResponse:
        if self.phase == "text_only":
            if any(isinstance(block, ToolUseBlock) for block in response.content):
                # AnyCode calls this hook before dispatch, even for a provider that
                # emits tool blocks despite receiving no tool definitions.
                self._reject("tool_blocked")
            text = "".join(b.text for b in response.content if isinstance(b, TextBlock)).strip()
            if response.stop_reason != "end_turn" or not text or text == "ATLAS_INCOMPLETE":
                self._reject("incomplete")
        return response
