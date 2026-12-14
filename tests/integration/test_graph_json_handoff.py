"""Exercise bounded JSON correction through the native graph and sandbox tool ledger."""

from pathlib import Path

import pytest
from anycode.providers._openai_compat import map_stop_reason
from anycode.types import TextBlock, ToolUseBlock

from atlasos.app.goal_sandbox import GoalSandboxOptions
from atlasos.budget import RunBudgetState
from atlasos.config import AtlasConfig, ContextConfig, SchedulerConfig
from atlasos.context.store import RunScopedContextStore
from atlasos.planning import (
    ContextBindingSpec,
    ContextContract,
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
    contract: ContextContract | None = None,
    bind_private: bool = False,
    last_settlement: str = "reported",
    scheduler: SchedulerConfig | None = None,
    writer_script: list[TextBlock | ToolUseBlock] | None = None,
    stream_fallback: bool = False,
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
        config=AtlasConfig(
            context=ContextConfig(graph_json_fence_repair=enabled),
            scheduler=scheduler or SchedulerConfig(),
        ),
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
    if bind_private:
        extra += (
            ContextBindingSpec(
                source_kind="producer_port",
                producer_node=producer,
                output_port="private",
                consumer_node=consumer,
                expected_type="text",
                input_slot="more",
            ),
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
                    contract=contract,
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
    if writer_script is not None:
        scripts["write"] = writer_script
    if last_settlement == "written_off":
        # An exhausted script raises on the first correction request.
        scripts[producer].pop()
    workers = {k: ScriptedWorker(v, []) for k, v in scripts.items()}
    result = await graph.execute(plan, worker_adapter_factory=workers.__getitem__)
    assert result.sandbox["cleanup"] == "destroyed"
    record = result.sandbox["execution"][producer]
    assert len(record["requests"]) == len(workers[producer].observed) + (
        last_settlement == "rejected"
    ) + int(stream_fallback)
    if stream_fallback:
        assert record["requests"][0]["settlement"] == "written_off"
    assert all(
        req["settlement"] == "reported" for req in record["requests"][int(stream_fallback) : -1]
    )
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
    rejected = result.sandbox["execution"]["read"]["requests"][-1]
    admission = rejected["admission_rejection"]
    assert rejected["turn"] == 3 and "worker" not in admission
    assert admission["remaining_tokens"] == 1
    assert admission["estimated_tokens"] > admission["remaining_tokens"]
    assert admission["estimated_tokens"] == (
        admission["scaled_prompt_estimate"] + admission["completion_reserve"]
    )


def _finish(monkeypatch: pytest.MonkeyPatch, text: str, reason: str) -> None:
    chat = ScriptedWorker.chat

    async def respond(self, messages, options):
        response = await chat(self, messages, options)
        if response.content == [TextBlock(text=text)]:
            return response.model_copy(update={"stop_reason": map_stop_reason(reason)})
        return response

    monkeypatch.setattr(ScriptedWorker, "chat", respond)


@pytest.mark.parametrize("writer", [False, True])
@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("valid", [False, True])
@pytest.mark.parametrize("finish", ["stop", "length"])
async def test_only_complete_valid_replies_reach_consumers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    writer: bool,
    named: bool,
    valid: bool,
    finish: str,
) -> None:
    reply = _BODY if valid else _BODY[:-1]
    _finish(monkeypatch, reply, finish)
    result, workers, trace = await _run(tmp_path, reply, _BODY, writer=writer, named=named)
    producer, consumer = ("write", "final") if writer else ("read", "write")
    execution = result.execution
    record = result.sandbox["execution"][producer]
    ok = valid and finish == "stop"
    assert (execution.status == "succeeded") is ok
    assert bool(workers[consumer].observed) is ok
    assert execution.dependency_admission[producer]["admitted"]
    assert execution.dependency_admission[consumer]["admitted"] is ok
    assert len(workers[producer].observed) == 2 and not trace["attempted"]
    assert record["requests"][0]["stop_reason"] == "tool_use"
    assert record["requests"][-1]["stop_reason"] == map_stop_reason(finish)
    assert record["requests"][-1]["max_tokens"] == workers[producer].observed[-1][1].max_tokens
    assert execution.budget["reserved_tokens"] == 0
    actions = [a["tool"] for a in result.sandbox["actions"]]
    assert actions.count("file_write") == int(writer or ok)
    if ok:
        assert record["delivery_issue"] is None
        block = workers[consumer].observed[0][0][0].content[0]
        assert isinstance(block, TextBlock) and reply in block.text
    else:
        issue = "output_truncated" if finish == "length" else "invalid_json"
        assert execution.failure_code == "CONTEXT_INVALID"
        assert execution.nodes[consumer].reason_code == "BLOCKED_DEPENDENCY"
        assert execution.nodes[producer].published_ports == ()
        assert record["delivery_issue"] == execution.nodes[producer].delivery_issue == issue
        assert execution.failure_message and reply not in execution.failure_message


@pytest.mark.parametrize("required,raw_consumer", [(True, True), (False, False), (True, False)])
async def test_stopped_output_is_rejected_independently_of_repair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    required: bool,
    raw_consumer: bool,
) -> None:
    _finish(monkeypatch, _BODY, "length")
    result, workers, trace = await _run(
        tmp_path,
        _BODY,
        _BODY,
        named=True,
        enabled=False,
        required=required,
        raw_consumer=raw_consumer,
    )
    assert result.execution.nodes["read"].delivery_issue == "output_truncated"
    assert not trace or not trace["attempted"]
    assert not workers["write"].observed and not workers["final"].observed


