"""Offline product test support extracted from the archived development tests."""

from __future__ import annotations

import json
from typing import Any

from anycode.types import LLMMessage, ToolResultBlock, ToolUseBlock

from atlasos.tools.conversation import CURRENT_TASK_ID
from tests.helpers.support_stage_m_main_driven import DelegationRig


class DynamicRig(DelegationRig):
    def _role(self, system_prompt: str | None) -> str:
        task_id = CURRENT_TASK_ID.get() or ""
        if ":r" in task_id:
            return "MARK-" + task_id.rsplit(":", 1)[1].upper()
        return super()._role(system_prompt)


def _tool_result(messages: list[LLMMessage], call_id: str) -> dict[str, Any]:
    result = next(
        block
        for message in messages
        for block in message.content
        if isinstance(block, ToolResultBlock) and block.tool_use_id == call_id
    )
    assert result.is_error is not True, result.content
    return json.loads(result.content)


def _dispatch(call_id: str, *children: dict[str, Any]) -> list[ToolUseBlock]:
    return [ToolUseBlock(id=call_id, name="delegate_tasks", input={"tasks": list(children)})]
