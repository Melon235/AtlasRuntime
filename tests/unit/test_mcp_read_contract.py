"""Offline regression cases for the opt-in remote read path."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from anycode.structured.output import schema_to_openai_response_format
from anycode.types import ToolDefinition
from pydantic import BaseModel, ValidationError

from atlasos.planning.delivery import DeliveryError
from atlasos.planning.ir import PlanError, RawPlanCandidate
from atlasos.planning.planner import _projection_instructions
from atlasos.planning.read_contract import ReadContract, ReadRule
from atlasos.planning.read_receipts import ReadReceipts
from atlasos.tools.read_pulse import ReadSessionLost, keep_read_session, wrap_read

ARGS = {"rid": "doc-17", "query": "mcp"}
READ = ReadRule(
    "docs",
    "research_worker",
    "search_docs",
    json.dumps(ARGS),
    "document",
    path=("results",),
    fields=(("title", "title"), ("url", "contentUrl")),
    url_field="url",
    hosts=("learn.microsoft.com",),
)
MATH = ReadRule("numbers", "data_worker", "calculator", '{"a":18,"b":24}', "calculation")
POLICY = ReadContract((READ, MATH), "combine", "general_worker")
URL = "https://learn.microsoft.com/en-us/one?ref=a%2Fb"
SECOND = "https://learn.microsoft.com/en-us/two"
DATA = {
    "results": [
        {"title": "A", "contentUrl": URL, "snippet": "https://learn.microsoft.com/made-up"},
        {"title": "B", "contentUrl": SECOND},
    ]
}
DOC = {"title": "A", "url": URL}
NUM = {"answer": 42, "verified": True}


def candidate() -> dict[str, Any]:
    nodes = [
        {"node_id": key, "profile_alias": alias, "title": key, "objective": key}
        for key, alias in (
            ("docs", READ.profile),
            ("numbers", MATH.profile),
            ("combine", POLICY.profile),
        )
    ]
    return dict(
        nodes=nodes,
        final_node="combine",
        context_bindings=[r.binding("combine") for r in POLICY.rules],
    )


def parsed(obj: dict[str, Any]) -> RawPlanCandidate:
    return RawPlanCandidate.model_validate_json(json.dumps(obj), strict=True)


def test_host_projection_and_default_path() -> None:
    projection: dict[str, Any] = dict(
        execution="no_tools_workflow",
        profiles={alias: {} for alias in (READ.profile, MATH.profile, POLICY.profile)},
    )
    assert "Workers have no callable tools" in _projection_instructions(projection)
    POLICY.project(projection)
    assert "Workers have no callable tools" not in _projection_instructions(projection)
    assert "doc-17" not in json.dumps(projection)
    assert "doc-17" in POLICY.instruction("docs")
    assert "doc-17" not in POLICY.instruction("combine")
    schema = schema_to_openai_response_format(RawPlanCandidate)["json_schema"]["schema"]
    POLICY.narrow(schema)
    b = schema["$defs"]["ContextBindingSpec"]
    assert "output_port" not in b["properties"] and "evidence_id" not in b["properties"]
    assert b["properties"]["source_kind"]["enum"] == ["task_output"]
    assert b["additionalProperties"] is False
    assert POLICY.accepts(parsed(candidate()))


def test_schema_and_graph_drift_are_rejected() -> None:
    plan = candidate()
    plan["context_bindings"][0]["output_port"] = "wrong"
    with pytest.raises(ValidationError):
        parsed(plan)
    for field, changed in (("profile_alias", MATH.profile), ("node_id", "renamed")):
        plan = candidate()
        plan["nodes"][0][field] = changed
        assert not POLICY.accepts(parsed(plan))
    for field, changed in (("required", False), ("expected_type", "text"), ("input_slot", "wrong")):
        plan = candidate()
        plan["context_bindings"][0][field] = changed
        assert not POLICY.accepts(parsed(plan))
    plan = candidate()
    plan["context_bindings"].pop()
    assert not POLICY.accepts(parsed(plan))


def call(rule: ReadRule, args: Any = None) -> Any:
    return SimpleNamespace(
        id="call-" + rule.node, name=rule.tool, input=rule.arguments if args is None else args
    )


def dispatched(book: ReadReceipts, rule: ReadRule, data: Any, error: bool = False) -> None:
    book.request(rule.node, [call(rule)])
    book.begin(rule.node, rule.tool, rule.arguments)
    book.returned(rule.node, SimpleNamespace(data=json.dumps(data), is_error=error))


def populated() -> ReadReceipts:
    book = ReadReceipts("first", POLICY)
    dispatched(book, READ, DATA)
    dispatched(book, MATH, NUM)
    return book


@pytest.mark.parametrize(
    "bad",
    [
        {"query": "mcp"},
        {"rid": "new", "query": "mcp"},
        {**ARGS, "extra": True},
        {**ARGS, "query": "different"},
    ],
)
def test_arguments_checked_before_dispatch(bad: Any) -> None:
    book = ReadReceipts("r", POLICY)
    with pytest.raises(PlanError):
        book.request("docs", [call(READ, bad)])
    with pytest.raises(PlanError):
        book.begin("docs", READ.tool, ARGS)


def test_no_skip_replay_wrong_tool_or_cross_run() -> None:
    with pytest.raises(DeliveryError, match="mcp_missing_read"):
        ReadReceipts("other", POLICY).verify("docs", json.dumps(DOC))
    book = ReadReceipts("r", POLICY)
    with pytest.raises(PlanError):
        book.request("docs", [call(MATH)])
    with pytest.raises(PlanError):
        ReadReceipts("r", POLICY).request("docs", [call(READ), call(READ)])
    book = populated()
    with pytest.raises(PlanError):
        book.begin("docs", READ.tool, ARGS)
    with pytest.raises(DeliveryError):
        book.verify("docs", json.dumps(DOC))
    failed = ReadReceipts("r", POLICY)
    dispatched(failed, READ, DATA, error=True)
    with pytest.raises(DeliveryError):
        failed.verify("docs", json.dumps(DOC))


@pytest.mark.parametrize(
    "bad",
    [
        URL,
        {"title": "A"},
        {**DOC, "extra": 1},
        {**DOC, "url": SECOND},
        {**DOC, "url": URL.replace("%2F", "/")},
        {**DOC, "url": URL + "#invented"},
        {**DOC, "url": "https://learn.microsoft.com/made-up"},
    ],
)
def test_only_one_complete_observed_record_is_eligible(bad: Any) -> None:
    with pytest.raises(DeliveryError):
        populated().verify("docs", json.dumps(bad))


@pytest.mark.parametrize(
    "untrusted",
    [
        "http://learn.microsoft.com/a",
        "https://learn.microsoft.com.example.org/x",
        "https://user@learn.microsoft.com/a",
        "https://learn.microsoft.com:8443/a",
        "https://learn.microsoft.com/a\n",
        "https://learn.microsoft.com/a b",
    ],
)
def test_bad_origin_is_rejected_even_when_returned(untrusted: str) -> None:
    returned = {"results": [{"title": "A", "contentUrl": untrusted}]}
    assert not READ.choices(json.dumps(returned))


def test_false_consensus_and_duplicate_json_keys() -> None:
    book = populated()
    invented = {"title": "A", "url": "https://learn.microsoft.com/fabricated"}
    with pytest.raises(DeliveryError):
        book.verify("docs", json.dumps(invented))
    with pytest.raises(DeliveryError):
        book.verify("combine", json.dumps({"document": invented, "calculation": NUM}))
    with pytest.raises(DeliveryError):
        book.verify("numbers", '{"answer":42,"verified":true,"verified":true}')


def test_exact_merge_and_typed_values() -> None:
    book = populated()
    book.verify("docs", json.dumps(DOC))
    book.verify("numbers", json.dumps(NUM))
    for wrong in (
        {"document": DOC},
        {"document": DOC, "calculation": {"answer": 42}},
        {"document": DOC, "calculation": {"answer": 42, "verified": 1}},
        {"document": {"title": "B", "url": SECOND}, "calculation": NUM},
        {"document": NUM, "calculation": DOC},
    ):
        with pytest.raises(DeliveryError):
            book.verify("combine", json.dumps(wrong))
    book.verify("combine", json.dumps({"calculation": NUM, "document": DOC}, sort_keys=True))


def definition(execute: Any) -> ToolDefinition:
    return ToolDefinition(
        name=READ.tool, description="test", input_model=BaseModel, execute=execute
    )


async def test_pulse_failure_stops_dispatch_and_exit_reaps() -> None:
    started = asyncio.Event()
    calls = 0

    async def ping() -> None:
        started.set()
        raise OSError("expired")

    async def execute(*_: Any) -> None:
        nonlocal calls
        calls += 1

    async with keep_read_session(ping, interval=0.02, ping_timeout=0.01) as pulse:
        tool = wrap_read(definition(execute), pulse, READ.node, None)
        await asyncio.wait_for(started.wait(), 2)
        result = await tool.execute(ARGS, None)
        assert result.is_error and calls == 0
    with pytest.raises(ReadSessionLost):
        async with pulse.dispatch():
            pytest.fail("closed session used")


async def test_native_wrapper_and_pulse_lifetime() -> None:
    book = ReadReceipts("r", POLICY)
    book.request("docs", [call(READ)])
    ready = asyncio.Event()
    count = 0
    executions = 0

    async def ping() -> None:
        nonlocal count
        count += 1
        if count == 2:
            ready.set()

    async def execute(*_: Any) -> Any:
        nonlocal executions
        executions += 1
        return SimpleNamespace(is_error=False, data=json.dumps(DATA))

    async with keep_read_session(ping, interval=0.02, ping_timeout=0.01) as pulse:
        await asyncio.wait_for(ready.wait(), 2)
        tool = wrap_read(definition(execute), pulse, READ.node, book)
        await tool.execute(ARGS, None)
        book.verify("docs", json.dumps(DOC))
        with pytest.raises(PlanError):
            await tool.execute(ARGS, None)
    assert executions == 1
    closed = count
    await asyncio.sleep(0.05)
    assert count == closed


async def test_timeout_does_not_retry() -> None:
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    pings = 0

    async def ping() -> None:
        nonlocal pings
        pings += 1
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async with keep_read_session(ping, interval=0.02, ping_timeout=0.01) as pulse:
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.wait_for(cancelled.wait(), 2)
        with pytest.raises(ReadSessionLost):
            async with pulse.dispatch():
                pytest.fail("timed out")
        assert pings == 1
