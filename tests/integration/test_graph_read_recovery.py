"""Exercise read pagination through the graph's native tool and worker boundaries."""

from contextlib import nullcontext
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from anycode.sandbox import SandboxFileResult
from anycode.tools.file_read import FileReadInput
from anycode.types import TextBlock, ToolResultBlock, ToolUseBlock

from atlasos.app.goal_sandbox import GoalSandboxOptions
from atlasos.config import AtlasConfig, SandboxConfig
from atlasos.planning import (
    ExplorerPrincipal,
    GraphCodingRun,
    HostPolicySnapshot,
    PlanRequest,
    RawPlanCandidate,
    RepositoryExplorer,
    RepoSnapshot,
)
from atlasos.sandbox.tools import RecoveredFileRead, SandboxWorkspaceTools, _first_page
from tests.helpers.planning_git import commit_files
from tests.helpers.support_graph_coding_admission import GraphFakeSandboxProvider
from tests.helpers.support_graph_coding_tools import ScriptedWorker, call, edge, node


def _read(path: str, offset: int, limit: int = 2) -> ToolUseBlock:
    return call("file_read", path=path, offset=offset, limit=limit)


@pytest.mark.parametrize(
    ("reads", "enabled", "recoveries", "passed"),
    [
        ([_read("a", 1), _read("a", 3, 1)], True, 1, True),
        ([_read("a", 1), _read("a", 3)], False, 0, False),
        ([_read("a", 3)], True, 0, False),
        ([_read("a", 1), _read("b", 3)], True, 0, False),
        ([_read("a", 1), _read("a", 3), _read("a", 99)], True, 1, False),
        ([_read("a", 1), _read("a", 3, 0), _read("a", 4)], True, 0, False),
        ([_read("a", 1), _read("a", 2)], True, 0, True),
    ],
)
async def test_graph_read_restart(
    tmp_path: Path, reads: list[ToolUseBlock], enabled: bool, recoveries: int, passed: bool
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    paths = ("a", "b", "out")
    for name in paths:
        (repo / name).write_bytes(b"first\nsecond\n")
    snapshot = RepoSnapshot.from_directory(
        repo, snapshot_id="test", commit_sha=commit_files(repo, *paths), tracked_files=paths
    )
    explorer = RepositoryExplorer(
        snapshot=snapshot, principal=ExplorerPrincipal("host:test", "test", snapshot.snapshot_id)
    )
    explorer.list_files()
    provider = GraphFakeSandboxProvider(tmp_path / "fake", shell="git-bash")
    graph = GraphCodingRun(
        PlanRequest(
            run_id="test",
            user_goal="Read inputs and update out",
            repo_snapshot=snapshot.to_ref(),
            host_policy_snapshot=HostPolicySnapshot(
                allowed_read_paths=paths, allowed_write_paths=("out",)
            ),
        ),
        explorer=explorer,
        config=AtlasConfig(sandbox=SandboxConfig(graph_read_offset_recovery=enabled)),
        run_dir=tmp_path / "run",
        sandbox=GoalSandboxOptions(
            provider="fake", require_real=False, provider_factory=lambda _: provider
        ),
        limit_tokens=100_000,
    )
    plan = graph.prepare_static(
        RawPlanCandidate(
            nodes=(
                node("reader", reads=("a", "b")),
                node("writer", reads=("out",), writes=("out",)),
                node("final"),
            ),
            execution_edges=(edge("reader", "writer"), edge("writer", "final")),
            final_node="final",
        ),
        model="offline",
    )
    reader = ScriptedWorker(
        [r.model_copy(update={"id": f"r{i}"}) for i, r in enumerate(reads)]
        + [TextBlock(text="Read")],
        [],
    )
    workers = {
        "reader": reader,
        "writer": ScriptedWorker(
            [call("file_write", path="out", content="done"), TextBlock(text="Written")], []
        ),
        "final": ScriptedWorker([TextBlock(text="Complete")], []),
    }
    result = await graph.execute(plan, worker_adapter_factory=workers.__getitem__)
    actions = result.sandbox["actions"]
    assert sum(a.get("recovery") == "READ_OFFSET_RANGE" for a in actions) == recoveries
    assert sum(a["tool"] == "file_read" for a in actions) == len(reads)
    assert result.sandbox["cleanup"] == "destroyed"
    if passed:
        assert result.execution.status == "succeeded"
        assert result.seal and (result.seal.candidate_root / "out").read_bytes() == b"done"
        blocks = reader.observed[-1][0][-1].content
        assert isinstance(blocks, list) and isinstance(blocks[0], ToolResultBlock)
        if recoveries:
            assert "offset 3 is past EOF" in blocks[0].content
            assert blocks[0].content.endswith("lines 1–1 of 2.\n1\tfirst")
        else:
            assert blocks[0].content == "2\tsecond"
    else:
        assert result.execution.failure_code == "GRAPH_TOOL_FAILED"
        assert not workers["writer"].observed


def test_first_page_limits_are_in_lines_and_encoded_bytes() -> None:
    page = _first_page(["x"] * 70, 71, None)
    assert page and "lines 1–64 of 70" in page.data and page.data.endswith("64\tx")
    assert _first_page(["汉" * 1500], 2, 1) is None
    assert _first_page(["x"], 2, -1) is None


@pytest.mark.parametrize("mode", ["legacy", "corrected"])
async def test_restart_never_retries_io_or_skips_the_guard(mode: str) -> None:
    manager, provider = MagicMock(), MagicMock()
    manager.require_ready.return_value.workspace_root = "/workspace/project"
    manager.operation_gate.return_value = nullcontext()
    provider.read_file = AsyncMock(return_value=SandboxFileResult(ok=True, data=b"first\n"))
    tools = SandboxWorkspaceTools(manager, "test", provider, tool_error_mode=mode)
    args = FileReadInput(path="a", offset=2)
    context = MagicMock()
    # No graph policy is installed in ordinary sandbox usage.
    assert (await tools.file_read(args, context)).is_error
    provider.read_file.reset_mock()
    guard, claim = AsyncMock(return_value=False), MagicMock(return_value=True)
    tools.configure_governed_files(guard, claim_read_recovery=claim)
    assert (await tools.file_read(args, context)).is_error
    provider.read_file.assert_not_awaited()
    guard.return_value = True
    provider.read_file.return_value = SandboxFileResult(ok=False)
    assert (await tools.file_read(args, context)).is_error
    claim.assert_not_called()
    provider.read_file.reset_mock()
    provider.read_file.return_value = SandboxFileResult(ok=True, data=b"first\n")
    assert isinstance(await tools.file_read(args, context), RecoveredFileRead)
    provider.read_file.assert_awaited_once()
    claim.assert_called_once_with("a")
