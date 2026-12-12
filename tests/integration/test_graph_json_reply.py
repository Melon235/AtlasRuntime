"""The frozen producer prompt must agree with the host's strict JSON check."""

from pathlib import Path

import pytest
from anycode.types import TextBlock

from atlasos.app.goal_sandbox import GoalSandboxOptions
from atlasos.config import AtlasConfig, ContextConfig
from atlasos.planning import (
    ContextBindingSpec,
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


def _proposal(ports: tuple[str, ...], *, whole: bool, as_json: bool) -> RawPlanCandidate:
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
