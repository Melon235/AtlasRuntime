"""Check a planned producer's complete delivery before the Context Store sees any value."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from atlasos.context.models import context_content_digest
from atlasos.planning.ir import (
    OUTPUT_PORTS_ENVELOPE_KEY,
    ContextBindingSpec,
    FrozenPlanNode,
    PlanError,
)
from atlasos.planning.strict_json import StrictJSONError, strict_json_loads


class DeliveryError(PlanError):
    """Only Host-defined categories may be projected into execution evidence."""

    def __init__(self, issue: str) -> None:
        self.issue = issue
        missing = issue in ("missing_output", "missing_port")
        super().__init__(
            f"Context delivery failed ({issue})",
            reason_code="MISSING_REQUIRED_CONTEXT" if missing else "CONTEXT_INVALID",
        )


@dataclass(frozen=True)
class PreparedDelivery:
    task_output: str | None
    ports: dict[str, str]


def _parse(raw: str) -> Any:
    try:
        return strict_json_loads(raw)
    except StrictJSONError as error:
        raise DeliveryError("invalid_json") from error


def prepare_delivery(
    node: FrozenPlanNode,
    bindings: tuple[ContextBindingSpec, ...],
    output: str,
    *,
    stop_reason: str | None,
    terminal_digest: str | None,
) -> PreparedDelivery:
    """Validate all bound views together, without publishing unbound siblings."""
    if stop_reason != "end_turn":
        issue = {
            "max_tokens": "output_truncated",
            "content_filter": "output_filtered",
            "tool_use": "unfinished_tool_turn",
        }.get(stop_reason or "", "unknown_stop")
        raise DeliveryError(issue)
    try:
        digest = context_content_digest(output)
    except UnicodeEncodeError as error:
        raise DeliveryError("invalid_text") from error
    # AnyCode can retain a previous reply when the last response has no text.
    if terminal_digest != digest:
        raise DeliveryError("terminal_output_mismatch")

    present = bool(output.strip(" \t\r\n"))
    envelope: dict[str, Any] = {}
    needs_envelope = node.output_protocol == "ports_envelope" and any(
        binding.output_port for binding in bindings
    )
    parsed = None
    if present and (needs_envelope or any(b.expected_type == "json" for b in bindings)):
        parsed = _parse(output)
        if needs_envelope:
            ports = parsed.get(OUTPUT_PORTS_ENVELOPE_KEY) if isinstance(parsed, dict) else None
            if not isinstance(ports, dict):
                raise DeliveryError("invalid_envelope")
            envelope = ports

    task_output = None
    values: dict[str, str] = {}
    for binding in bindings:
        port = binding.output_port
        named = port is not None and needs_envelope
        if not present or (named and port not in envelope):
            if binding.required:
                raise DeliveryError("missing_port" if port else "missing_output")
            continue

        value = output
        obj = parsed
        if port is not None and named:
            obj = envelope[port]
            if binding.expected_type == "json":
                value = json.dumps(obj, allow_nan=False, sort_keys=True)
            elif isinstance(obj, str) and obj.strip():
                value = obj
            else:
                raise DeliveryError("invalid_port_type")
        if not value.strip():
            raise DeliveryError("invalid_text")

        contract = binding.contract
        if contract is not None:
            if contract.max_bytes is not None and len(value.encode("utf-8")) > contract.max_bytes:
                raise DeliveryError("max_bytes_exceeded")
            if contract.required_fields:
                if not isinstance(obj, dict):
                    raise DeliveryError("expected_object")
                if any(key not in obj for key in contract.required_fields):
                    raise DeliveryError("missing_field")
        if port is None:
            task_output = value
        else:
            values[port] = value

    return PreparedDelivery(task_output, values)