@pytest.mark.parametrize(
    "private,issue", [("", "missing_port"), (',"private":8', "invalid_port_type")]
)
async def test_no_partial_publication_on_invalid_sibling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    private: str,
    issue: str,
) -> None:
    published = []
    append = RunScopedContextStore.append_exact

    def watch(self, block, *, producer_id):
        if block.block_id.startswith(("task-output:", "port-output:")):
            published.append(block.block_id)
        return append(self, block, producer_id=producer_id)

    monkeypatch.setattr(RunScopedContextStore, "append_exact", watch)
    reply = '{"ports":{"report":{"result":42}' + private + "}}"
    result, workers, _ = await _run(
        tmp_path,
        reply,
        _BODY,
        named=True,
        envelope=True,
        raw_consumer=True,
        bind_private=True,
    )
    assert result.execution.nodes["read"].delivery_issue == issue
    assert not published and not workers["write"].observed and not workers["final"].observed


@pytest.mark.parametrize("required", [False, True])
async def test_absent_port_is_distinct_from_malformed_data(tmp_path: Path, required: bool) -> None:
    result, workers, _ = await _run(
        tmp_path,
        '{"ports":{"private":"hidden"}}',
        _BODY,
        named=True,
        envelope=True,
        required=required,
        contract=ContextContract(required_fields=("result",)),
    )
    assert result.execution.failure_code == ("MISSING_REQUIRED_CONTEXT" if required else None)
    assert result.execution.nodes["read"].published_ports == ()
    assert bool(workers["write"].observed) is not required
    if not required:
        assert "hidden" not in str(workers["write"].observed[0][0])


@pytest.mark.parametrize("field,issue", [("result", None), ("other", "missing_field")])
async def test_check_bound_port_after_exact_correction(
    tmp_path: Path, field: str, issue: str | None
) -> None:
    payload = '{"ports":{"report":{"result":42},"private":"hidden data"}}'
    result, workers, trace = await _run(
        tmp_path,
        f"```json\n{payload}\n```",
        payload,
        named=True,
        envelope=True,
        contract=ContextContract(required_fields=(field,), max_bytes=len('{"result": 42}')),
    )
    assert trace["status"] == "corrected"
    assert result.execution.nodes["read"].delivery_issue == issue
    assert bool(workers["write"].observed) is (issue is None)
    assert len(workers["read"].observed) == 3
    prompt = workers["read"].observed[0][1].system_prompt
    assert prompt and f"required top-level keys [{field}]" in prompt
