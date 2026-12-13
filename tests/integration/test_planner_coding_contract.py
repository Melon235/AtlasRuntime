"""Offline checks for the governed coding planner's first request and admission boundary."""

import json
from pathlib import Path

import pytest
from anycode.types import TextBlock

from atlasos.app.goal_sandbox import GoalSandboxOptions
from atlasos.budget import RunBudgetState
from atlasos.planning import (
    ExplorerPrincipal,
    GraphCodingRun,
    HostPolicySnapshot,
    PlanError,
    Planner,
    PlannerConfig,
    PlanRequest,
    RepositoryExplorer,
    RepoSnapshot,
    RepoSnapshotRef,
)
from tests.helpers.planning_git import commit_files
from tests.helpers.support_graph_coding_tools import ScriptedWorker, edge, node


def _reply() -> dict:
    return {
        "nodes": [
            node("reader", reads=("input",)).model_dump(mode="json"),
            node("writer", reads=("out",), writes=("out",)).model_dump(mode="json"),
            node("final").model_dump(mode="json"),
        ],
        "execution_edges": [
            edge("reader", "writer").model_dump(),
            edge("writer", "final").model_dump(),
        ],
        "context_bindings": [
            dict(
                consumer_node="writer",
                input_slot="summary",
                source_kind="task_output",
                producer_node="reader",
                expected_type="text",
            )
        ],
        "final_node": "final",
    }


@pytest.mark.parametrize("coding", [True, False])
async def test_only_coding_changes_the_billed_and_recorded_prompt(coding: bool) -> None:
    request = PlanRequest(
        run_id="test",
        user_goal="untrusted-goal",
        repo_snapshot=RepoSnapshotRef(snapshot_id="repo", commit_sha="a", manifest_digest="0" * 64),
    )

    async def propose(config: PlannerConfig):
        worker = ScriptedWorker([TextBlock(text=json.dumps(_reply()))], [])
        budget = RunBudgetState(limit_tokens=100_000)
        result = await Planner(adapter=worker, config=config).propose(
            request, {}, budget, governed_coding=coding
        )
        assert result.success and result.repair_count == 0
        assert budget.requests_completed == len(worker.observed) == 1
        messages, options = worker.observed[0]
        return result, messages, options.system_prompt or "", budget.as_dict()["samples"][0]

    old, previous, before, original = await propose(PlannerConfig(coding_contract_hint=False))
    new, messages, after, billed = await propose(PlannerConfig())
    assert (old.candidate, previous) == (new.candidate, messages)
    assert old.policy_projection_sha256 == new.policy_projection_sha256
    assert "untrusted-goal" not in after
    assert ("paths=[]" in after) == coding
    assert ("For task_output set producer_node" in after) == coding
    assert (old.attempts[0].request_sha256 != new.attempts[0].request_sha256) == coding
    assert (billed["estimated_tokens"] > original["estimated_tokens"]) == coding
    if not coding:
        assert before == after and original == billed


@pytest.mark.parametrize(
    "error",
    [
        None,
        "READ_ONLY_WITH_WRITE_PATHS",
        "GRAPH_PATH_DENIED",
        "FINAL_WORKSPACE_ACCESS_DENIED",
        "READ_PATH_DENIED",
        "SCHEMA_INVALID",
    ],
)
async def test_default_planned_coding_checks_the_original_first_proposal(
    tmp_path: Path, error: str | None
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    paths = ("input", "out")
    for name in paths:
        (repo / name).write_text(name)
    snapshot = RepoSnapshot.from_directory(
        repo, snapshot_id="repo", commit_sha=commit_files(repo, *paths), tracked_files=paths
    )
    graph = GraphCodingRun(
        PlanRequest(
            run_id="test",
            user_goal="Use the input to update the output",
            repo_snapshot=snapshot.to_ref(),
            host_policy_snapshot=HostPolicySnapshot(
                allowed_read_paths=paths, allowed_write_paths=("out",)
            ),
        ),
        explorer=RepositoryExplorer(
            snapshot=snapshot, principal=ExplorerPrincipal("host:test", "test", "repo")
        ),
        limit_tokens=100_000,
        sandbox=GoalSandboxOptions(),
        run_dir=tmp_path / "run",
    )
    proposal = _reply()
    reader, writer, final = (n["workspace_intent"] for n in proposal["nodes"])
    if error == "READ_ONLY_WITH_WRITE_PATHS":
        reader["paths"] = ["input"]
    elif error == "GRAPH_PATH_DENIED":
        writer["read_paths"] = []
    elif error == "FINAL_WORKSPACE_ACCESS_DENIED":
        final["read_paths"] = ["input"]
    elif error == "READ_PATH_DENIED":
        reader["read_paths"] = ["other"]
    elif error == "SCHEMA_INVALID":
        proposal["context_bindings"][0]["output_port"] = "unexpected"

    worker = ScriptedWorker([TextBlock(text=json.dumps(proposal))], [])
    if error:
        with pytest.raises(PlanError) as rejected:
            await graph.prepare_planned(planner_adapter=worker, model="offline")
        assert rejected.value.reason_code == error
    else:
        frozen = await graph.prepare_planned(planner_adapter=worker, model="offline")
        grants = {n.node_id: (n.read_paths, n.write_paths) for n in frozen.nodes}
        assert grants == {
            "reader": (("input",), ()),
            "writer": (("out",), ("out",)),
            "final": ((), ()),
        }
    assert len(worker.observed) == 1
    assert "paths=[]" in (worker.observed[0][1].system_prompt or "")
