"""Exercise bounded JSON correction through the native graph and sandbox tool ledger."""

from pathlib import Path

import pytest
from anycode.types import TextBlock, ToolUseBlock

from atlasos.app.goal_sandbox import GoalSandboxOptions
from atlasos.budget import RunBudgetState
from atlasos.config import AtlasConfig, ContextConfig
from atlasos.planning import (
    ContextBindingSpec,
    ExplorerPrincipal,
    GraphCodingRun,
    HostPolicySnapshot,
    OutputPortSpec,
    PlanRequest,
    RawPlanCandidate,
    RepositoryExplorer,
    RepoSnapshot,
)
from tests.helpers.planning_git import commit_files
from tests.helpers.support_graph_coding_admission import GraphFakeSandboxProvider
from tests.helpers.support_graph_coding_tools import ScriptedWorker, call, edge, node

_BODY = '{"result": 42, "unit": "a b"}'
_FENCE = f"```json\n{_BODY}\n```"


async def _run(
    tmp_path: Path,
    first: str,
    second: str | ToolUseBlock,
    *,
    enabled: bool = True,
    writer: bool = False,
    named: bool = False,
    envelope: bool = False,
    required: bool = True,
    raw_consumer: bool = False,
    last_settlement: str = "reported",
):
    repo = tmp_path / "repo"
    repo.mkdir()
    paths = ("input", "out")
    for path in paths:
        (repo / path).write_bytes(b"input\n")
    snapshot = RepoSnapshot.from_directory(
        repo, snapshot_id="fixture", commit_sha=commit_files(repo, *paths), tracked_files=paths
    )
    explorer = RepositoryExplorer(
        snapshot=snapshot, principal=ExplorerPrincipal("host:test", "test", snapshot.snapshot_id)
    )
    explorer.list_files()
    provider = GraphFakeSandboxProvider(tmp_path / "fake", shell="git-bash")
    graph = GraphCodingRun(
        PlanRequest(
            run_id="test",
            user_goal="Write a report",
            repo_snapshot=snapshot.to_ref(),
            host_policy_snapshot=HostPolicySnapshot(
                allowed_read_paths=paths, allowed_write_paths=("out",)
            ),
        ),
        explorer=explorer,
        run_dir=tmp_path / "run",
        sandbox=GoalSandboxOptions(
            provider="fake", require_real=False, provider_factory=lambda _: provider
        ),
        config=AtlasConfig(context=ContextConfig(graph_json_fence_repair=enabled)),
        limit_tokens=100_000,
    )
    producer, consumer = ("write", "final") if writer else ("read", "write")
    nodes = [
        node("read", reads=("input",)),
        node("write", reads=("out",), writes=("out",)),
        node("final"),
    ]
    if named:
        idx = int(writer)
        ports = [OutputPortSpec(port_name="report", value_type="json")]
        if envelope:
            ports.append(OutputPortSpec(port_name="private", value_type="text"))
        nodes[idx] = nodes[idx].model_copy(update={"output_ports": tuple(ports)})
    extra = (
        (
            ContextBindingSpec(
                source_kind="task_output",
                producer_node="read",
                consumer_node="final",
                expected_type="markdown",
                input_slot="original",
            ),
        )
        if raw_consumer
        else ()
    )
    plan = graph.prepare_static(
        RawPlanCandidate(
            nodes=tuple(nodes),
            execution_edges=(edge("read", "write"), edge("write", "final")),
            context_bindings=(
                ContextBindingSpec(
                    source_kind="producer_port" if named else "task_output",
                    producer_node=producer,
                    output_port="report" if named else None,
                    expected_type="json",
                    consumer_node=consumer,
                    input_slot="item",
                    required=required,
                ),
                *extra,
            ),
            final_node="final",
        ),
        model="offline",
    )
    answer = TextBlock(text=second) if isinstance(second, str) else second
    scripts: dict[str, list[TextBlock | ToolUseBlock]] = {
        "read": [call("file_read", path="input"), TextBlock(text="Read")],
        "write": [call("file_write", path="out", content="once"), TextBlock(text="Written")],
        "final": [TextBlock(text="Complete")],
    }
    scripts[producer][-1:] = [TextBlock(text=first), answer]
    if last_settlement == "written_off":
        # An exhausted script raises on the first correction request.
        scripts[producer].pop()
    workers = {k: ScriptedWorker(v, []) for k, v in scripts.items()}
    result = await graph.execute(plan, worker_adapter_factory=workers.__getitem__)
    assert result.sandbox["cleanup"] == "destroyed"
    record = result.sandbox["execution"][producer]
    assert len(record["requests"]) == len(workers[producer].observed) + (
        last_settlement == "rejected"
    )
    assert all(req["settlement"] == "reported" for req in record["requests"][:-1])
    assert record["requests"][-1]["settlement"] == last_settlement
    return result, workers, record["json_handoff"]


