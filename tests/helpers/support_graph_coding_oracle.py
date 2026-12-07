"""Offline product test support extracted from the archived development tests."""

from __future__ import annotations

from pathlib import Path

from atlasos.planning import ContextBindingSpec, OutputPortSpec, PlanNodeSpec, RawPlanCandidate
from tests.helpers.support_graph_coding_tools import edge, node

_FIXTURE = Path(__file__).resolve().parents[2] / "examples" / "workspaces" / "uat_repo"


_CODE = "csv_parser.py"


_TEST = "tests/test_csv_parser.py"


def _port(spec: PlanNodeSpec, name: str) -> PlanNodeSpec:
    return spec.model_copy(update={"output_ports": (OutputPortSpec(port_name=name),)})


def _bind(source: str, port: str, target: str) -> ContextBindingSpec:
    return ContextBindingSpec(
        consumer_node=target,
        input_slot=port,
        source_kind="producer_port",
        producer_node=source,
        output_port=port,
    )


def _candidate() -> RawPlanCandidate:
    return RawPlanCandidate(
        nodes=(
            _port(node("reader-a", reads=(_CODE,)), "findings"),
            _port(node("reader-b", reads=(_TEST,)), "constraints"),
            _port(node("writer", reads=(_CODE,), writes=(_CODE,)), "change_summary"),
            _port(node("verifier", reads=(_CODE,)), "review"),
            node("final"),
        ),
        execution_edges=(
            edge("reader-a", "writer"),
            edge("reader-b", "writer"),
            edge("writer", "verifier"),
            edge("verifier", "final"),
        ),
        context_bindings=(
            _bind("reader-a", "findings", "writer"),
            _bind("reader-b", "constraints", "writer"),
            _bind("writer", "change_summary", "verifier"),
            _bind("writer", "change_summary", "final"),
            _bind("verifier", "review", "final"),
        ),
        final_node="final",
    )
