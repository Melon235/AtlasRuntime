"""The frozen producer prompt must agree with the host's strict JSON check."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from anycode.types import TextBlock
from pydantic import ValidationError

from atlasos.app.goal_sandbox import GoalSandboxOptions
from atlasos.config import AtlasConfig, ContextConfig
from atlasos.context.models import context_content_digest
from atlasos.integrations.deepseek import DeepSeekAdapter
from atlasos.planning import (
    ContextBindingSpec,
    ContextContract,
    ExplorerPrincipal,
    GraphCodingRun,
    OutputPortSpec,
    PlannedExecutionAdapter,
    PlanningRun,
    PlanRequest,
    RawPlanCandidate,
    RepositoryExplorer,
    RepoSnapshot,
)
from atlasos.planning.delivery import DeliveryError, prepare_delivery
from tests.helpers.planning_git import commit_files
from tests.helpers.support_graph_coding_tools import ScriptedWorker, edge, node


def _host(tmp_path: Path) -> tuple[PlanRequest, RepositoryExplorer]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "input").write_bytes(b"example\n")
    snap = RepoSnapshot.from_directory(
        repo,
        snapshot_id="snapshot",
        commit_sha=commit_files(repo, "input"),
        tracked_files=("input",),
    )
    explorer = RepositoryExplorer(
        snapshot=snap, principal=ExplorerPrincipal("host:test", "test", snap.snapshot_id)
    )
    return PlanRequest(
        run_id="test", user_goal="Compute a report", repo_snapshot=snap.to_ref()
    ), explorer


def _proposal(
    ports: tuple[str, ...], *, whole: bool, as_json: bool, contract: ContextContract | None = None
) -> RawPlanCandidate:
    declared = tuple(
        OutputPortSpec.model_validate(dict(port_name=f"field{i}", value_type=value))
        for i, value in enumerate(ports)
    )
    producer = node("compute").model_copy(update={"output_ports": declared})
    binding = ContextBindingSpec(
        consumer_node="final",
        input_slot="private_slot",
        producer_node="compute",
        source_kind="task_output" if whole else "producer_port",
        output_port=None if whole else "field0",
        expected_type="json" if as_json else "markdown",
        contract=contract,
    )
    return RawPlanCandidate(
        nodes=(producer, node("final")),
        execution_edges=(edge("compute", "final"),),
        context_bindings=(binding,),
        final_node="final",
    )


@pytest.mark.parametrize(
    ("ports", "whole", "as_json", "changed"),
    [
        ((), True, True, True),
        (("markdown",), True, True, True),
        (("json",), False, True, True),
        (("markdown", "text"), False, False, True),
        (("markdown",), False, False, False),
        ((), True, False, False),
    ],
)
def test_hint_only_changes_json_producer(
    tmp_path: Path, ports: tuple[str, ...], whole: bool, as_json: bool, changed: bool
) -> None:
    request, explorer = _host(tmp_path)
    proposal = _proposal(ports, whole=whole, as_json=as_json)

    def compile_graph(config: AtlasConfig):
        graph = GraphCodingRun(
            request,
            explorer=explorer,
            config=config,
            run_dir=tmp_path / "run",
            sandbox=GoalSandboxOptions(provider="opensandbox", require_real=True),
            limit_tokens=100_000,
        )
        return graph.prepare_static(proposal, model="offline")

    before = compile_graph(AtlasConfig(context=ContextConfig(graph_json_reply_hint=False)))
    after = compile_graph(AtlasConfig())
    after.verify_integrity()
    assert (before.plan_digest != after.plan_digest) is changed
    assert before.context_bindings == after.context_bindings
    old, new = ({n.node_id: n for n in plan.nodes} for plan in (before, after))
    assert old["final"] == new["final"]
    assert "private_slot" not in new["compute"].system_prompt
    assert ("without Markdown code fences" in new["compute"].system_prompt) is changed
    if len(ports) > 1:
        assert 'top-level "ports" object' in new["compute"].system_prompt


@pytest.mark.parametrize("whole", [True, False])
@pytest.mark.parametrize(
    ("reply", "accepted"),
    [
        ('{"sum":4}', True),
        ('```json\n{"sum":4}\n```', False),
        ('{"sum":4,"sum":7}', False),
    ],
)
async def test_hint_never_relaxes_json_admission(
    tmp_path: Path, whole: bool, reply: str, accepted: bool
) -> None:
    request, explorer = _host(tmp_path)
    run = PlanningRun(request, explorer=explorer, limit_tokens=100_000, json_reply_hint=True)
    plan = run.freeze_static(
        _proposal(() if whole else ("json",), whole=whole, as_json=True), model="offline"
    )
    workers = {
        "compute": ScriptedWorker([TextBlock(text=reply)], []),
        "final": ScriptedWorker([TextBlock(text="Done")], []),
    }
    result = await PlannedExecutionAdapter().run(plan, run=run, adapter_factory=workers.__getitem__)
    assert "without Markdown code fences" in (workers["compute"].observed[0][1].system_prompt or "")
    assert result.nodes["compute"].output == reply
    assert bool(workers["final"].observed) is accepted
    assert result.failure_code == (None if accepted else "CONTEXT_INVALID")


@pytest.mark.parametrize(
    "finish,stop,issue",
    [
        ("stop", "end_turn", None),
        ("length", "max_tokens", "output_truncated"),
        ("content_filter", "content_filter", "output_filtered"),
        ("tool_calls", "tool_use", "unfinished_tool_turn"),
        (None, "unknown", "unknown_stop"),
        ("other-sensitive-value", "unknown", "unknown_stop"),
    ],
)
async def test_plain_text_delivery_uses_finish_reason_instead_of_usage(
    tmp_path: Path,
    finish: str | None,
    stop: str,
    issue: str | None,
) -> None:
    request, explorer = _host(tmp_path)
    run = PlanningRun(request, explorer=explorer, limit_tokens=100_000)
    plan = run.freeze_static(_proposal((), whole=True, as_json=False), model="offline")

    async def create(**kwargs):
        choice = SimpleNamespace(
            finish_reason=finish, message=SimpleNamespace(content="Draft", tool_calls=None)
        )
        usage = dict(prompt_tokens=20, completion_tokens=kwargs["max_tokens"])
        return SimpleNamespace(id="response", model="offline", choices=[choice], usage=usage)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    final = ScriptedWorker([TextBlock(text="Done")], [])
    workers = {"compute": DeepSeekAdapter(client=client), "final": final}
    result = await PlannedExecutionAdapter().run(plan, run=run, adapter_factory=workers.__getitem__)
    (record,) = result.execution_usage["by_node"]["compute"]["requests"]
    assert record["stop_reason"] == stop
    assert record["output_tokens"] == record["max_tokens"] == plan.max_tokens
    assert result.dependency_admission["compute"]["delivery_issue"] == issue
    assert bool(final.observed) is (issue is None)
    assert result.failure_code == (None if issue is None else "CONTEXT_INVALID")


@pytest.mark.parametrize(
    "text,fields,limit,issue",
    [
        ("你好", (), 6, None),
        ("你好", (), 5, "max_bytes_exceeded"),
        ("", (), 5, "missing_output"),
        ('{"a":null}', ("a",), 10, None),
        ('{"a":1}', ("a", "b"), 50, "missing_field"),
        ('["a"]', ("a",), 50, "expected_object"),
        ('{"a":1,"a":2}', ("a",), 50, "invalid_json"),
        ('{"a":3}', ("a",), 6, "max_bytes_exceeded"),
    ],
)
async def test_frozen_contract_validates_delivered_value(
    tmp_path: Path,
    text: str,
    fields: tuple[str, ...],
    limit: int,
    issue: str | None,
) -> None:
    request, explorer = _host(tmp_path)
    run = PlanningRun(request, explorer=explorer, limit_tokens=100_000)
    contract = ContextContract(required_fields=fields, max_bytes=limit)
    proposal = _proposal((), whole=True, as_json=bool(fields), contract=contract)
    plan = run.freeze_static(proposal, model="offline")
    plan.verify_integrity()
    assert plan.context_bindings[0].contract == contract
    assert f"{limit} UTF-8 bytes" in plan.node("compute").system_prompt
    assert "private_slot" not in plan.node("compute").system_prompt
    assert "DELIVERY (" not in plan.node("final").system_prompt
    workers = {
        "compute": ScriptedWorker([TextBlock(text=text)], []),
        "final": ScriptedWorker([TextBlock(text="Done")], []),
    }
    result = await PlannedExecutionAdapter().run(plan, run=run, adapter_factory=workers.__getitem__)
    assert result.nodes["compute"].delivery_issue == issue
    assert bool(workers["final"].observed) is (issue is None)
    assert (result.status == "succeeded") is (issue is None)


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"max_bytes": False},
        {"max_bytes": 0},
        {"max_bytes": 262145},
        {"required_fields": ["key", "key"]},
        {"required_fields": ["bad\nkey"]},
        {"required_fields": [f"key{i}" for i in range(33)]},
        {"max_bytes": 100, "allow_truncated": True},
    ],
)
def test_invalid_contract_cannot_enter_the_plan(bad: dict) -> None:
    with pytest.raises(ValidationError):
        ContextContract.model_validate(bad)


def test_contract_cannot_override_type_or_extend_evidence_access() -> None:
    with pytest.raises(ValidationError, match="requires a JSON binding"):
        _proposal((), whole=True, as_json=False, contract=ContextContract(required_fields=("x",)))
    with pytest.raises(ValidationError, match="evidence_ref"):
        ContextBindingSpec(
            consumer_node="final",
            source_kind="evidence_ref",
            evidence_id="example",
            expected_type="evidence",
            input_slot="data",
            contract=ContextContract(max_bytes=4),
        )


def test_valid_stale_reply_cannot_replace_empty_terminal_response(tmp_path: Path) -> None:
    request, explorer = _host(tmp_path)
    run = PlanningRun(request, explorer=explorer, limit_tokens=100_000)
    plan = run.freeze_static(_proposal((), whole=True, as_json=True), model="offline")
    assert "contract" not in plan.canonical_payload()["context_bindings"][0]
    with pytest.raises(DeliveryError, match="terminal_output_mismatch"):
        prepare_delivery(
            plan.node("compute"),
            plan.context_bindings,
            '{"stale":true}',
            stop_reason="end_turn",
            terminal_digest=context_content_digest(""),
        )
