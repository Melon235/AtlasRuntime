"""Native coding turns, transport fallback and bounded final delivery."""

from pathlib import Path

import pytest
from anycode.types import TextBlock, ToolUseBlock
from pydantic import ValidationError

from atlasos.budget import RunBudgetState
from atlasos.config import SchedulerConfig
from tests.helpers.support_graph_coding_tools import ScriptedWorker, call
from tests.integration.test_graph_json_handoff import _BODY, _FENCE, _finish, _run


def _reads(count: int) -> list[TextBlock | ToolUseBlock]:
    return [
        call("file_read", path="out", offset=1, limit=i + 1).model_copy(update={"id": f"read_{i}"})
        for i in range(count)
    ]


def _write_after(count: int) -> list[TextBlock | ToolUseBlock]:
    return [*_reads(count), call("file_write", path="out", content="once")]


@pytest.mark.parametrize("value", [True, "12", 3, 21])
def test_turn_limit_is_strict_and_bounded(value) -> None:
    with pytest.raises(ValidationError):
        SchedulerConfig(graph_coding_max_turns=value)


@pytest.mark.parametrize("legacy", [False, True])
async def test_eighth_turn_write_gets_a_handoff_only_with_room_left(tmp_path: Path, legacy: bool):
    config = (
        SchedulerConfig(graph_coding_max_turns=8, graph_turn_closeout=False) if legacy else None
    )
    result, workers, _ = await _run(
        tmp_path,
        _BODY,
        _BODY,
        writer=True,
        scheduler=config,
        writer_script=[*_write_after(7), TextBlock(text=_BODY)],
    )
    evidence = result.sandbox["execution"]
    assert evidence["read"]["worker_execution"]["max_turns"] == 6
    assert not evidence["read"]["worker_execution"]["closeout_enabled"]
    worker = evidence["write"]["worker_execution"]
    assert worker["max_turns"] == (8 if legacy else 12)
    assert worker["turns_used"] == (8 if legacy else 9)
    assert worker["phase"] == "normal"
    assert worker["stop_reason"] == ("max_turns" if legacy else "success")
    assert result.execution.nodes["write"].worker_stop_reason == worker["stop_reason"]
    assert result.execution.failure_code == ("TASK_EXECUTION_FAILED" if legacy else None)
    assert len(workers["final"].observed) == (0 if legacy else 1)
    assert sum(a["tool"] == "file_write" for a in result.sandbox["actions"]) == 1


async def test_last_turn_removes_tools_only_after_checked_write(tmp_path: Path):
    result, workers, _ = await _run(
        tmp_path,
        _BODY,
        _BODY,
        writer=True,
        writer_script=[*_write_after(10), TextBlock(text=_BODY)],
    )
    assert result.execution.status == "succeeded"
    requests = result.sandbox["execution"]["write"]["requests"]
    assert [req["turn"] for req in requests] == list(range(1, 13))
    assert [req["turn_phase"] for req in requests] == ["normal"] * 9 + [
        "remind",
        "finish_tools",
        "text_only",
    ]
    assert all(req["tool_names"] for req in requests[:-1]) and requests[-1]["tool_names"] == []
    observed = workers["write"].observed
    assert "3 turns left" in str(observed[-3][0][-1].content)
    assert "last opportunity" in str(observed[-2][0][-1].content)
    assert "Final turn" in str(observed[-1][0][-1].content)
    assert all(options.tools for _, options in observed[:-1])
    assert observed[-1][1].tools is None
    assert len(workers["final"].observed) == 1
    assert result.seal and (result.seal.candidate_root / "out").read_bytes() == b"once"