@pytest.mark.parametrize("writer", [False, True])
@pytest.mark.parametrize("named", [False, True])
async def test_corrected_json_is_published_without_replaying_tools(
    tmp_path: Path, writer: bool, named: bool
) -> None:
    reply = '{"result":42,"unit":"a b"}'
    result, workers, trace = await _run(tmp_path, _FENCE, reply, writer=writer, named=named)
    assert result.execution.status == "succeeded", (trace, result.execution.failure_code)
    assert trace == dict(issue="fenced_json", attempted=True, status="corrected")
    assert [a["tool"] for a in result.sandbox["actions"]] == ["file_read", "file_write"]
    assert result.seal and (result.seal.candidate_root / "out").read_bytes() == b"once"
    producer, consumer = ("write", "final") if writer else ("read", "write")
    assert len(workers[producer].observed) == 3
    messages = workers[producer].observed[-1][0]
    assert messages[-2].role == "assistant" and messages[-2].content == [TextBlock(text=_FENCE)]
    assert "no tool calls" in str(messages[-1].content)
    assert result.execution.nodes[producer].output == reply
    block = workers[consumer].observed[0][0][0].content[0]
    assert isinstance(block, TextBlock) and reply in block.text and "```" not in block.text


@pytest.mark.parametrize(
    ("retry", "status"),
    [
        ('{"result":43,"unit":"a b"}', "payload_changed"),
        ('{"result":42,"unit":"ab"}', "payload_changed"),
        ('{"result":42,"result":42,"unit":"a b"}', "invalid_correction"),
        (_FENCE, "invalid_correction"),
        (call("file_write", path="out", content="twice"), "tool_blocked"),
    ],
)
async def test_bad_correction_cannot_publish_or_write_again(
    tmp_path: Path, retry: str | ToolUseBlock, status: str
) -> None:
    result, workers, trace = await _run(tmp_path, _FENCE, retry, writer=True)
    assert trace["status"] == status
    assert result.execution.failure_code == "CONTEXT_INVALID"
    assert result.execution.dependency_admission["write"]["admitted"]
    assert not result.execution.dependency_admission["final"]["admitted"]
    assert not workers["final"].observed
    assert len(workers["write"].observed) == 3
    assert [a["tool"] for a in result.sandbox["actions"]] == ["file_read", "file_write"]
    assert result.seal and (result.seal.candidate_root / "out").read_bytes() == b"once"


@pytest.mark.parametrize(
    ("reply", "enabled", "required", "success"),
    [
        (_BODY, True, True, True),
        (_FENCE, False, True, False),
        (_FENCE, True, False, False),
        ("Explanation\n" + _FENCE, True, True, False),
        (_FENCE + "\n" + _FENCE, True, True, False),
        ('```json\n{"q":1,"q":2}\n```', True, True, False),
        ("```json\nNaN\n```", True, True, False),
    ],
)
async def test_no_extra_request_outside_exact_fence(
    tmp_path: Path, reply: str, enabled: bool, required: bool, success: bool
) -> None:
    result, workers, trace = await _run(tmp_path, reply, _BODY, enabled=enabled, required=required)
    assert (result.execution.status == "succeeded") == success
    assert len(workers["read"].observed) == 2
    assert not trace or not trace["attempted"]
    if not success:
        assert result.execution.failure_code == "CONTEXT_INVALID"
        assert not workers["write"].observed
        assert not result.execution.dependency_admission["write"]["admitted"]


async def test_do_not_change_a_shared_text_dependency(tmp_path: Path) -> None:
    result, workers, trace = await _run(tmp_path, _FENCE, _BODY, named=True, raw_consumer=True)
    assert trace is None and len(workers["read"].observed) == 2
    assert result.execution.failure_code == "CONTEXT_INVALID" and not workers["write"].observed


async def test_repaired_envelope_still_exposes_only_the_bound_port(tmp_path: Path) -> None:
    payload = '{"ports":{"report":{"total":4},"private":"not-for-consumer"}}'
    result, workers, trace = await _run(
        tmp_path, f"```JSON\r\n{payload}\r\n```", payload, named=True, envelope=True
    )
    assert result.execution.status == "succeeded" and trace["status"] == "corrected"
    block = workers["write"].observed[0][0][0].content[0]
    assert isinstance(block, TextBlock) and '"total": 4' in block.text
    assert "not-for-consumer" not in block.text


async def test_lost_correction_cannot_fall_back_to_a_second_request(tmp_path: Path) -> None:
    result, workers, _ = await _run(tmp_path, _FENCE, _BODY, last_settlement="written_off")
    assert result.execution.failure_code == "PROVIDER_FAILURE"
    assert len(workers["read"].observed) == 3 and not workers["write"].observed
    assert result.execution.budget["requests_written_off"] == 1


async def test_correction_must_fit_the_shared_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admit = RunBudgetState.admit

    async def limited(state: RunBudgetState, **kwargs):
        if state.requests_started == 2:
            state.limit_tokens = state.used_tokens + 1
        return await admit(state, **kwargs)

    monkeypatch.setattr(RunBudgetState, "admit", limited)
    result, workers, _ = await _run(tmp_path, _FENCE, _BODY, last_settlement="rejected")
    assert result.execution.failure_code == "BUDGET_EXHAUSTED"
    assert len(workers["read"].observed) == 2 and not workers["write"].observed
    assert result.execution.budget["admission_rejections"] == 1
    assert result.execution.budget["reserved_tokens"] == 0
