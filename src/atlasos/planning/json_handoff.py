"""Bounded, text-only correction for a coding worker's required JSON handoff."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable

from anycode.types import AgentInfo, LLMMessage, LLMResponse, ToolUseBlock, ValidationResult

from atlasos.planning.ir import FrozenExecutionPlan, PlanError
from atlasos.planning.strict_json import MAX_JSON_BYTES, StrictJSONError, strict_json_loads

_WHITESPACE = " \t\r\n"
# Only used on strictly validated JSON. Keep strings (including escapes), number
# spelling and key order intact, ignoring insignificant whitespace between tokens.
_TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"|[^" \t\r\n]+')


def _payload_digest(value: str) -> str | None:
    try:
        strict_json_loads(value)
    except StrictJSONError:
        return None
    tokens = "".join(_TOKENS.findall(value))
    return hashlib.sha256(tokens.encode()).hexdigest()


def required_json_producers(plan: FrozenExecutionPlan) -> set[str]:
    """Never replace the raw output used by a text consumer of the same node."""
    required = set()
    raw = set()
    for binding in plan.context_bindings:
        source = binding.producer_node
        if source is None:
            continue
        is_json = (
            binding.expected_type == "json"
            if binding.source_kind == "task_output"
            else plan.node(source).output_protocol in ("json", "ports_envelope")
        )
        if not is_json:
            raw.add(source)
        elif binding.required:
            required.add(source)
    return required - raw


class JSONHandoff:
    """Per-worker AnyCode validator and hook. No conversation editing or tool replay."""

    def __init__(self, can_retry: Callable[[], bool]) -> None:
        self._can_retry = can_retry
        self._terminal = False
        self._expected: str | None = None
        self.issue: str | None = None
        self.status = "not_needed"
        self.attempted = False

    async def validate(self, output: str, context: AgentInfo) -> ValidationResult:
        if self.attempted:
            return ValidationResult(valid=_payload_digest(output) == self._expected)
        if self._expected is not None:
            return ValidationResult(valid=False)
        if not self._terminal or not output.strip() or len(output) > MAX_JSON_BYTES:
            self.issue, self.status = "incomplete_or_oversize", "not_eligible"
            return ValidationResult(valid=False)
        value = output.strip(_WHITESPACE)
        if not value.startswith("```"):
            try:
                strict_json_loads(output)
            except StrictJSONError:
                self.issue, self.status = "invalid_json", "not_eligible"
                return ValidationResult(valid=False)
            return ValidationResult(valid=True)

        opening, _, rest = value.partition("\n")
        body, _, closing = rest.rpartition("\n")
        if (
            opening.rstrip(" \t\r") in ("```json", "```JSON", "```")
            and closing == "```"
            and len(output.encode("utf-8", errors="replace")) <= MAX_JSON_BYTES
        ):
            self._expected = _payload_digest(body)
        if self._expected is None:
            self.issue, self.status = "invalid_fence", "not_eligible"
            return ValidationResult(valid=False)
        self.issue = "fenced_json"
        if not self._can_retry():
            self.status = "disabled"
            return ValidationResult(valid=False)
        self.status = "requested"
        return ValidationResult(
            valid=False,
            retry=True,
            reason=(
                "Your last reply wrapped JSON in Markdown. Return that exact JSON again "
                "without the opening and closing fences. Preserve every key, value and "
                "their order. No prose, no tool calls, no further file operations."
            ),
        )

    async def before_turn(self, messages: list[LLMMessage], context: AgentInfo) -> list[LLMMessage]:
        if self.status == "requested":
            self.attempted = True
            self.status = "attempted"
        return messages

    async def after_turn(self, response: LLMResponse, context: AgentInfo) -> LLMResponse:
        self._terminal = response.stop_reason == "end_turn"
        if self.attempted:
            if any(isinstance(block, ToolUseBlock) for block in response.content):
                self.status = "tool_blocked"
            elif not self._terminal:
                self.status = "incomplete"
            if self.status != "attempted":
                # AnyCode runs this hook before dispatching any tool blocks.
                raise PlanError("JSON correction must be text only", reason_code="CONTEXT_INVALID")
        return response

    def accepts_correction(self, output: str) -> bool:
        """Check only restatement identity. The producer gate checks every delivery."""
        if not self.attempted or not self._terminal:
            return False
        if self.status == "attempted":
            actual = _payload_digest(output)
            if actual is None:
                self.status = "invalid_correction"
            elif actual != self._expected:
                self.status = "payload_changed"
            else:
                self.status = "corrected"
        return self.status == "corrected"
