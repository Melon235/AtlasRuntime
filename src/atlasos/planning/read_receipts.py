"""A receipt exists only after successful dispatch in this run's read scope."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Never

from anycode.types import AgentInfo, LLMMessage, LLMResponse, ToolUseBlock

from atlasos.planning.delivery import DeliveryError
from atlasos.planning.ir import PlanError, canonical_sha256
from atlasos.planning.read_contract import ReadContract, ReadRule, encode
from atlasos.planning.strict_json import strict_json_loads
from atlasos.planning.turns import WorkerTurns
from atlasos.tools.registry import provider_tool_name


@dataclass(frozen=True, slots=True)
class Receipt:
    source: str
    choices: frozenset[str]


class ReadReceipts:
    """One per admitted graph. No result cache or cross-run receipt import."""

    def __init__(self, run_id: str, contract: ReadContract | ReadRule) -> None:
        self.run_id = run_id
        self.contract = contract if isinstance(contract, ReadContract) else None
        self.rules = (
            contract.nodes if isinstance(contract, ReadContract) else {contract.node: contract}
        )
        self._requests: dict[str, str] = {}
        self._dispatched: set[str] = set()
        self._failed: set[str] = set()
        self._receipts: dict[str, Receipt] = {}
        self._accepted: dict[str, str] = {}

    def _reject(self, node: str) -> Never:
        self._failed.add(node)
        raise PlanError("Remote read violates Host contract", reason_code="MCP_READ_REJECTED")

    def request(self, node: str, calls: list[Any]) -> None:
        """Inspect original arguments after settlement, before native tool execution."""
        if not calls:
            return
        rule = self.rules.get(node)
        if rule is None or len(calls) != 1 or node in self._requests or node in self._failed:
            self._reject(node)
        call = calls[0]
        if (
            call.name != provider_tool_name(rule.tool)
            or not call.id
            or not self._matches(rule, call.input)
        ):
            self._reject(node)
        self._requests[node] = call.id

    @staticmethod
    def _matches(rule: ReadRule, value: object) -> bool:
        try:
            return isinstance(value, dict) and encode(value) == encode(rule.arguments)
        except (ValueError, TypeError, RecursionError):
            return False

    def begin(self, node: str, tool: str, validated: Any) -> None:
        # No await between the claim and recording it. A timeout never releases it.
        rule = self.rules.get(node)
        if hasattr(validated, "model_dump"):
            validated = validated.model_dump(mode="json", by_alias=True, exclude_unset=True)
        if (
            rule is None
            or node not in self._requests
            or node in self._dispatched
            or node in self._failed
            or tool != rule.tool
            or not self._matches(rule, validated)
        ):
            self._reject(node)
        self._dispatched.add(node)

    def returned(self, node: str, result: Any) -> None:
        if (
            node not in self._dispatched
            or node in self._receipts
            or node in self._failed
            or result.is_error
            or not isinstance(result.data, str)
        ):
            self._failed.add(node)
            return
        rule = self.rules[node]
        try:
            choices = rule.choices(result.data)
            if not choices:
                self._failed.add(node)
                return
            source = canonical_sha256(
                [self.run_id, node, self._requests[node], rule.tool, rule.arguments, result.data]
            )
            self._receipts[node] = Receipt(
                source, frozenset(canonical_sha256([source, row]) for row in choices)
            )
        except (ValueError, UnicodeError, RecursionError, TypeError):
            self._failed.add(node)

    def verify(self, node: str, raw: str) -> None:
        """Called for producers AND the final sink, after the native terminal checks."""
        if node in self._failed or node in self._accepted:
            raise DeliveryError("mcp_read_invalid")
        try:
            value = strict_json_loads(raw)
        except (ValueError, RecursionError, TypeError):
            raise DeliveryError("invalid_json") from None
        if not isinstance(value, dict):
            raise DeliveryError("expected_object")
        if self.contract is None or node != self.contract.final:
            receipt = self._receipts.get(node)
            if not receipt:
                raise DeliveryError("mcp_missing_read")
            digest = canonical_sha256([receipt.source, value])
            if digest not in receipt.choices:
                raise DeliveryError("mcp_source_mismatch")
            self._accepted[node] = digest
            return
        if not self.contract.unwrap_single and set(value) != {r.key for r in self.contract.rules}:
            raise DeliveryError("mcp_merge_keys")
        for rule in self.contract.rules:
            proof = self._receipts.get(rule.node)
            if not proof or rule.node in self._failed:
                raise DeliveryError("mcp_missing_read")
            item = value if self.contract.unwrap_single else value[rule.key]
            digest = canonical_sha256([proof.source, item])
            if self._accepted.get(rule.node) != digest:
                raise DeliveryError("mcp_merge_mismatch")
        self._accepted[node] = canonical_sha256(value)


class ReadTurns(WorkerTurns):
    """Validate the whole tool batch after settlement, before AnyCode dispatches it."""

    def __init__(self, limit: int, node: str, receipts: ReadReceipts) -> None:
        super().__init__(limit, closeout=False, ready=lambda: False, handoff=None)
        self.node = node
        self.receipts = receipts

    async def before_turn(self, messages: list[LLMMessage], context: AgentInfo) -> list[LLMMessage]:
        self.used += 1
        if self.used > 1:
            # The planned adapter accounts for the exact tool-free outgoing request.
            self.phase = "text_only"
        return messages

    async def after_turn(self, response: LLMResponse, context: AgentInfo) -> LLMResponse:
        calls = [block for block in response.content if isinstance(block, ToolUseBlock)]
        if calls and (self.used != 1 or response.stop_reason != "tool_use"):
            raise PlanError("unexpected remote tool call", reason_code="MCP_READ_REJECTED")
        self.receipts.request(self.node, calls)
        return await super().after_turn(response, context)