@pytest.mark.parametrize("case", ["tool_blocked", "incomplete", "length", "work_pending"])
async def test_final_turn_cannot_replay_or_publish_partial_work(
    tmp_path: Path, case: str, monkeypatch: pytest.MonkeyPatch
):
    script = _write_after(10)
    if case == "work_pending":
        script = _reads(11)
    elif case == "tool_blocked":
        script.append(call("file_write", path="out", content="twice"))
    elif case == "length":
        _finish(monkeypatch, _BODY, "length")
        script.append(TextBlock(text=_BODY))
    else:
        script.append(TextBlock(text="ATLAS_INCOMPLETE"))
    result, workers, _ = await _run(tmp_path, _BODY, _BODY, writer=True, writer_script=script)
    assert result.execution.status == "failed" and not workers["final"].observed
    worker = result.sandbox["execution"]["write"]["worker_execution"]
    assert worker["closeout_issue"] == ("incomplete" if case == "length" else case)
    writes = [a for a in result.sandbox["actions"] if a["tool"] == "file_write"]
    if case == "work_pending":
        assert result.execution.failure_code == "GRAPH_WRITE_MISSING"
        assert len(workers["write"].observed) == 11 and not writes
    else:
        assert len(writes) == 1
        assert result.seal and (result.seal.candidate_root / "out").read_bytes() == b"once"


async def test_closeout_cannot_bypass_a_failed_read_after_writing(tmp_path: Path):
    # The first out-of-range read is recoverable once. The second is unresolved.
    script = _write_after(1)
    for offset in (9999, 9998):
        script.append(
            call("file_read", path="out", offset=offset, limit=1).model_copy(
                update={"id": f"bad_{offset}"}
            )
        )
    result, workers, _ = await _run(
        tmp_path,
        _BODY,
        _BODY,
        writer=True,
        scheduler=SchedulerConfig(graph_coding_max_turns=5),
        writer_script=script,
    )
    assert result.execution.failure_code == "GRAPH_TOOL_FAILED"
    assert len(workers["write"].observed) == 4 and not workers["final"].observed
    worker = result.sandbox["execution"]["write"]["worker_execution"]
    assert worker["closeout_issue"] == "work_pending"


async def test_text_only_request_still_needs_shared_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    admit = RunBudgetState.admit

    async def limited(state: RunBudgetState, **kwargs):
        if state.requests_started == 5:
            state.limit_tokens = state.used_tokens + 1
        return await admit(state, **kwargs)

    monkeypatch.setattr(RunBudgetState, "admit", limited)
    result, workers, _ = await _run(
        tmp_path,
        _BODY,
        _BODY,
        writer=True,
        last_settlement="rejected",
        scheduler=SchedulerConfig(graph_coding_max_turns=4),
        writer_script=_write_after(2),
    )
    assert result.execution.failure_code == "BUDGET_EXHAUSTED" and not workers["final"].observed
    last = result.sandbox["execution"]["write"]["requests"][-1]
    assert (
        last["turn_phase"] == "text_only" and last["admission_rejection"]["remaining_tokens"] == 1
    )
    assert result.execution.budget["reserved_tokens"] == 0
    assert sum(a["tool"] == "file_write" for a in result.sandbox["actions"]) == 1


async def test_last_turn_can_finish_one_exact_json_correction(tmp_path: Path):
    result, workers, trace = await _run(
        tmp_path,
        _FENCE,
        _BODY,
        writer=True,
        scheduler=SchedulerConfig(graph_coding_max_turns=5),
        writer_script=[*_write_after(2), TextBlock(text=_FENCE), TextBlock(text=_BODY)],
    )
    assert result.execution.status == "succeeded" and trace["status"] == "corrected"
    messages, options = workers["write"].observed[-1]
    assert "exact JSON" in str(messages[-1].content) and options.tools is None
    assert len(workers["write"].observed) == 5


async def test_stream_fallback_is_a_second_reservation_in_the_same_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    stream = ScriptedWorker.stream

    async def startup(self, messages, options):
        if getattr(self.script[0], "name", None) == "file_write":
            raise RuntimeError("stream startup failed")
        async for event in stream(self, messages, options):
            yield event

    monkeypatch.setattr(ScriptedWorker, "stream", startup)
    result, _, _ = await _run(tmp_path, _BODY, _BODY, writer=True, stream_fallback=True)
    worker = result.sandbox["execution"]["write"]
    assert result.execution.status == "succeeded"
    assert worker["worker_execution"]["turns_used"] == 2
    assert [(r["transport"], r["turn"]) for r in worker["requests"]] == [
        ("stream", 1),
        ("chat", 1),
        ("stream", 2),
    ]
    assert result.execution.budget["requests_written_off"] == 1
