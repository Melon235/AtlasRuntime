"""Phase 4 exercises the real local API and six Runtime compositions with offline adapters."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from anycode.types import LLMChatOptions, LLMMessage, LLMResponse, TextBlock, ToolUseBlock
from fastapi import FastAPI
from fastapi.testclient import TestClient

from atlasos.app.goal_sandbox import GoalSandboxOptions
from atlasos.app.main_driven import GoalRunOptions
from atlasos.app.web import create_app
from atlasos.app.workbench import PREFIX, Mode, TaskType, WorkbenchFixture, WorkbenchProfile
from atlasos.delegation.dynamic_context import DynamicContextOptions
from atlasos.planning import (
    ExecutionEdgeSpec,
    GraphOracleResult,
    PlanNodeSpec,
    RawPlanCandidate,
    RepoSnapshot,
    WorkspaceSeal,
)
from tests.helpers.fake_sandbox_provider import FakeSandboxProvider
from tests.helpers.graph_csv_oracle import verify_csv
from tests.helpers.planning_git import commit_files
from tests.helpers.stage_p import git_repo, sandbox_options
from tests.helpers.support_graph_coding_admission import GraphFakeSandboxProvider
from tests.helpers.support_graph_coding_oracle import _CODE, _FIXTURE, _TEST, _candidate
from tests.helpers.support_graph_coding_tools import ScriptedWorker, call
from tests.helpers.support_p2a_dynamic_context import DynamicRig, _dispatch, _tool_result
from tests.helpers.support_stage_m_main_driven import _task, _text


def _terminal(client: TestClient, run_id: str, timeout: float = 15) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = client.get(f"{PREFIX}/runs/{run_id}")
        result.raise_for_status()
        detail = result.json()
        if detail["state"]["run"]["status"] in {"completed", "failed", "cancelled", "interrupted"}:
            return detail
        time.sleep(0.03)
    pytest.fail(f"run {run_id} did not terminate")


def _submit(client: TestClient, **fields: object) -> dict:
    response = client.post(f"{PREFIX}/runs", json={"goal": "Update the pinned fixture", **fields})
    assert response.status_code == 202, response.text
    return response.json()


def _readonly_candidate() -> RawPlanCandidate:
    return RawPlanCandidate(
        nodes=(
            PlanNodeSpec(
                node_id="final",
                title="Finalize",
                objective="Summarize the goal",
                profile_alias="general_worker",
            ),
        ),
        final_node="final",
    )


def _graph_fixture(
    folder: Path, *, oracle: bool = True
) -> tuple[WorkbenchFixture, GraphFakeSandboxProvider]:
    repo = folder / "pinned"
    repo.mkdir()
    for path in (_CODE, _TEST):
        target = repo / path
        target.parent.mkdir(exist_ok=True)
        target.write_bytes((_FIXTURE / path).read_bytes())
    pin = commit_files(repo, _CODE, _TEST)
    provider = GraphFakeSandboxProvider(folder / "fake", shell="git-bash")

    async def score(seal: WorkspaceSeal) -> GraphOracleResult:
        return await verify_csv(seal, folder, (_FIXTURE / _TEST).read_bytes())

    fixture = WorkbenchFixture(
        RepoSnapshot.from_directory(
            repo, snapshot_id="csv", commit_sha=pin, tracked_files=(_CODE, _TEST)
        ),
        write_paths=(_CODE,),
        protected_paths=(_TEST,),
        sandbox=GoalSandboxOptions(
            provider="fake", require_real=False, provider_factory=lambda _: provider
        ),
        oracle=score if oracle else None,
        public_evidence=True,
    )
    return fixture, provider


def _factory(
    candidate: RawPlanCandidate, *, wrong_patch: bool = False, armed: threading.Event | None = None
) -> Callable[[str], ScriptedWorker]:
    original = (_FIXTURE / _CODE).read_text(encoding="utf-8")
    fixed = (
        original + "\n# This change passes the old tests.\n"
        if wrong_patch
        else (
            "import csv\nfrom io import StringIO\n\n"
            "def parse_csv(text):\n    return [row for row in csv.reader(StringIO(text)) if row]\n"
        )
    )
    replies = {
        "reader-a": [call("file_read", path=_CODE), TextBlock(text="Source inspected")],
        "reader-b": [call("file_read", path=_TEST), TextBlock(text="Public tests inspected")],
        "writer": [
            call("file_edit", path=_CODE, old_string=original, new_string=fixed),
            TextBlock(text="Patch produced"),
        ],
        "verifier": [call("file_read", path=_CODE), TextBlock(text="Patch inspected")],
        "final": [TextBlock(text="Summary")],
        "planner": [TextBlock(text=candidate.model_dump_json())],
    }

    class BlockedReader(ScriptedWorker):
        async def chat(self, messages: list[LLMMessage], options: LLMChatOptions) -> LLMResponse:
            assert armed is not None
            armed.set()
            await asyncio.Event().wait()
            raise AssertionError("blocked reader must be cancelled")

    def factory(key: str) -> ScriptedWorker:
        if key.startswith("reader") and armed is not None:
            return BlockedReader(replies[key], [])
        return ScriptedWorker(replies.get(key, [TextBlock(text="Observation")]), [])

    return factory


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))


@pytest.mark.parametrize(
    ("mode", "task_type"),
    [
        ("static_dag", "no_tools"),
        ("planned_dag", "no_tools"),
        ("static_dag", "coding"),
        ("planned_dag", "coding"),
        ("main_direct", "coding"),
        ("main_dynamic", "coding"),
    ],
)
def test_runtime_entries(tmp_path: Path, mode: Mode, task_type: TaskType) -> None:
    root = tmp_path / "registered-workspaces"
    root.mkdir()
    seed = root / "sample"
    (seed / "solution").mkdir(parents=True)
    (seed / "solution" / ".gitkeep").write_text("", encoding="utf-8")
    (seed / "README.txt").write_text("workspace", encoding="utf-8")
    candidate = _candidate() if task_type == "coding" else _readonly_candidate()
    adapter = _factory(candidate, wrong_patch=mode == "static_dag")
    app_args = {
        "runs_root": tmp_path / "runs",
        "provider": "deterministic",
        "sandbox_enabled": False,
        "workspace_roots": (root,),
    }
    request: dict[str, object] = {"mode": mode, "task_type": task_type, "profile_id": "test"}
    provider = None
    if mode.startswith("main_"):
        profile = WorkbenchProfile("test", mode, task_type, "Test Main", workspaces=("sample",))
        request["fixture_id"] = "sample"
    elif mode == "static_dag" and task_type == "no_tools":
        profile = WorkbenchProfile(
            "test", mode, task_type, "Test Workflow", adapter_factory=adapter
        )
    else:
        fixture, provider = _graph_fixture(tmp_path)
        profile = WorkbenchProfile(
            "test",
            mode,
            task_type,
            "Test Graph",
            fixture=fixture,
            adapter_factory=adapter,
            context_protocol="unified_v1",
        )
        request["fixture_id"] = "csv"
        if mode == "static_dag":
            request["graph"] = candidate.model_dump(mode="json")
    client = _client(create_app(**app_args, workbench_profiles=(profile,)))
    start = _submit(client, **request)
    final = _terminal(client, start["run_id"])
    state = final["state"]
    assert state["run"]["status"] == "completed", state
    replay = client.get(f"{PREFIX}/runs/{start['run_id']}/replay?limit=1").json()
    assert replay["through"] == final["cursor"]
    projected = replay["baseline"]["state"]
    while True:
        for event in replay["events"]:
            projected[event["event_type"].removesuffix(".updated")] = event["payload"]
        if replay["next_after"] is None:
            break
        replay = client.get(
            f"{PREFIX}/runs/{start['run_id']}/replay",
            params={
                "limit": 1,
                "through": replay["through"],
                "after": replay["next_after"],
            },
        ).json()
    assert projected == state

    result_url = f"{PREFIX}/runs/{start['run_id']}/result"
    delivery = client.get(result_url).json()
    assert delivery["recorded"] and delivery["answer"].strip()
    # A fresh server reads the same result without the worker or its live adapter.
    assert _client(create_app(**app_args)).get(result_url).json() == delivery
    files = [Path(path) for path in delivery["files"]]
    assert all(path.is_absolute() and path.is_file() for path in files)
    if task_type == "no_tools":
        assert not files
    if mode == "planned_dag":
        assert delivery["answer"] == "Summary"
    if mode.endswith("_dag") and task_type == "coding":
        assert {"workspace.patch", Path(_CODE).name} <= {p.name for p in files}
    if mode == "main_direct":
        assert any(p.name == "answer.txt" for p in files)
    assert _client(create_app(**app_args, read_only=True)).get(result_url).status_code == 403

    if mode == "main_direct":
        assert state["main"]["rounds"] is None and state["graph"] is None
    elif mode == "main_dynamic":
        assert state["main"]["rounds"] and state["graph"] is None
    else:
        assert all(node["state"] == "completed" for node in state["graph"]["nodes"])
    if mode == "planned_dag":
        assert state["plan"]["state"] == "frozen"
    if mode.endswith("_dag") and task_type == "coding":
        assert provider is not None and provider.destroy_count == 1
        assert state["sandbox"]["cleanup"] == "destroyed"
        assert state["evidence"]["tests"]["state"] == "passed"
        assert state["evidence"]["oracle"]["state"] == (
            "failed" if mode == "static_dag" else "passed"
        )
        artifact = client.get(f"{PREFIX}/runs/{start['run_id']}/artifacts/workspace-patch")
        assert artifact.status_code == 200, artifact.text
        assert "diff --git" in artifact.json()["text"]
        oracle = client.get(f"{PREFIX}/runs/{start['run_id']}/artifacts/oracle-summary")
        assert oracle.status_code == 200
        assert json.loads(oracle.json()["text"]) == state["evidence"]["oracle"]
        assert client.get(f"{PREFIX}/runs/{start['run_id']}/artifacts/private").status_code == 404


def test_designed_static_workflow_uses_submitted_dependencies(tmp_path: Path) -> None:
    fixture, _ = _graph_fixture(tmp_path)
    profile = WorkbenchProfile(
        "design",
        "static_dag",
        "no_tools",
        "Designed",
        custom_graph=True,
        fixture=fixture,
        adapter_factory=_factory(_readonly_candidate()),
        context_protocol="unified_v1",
    )
    client = _client(
        create_app(
            runs_root=tmp_path / "runs", sandbox_enabled=False, workbench_profiles=(profile,)
        )
    )
    body = {
        "mode": "static_dag",
        "task_type": "no_tools",
        "profile_id": "design",
        "fixture_id": "csv",
        "graph": {
            "nodes": [
                {
                    "node_id": key,
                    "title": key,
                    "objective": "Review this task",
                    "profile_alias": "general_worker",
                }
                for key in ("inspect", "verify", "final")
            ],
            "execution_edges": [
                {"source_node": key, "target_node": "final"} for key in ("inspect", "verify")
            ],
            "context_bindings": [
                {
                    "source_kind": "task_output",
                    "producer_node": key,
                    "consumer_node": "final",
                    "input_slot": "from_" + key,
                }
                for key in ("inspect", "verify")
            ],
            "final_node": "final",
        },
    }
    result = _terminal(client, _submit(client, **body)["run_id"])
    state = result["state"]
    assert state["run"]["status"] == "completed", state
    assert state["plan"]["origin"] == "host_candidate"
    assert [n["node_id"] for n in state["graph"]["nodes"] if n["is_final"]] == ["final"]
    assert len([e for e in state["graph"]["edges"] if e["kind"] == "binding"]) == 2
    assert not any(r["role"] == "planner" for r in state["observations"]["requests"])
    assert client.get(f"{PREFIX}/runs/{result['run_id']}/result").json()["answer"] == "Summary"
    denied = client.post(
        f"{PREFIX}/runs",
        json={
            "mode": "static_dag",
            "task_type": "no_tools",
            "goal": "Review",
            "profile_id": "design",
        },
    )
    assert denied.status_code == 422


def test_workbench_sse_origin_and_replay_boundaries(tmp_path: Path) -> None:
    app = create_app(runs_root=tmp_path, provider="deterministic", sandbox_enabled=False)
    client = _client(app)
    denied = client.post(f"{PREFIX}/runs", headers={"Origin": "https://elsewhere.invalid"}, json={})
    assert denied.status_code == 403
    assert TestClient(app).get(f"{PREFIX}/capabilities").status_code == 403
    outside = TestClient(app, base_url="http://localhost", client=("192.0.2.4", 50000))
    assert outside.get(f"{PREFIX}/capabilities").status_code == 403
    assert (
        client.post(
            f"{PREFIX}/runs",
            json={
                "mode": "static_dag",
                "task_type": "no_tools",
                "goal": "Inspect sample",
                "profile_id": "workflow",
                "frozen_plan": {},
            },
        ).status_code
        == 422
    )
    assert client.get("/api/health").json()["ok"] is True
    start = _submit(client, mode="static_dag", task_type="no_tools", profile_id="workflow")
    final = _terminal(client, start["run_id"])
    base = f"{PREFIX}/runs/{start['run_id']}"
    stream = client.get(
        base + "/stream?after=foreign:0", headers={"Last-Event-ID": start["cursor"]}
    )
    assert stream.status_code == 200
    frames = [
        json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")
    ]
    assert frames[0]["sequence"] == start["sequence"] + 1
    assert frames[-1]["event_id"] == final["cursor"]
    assert client.get(base + "/stream?after=foreign:0").status_code == 409
    assert client.post(base + "/cancel").status_code == 409
    assert client.get(f"{PREFIX}/runs").json()["items"][0]["run_id"] == start["run_id"]
    reader = _client(create_app(runs_root=tmp_path, read_only=True))
    assert reader.post(f"{PREFIX}/runs", json={}).status_code == 403
    assert reader.get(base + "/replay").status_code == 200


def test_graph_cancel_waits_for_runtime_cleanup(tmp_path: Path) -> None:
    fixture, provider = _graph_fixture(tmp_path, oracle=False)
    entered = threading.Event()
    candidate = _candidate()
    profile = WorkbenchProfile(
        "g",
        "static_dag",
        "coding",
        "Graph",
        fixture=fixture,
        adapter_factory=_factory(candidate, armed=entered),
        context_protocol="unified_v1",
    )
    client = _client(create_app(runs_root=tmp_path / "runs", workbench_profiles=(profile,)))
    start = _submit(
        client,
        mode="static_dag",
        task_type="coding",
        profile_id="g",
        fixture_id="csv",
        graph=candidate.model_dump(mode="json"),
    )
    assert entered.wait(10)
    response = client.post(f"{PREFIX}/runs/{start['run_id']}/cancel")
    assert response.status_code == 202
    assert response.json()["status"] == "requested"
    final = _terminal(client, start["run_id"])["state"]
    assert final["run"]["status"] == "cancelled"
    assert final["sandbox"]["cleanup"] == "destroyed"
    assert provider.destroy_count == 1
    assert final["graph"]["nodes"][-1]["state"] != "completed"
    assert final["evidence"]["patch_state"] == "not_produced"
    again = client.post(f"{PREFIX}/runs/{start['run_id']}/cancel")
    assert again.status_code == 202 and again.json() == response.json()


def test_planner_validation_never_issues_an_execution_graph(tmp_path: Path) -> None:
    fixture, sandbox = _graph_fixture(tmp_path, oracle=False)
    candidate = RawPlanCandidate(
        nodes=tuple(
            PlanNodeSpec(
                node_id=key,
                title=key,
                objective="Review",
                profile_alias="general_worker",
            )
            for key in ("first", "final")
        ),
        execution_edges=(
            ExecutionEdgeSpec(source_node="first", target_node="final"),
            ExecutionEdgeSpec(source_node="final", target_node="first"),
        ),
        final_node="final",
    )
    calls = []

    def planner(agent: str) -> ScriptedWorker:
        calls.append(agent)
        return ScriptedWorker([TextBlock(text=candidate.model_dump_json())], [])

    profile = WorkbenchProfile(
        "p",
        "planned_dag",
        "no_tools",
        "Planned",
        fixture=fixture,
        adapter_factory=planner,
        context_protocol="unified_v1",
    )
    client = _client(create_app(runs_root=tmp_path / "runs", workbench_profiles=(profile,)))
    start = _submit(
        client, mode="planned_dag", task_type="no_tools", profile_id="p", fixture_id="csv"
    )
    state = _terminal(client, start["run_id"])["state"]
    assert state["run"]["status"] == "failed"
    assert state["plan"]["state"] == "rejected"
    assert state["plan"]["diagnostics"][0]["code"] == "GRAPH_CYCLE"
    assert state["graph"] is None and calls == ["planner"] and sandbox.create_count == 0


def test_legacy_snapshot_preserves_unknowns_and_private_fields(tmp_path: Path) -> None:
    base = tmp_path / "app-abbccd123456"
    base.mkdir()
    (base / "run.json").write_text(
        json.dumps(
            {
                "run_id": base.name,
                "mode": "coding",
                "status": "COMPLETED",
                "updated_at": "2026-12-03T00:00:00+00:00",
                "created_at": "2026-12-03T00:00:00+00:00",
                "task": "private goal",
                "workspace": "/private/workspace",
            }
        ),
        encoding="utf-8",
    )
    client = _client(create_app(runs_root=tmp_path, read_only=True))
    replay = client.get(f"{PREFIX}/runs/{base.name}/replay")
    assert replay.status_code == 200
    value = replay.json()
    assert value["events"] == []
    snapshot = value["baseline"]
    assert snapshot["history_kind"] == "legacy_snapshot"
    assert snapshot["state"]["budget"] is None
    assert snapshot["state"]["run"]["legacy_mode"] == "coding"
    assert snapshot["state"]["run"]["mode"] is None
    assert "private" not in replay.text


def test_main_dynamic_uses_only_the_explicit_previous_handoff(tmp_path: Path) -> None:
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    source = git_repo(workspace_root / "sample")
    fake = FakeSandboxProvider(tmp_path / "fake")
    rig = DynamicRig()
    rig.child_scripts = {
        "MARK-ALPHA": [_text("private alpha evidence")],
        "MARK-BETA": [_text("private beta evidence")],
        "MARK-GAMMA": [_text("used the selected handoff")],
    }

    def next_round(messages: list[LLMMessage]) -> list[ToolUseBlock]:
        alpha = _tool_result(messages, "first-wave")["children"][0]
        return _dispatch(
            "second-wave",
            _task(
                "gamma",
                "Summarize the selected evidence",
                context_refs=[alpha["context"]["ref"]],
            ),
        )

    rig.main_script = [
        lambda _messages: _dispatch(
            "first-wave", _task("alpha", "Check arithmetic"), _task("beta", "Check formatting")
        ),
        next_round,
        _text("Main completed two waves"),
    ]

    def options(config: GoalRunOptions) -> GoalRunOptions:
        return replace(
            config,
            workspace_root=source,
            sandbox=sandbox_options(source, lambda _: fake),
            provider_factory=rig.build,
            dynamic_context=DynamicContextOptions(),
        )

    profile = WorkbenchProfile(
        "unified",
        "main_dynamic",
        "coding",
        "Unified Dynamic",
        workspaces=("sample",),
        main_options=options,
        context_protocol="unified_v1",
    )
    client = _client(
        create_app(
            runs_root=tmp_path / "runs",
            workspace_roots=(workspace_root,),
            workbench_profiles=(profile,),
        )
    )
    start = _submit(
        client, mode="main_dynamic", task_type="coding", profile_id="unified", fixture_id="sample"
    )
    state = _terminal(client, start["run_id"])["state"]
    assert state["run"]["status"] == "completed", state["run"]
    assert state["graph"] is None and state["context"]["protocol"] == "unified_v1"
    first, second = state["main"]["rounds"]
    alpha, beta = first["workers"]
    gamma = second["workers"][0]
    assert gamma["selected_ref_ids"] == alpha["handoff_ids"]
    assert gamma["selected_ref_ids"] != beta["handoff_ids"]
    assert "private alpha evidence" not in str(state)
    assert state["context"]["views"] and all(not item["refs"] for item in state["context"]["views"])
    assert fake.destroy_count == 1


def test_shared_project_runs_and_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atlasos.app import workbench
    from atlasos.app.workspace import run_git

    root = tmp_path / "projects"

    def application(*, read_only: bool = False, sandbox_enabled: bool = True) -> FastAPI:
        return create_app(
            runs_root=tmp_path / "runs",
            projects_root=root,
            read_only=read_only,
            sandbox_enabled=sandbox_enabled,
        )

    app = application()
    client = _client(app)
    name = "运费测试"
    endpoint = f"{PREFIX}/projects"
    response = client.post(endpoint, json={"name": name})
    assert response.status_code == 201, response.text
    key = response.json()["id"]
    assert client.post(endpoint, json={"name": name}).status_code == 409
    assert client.post(endpoint, json={"name": "../elsewhere"}).status_code == 422
    assert (
        _client(application(read_only=True)).post(endpoint, json={"name": "x"}).status_code == 403
    )
    assert (
        _client(application(sandbox_enabled=False)).post(endpoint, json={"name": "x"}).status_code
        == 403
    )
    assert _client(application()).get(f"{endpoint}/{key}").json()["write"] == ["main.py"]
    old_head = client.get(f"{endpoint}/{key}").json()["commit"]
    source = root / name
    for filename in (_CODE, _TEST):
        target = source / filename
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes((_FIXTURE / filename).read_bytes())
    assert run_git(source, "add", "--all").returncode == 0
    assert run_git(source, "commit", "--no-gpg-sign", "-m", "Add sample").returncode == 0
    head = client.get(f"{endpoint}/{key}").json()["commit"]
    catalogue = client.get(f"{PREFIX}/capabilities").json()["modes"]
    modes = {m["mode"] for m in catalogue if any(p["project_name"] == name for p in m["profiles"])}
    assert modes == {"static_dag", "planned_dag", "main_direct", "main_dynamic"}

    candidate = _candidate()
    graph_fake = GraphFakeSandboxProvider(tmp_path / "graph-fake", shell="git-bash")
    main_fake = FakeSandboxProvider(tmp_path / "main-fake")
    rig = DynamicRig()
    rig.main_script = [_text("Done")]

    def options(config: GoalRunOptions) -> GoalRunOptions:
        return replace(
            config,
            sandbox=sandbox_options(config.workspace_root, lambda _: main_fake),
            provider_factory=rig.build,
        )

    wb = app.state.workbench
    profile_for = wb._project_profile

    def profile(mode, key, name):
        return replace(
            profile_for(mode, key, name), adapter_factory=_factory(candidate), main_options=options
        )

    monkeypatch.setattr(wb, "_project_profile", profile)
    monkeypatch.setattr(
        workbench,
        "GoalSandboxOptions",
        lambda **_: GoalSandboxOptions(
            provider="fake", require_real=False, provider_factory=lambda _: graph_fake
        ),
    )
    ids = set()
    for mode in sorted(modes):
        body = {
            "mode": mode,
            "task_type": "coding",
            "profile_id": f"project:{mode}:{key}",
            "fixture_id": key,
            "project_commit": head,
        }
        if mode == "static_dag":
            body["graph"] = candidate.model_dump(mode="json")
        response = client.post(
            f"{PREFIX}/runs", json={**body, "goal": "Test", "project_commit": old_head}
        )
        assert response.status_code == 409
        run_id = _submit(client, **body)["run_id"]
        ids.add(run_id)
        state = _terminal(client, run_id, timeout=50)["state"]
        assert state["run"]["status"] == "completed", state["run"]
        assert (state["run"]["project_name"], state["run"]["project_commit"]) == (name, head)
        assert state["sandbox"]["cleanup"] == "destroyed"
        assert (source / _CODE).read_bytes() == (_FIXTURE / _CODE).read_bytes()
    assert len(ids) == 4
    assert graph_fake.destroy_count == main_fake.destroy_count == 2


@pytest.mark.parametrize(
    "payload",
    [
        "{",
        "[]",
        '{"run_id":"OTHER","answer":"private-other-run","files":[]}',
        '{"run_id":"RUN","answer":{"private":"not-text"},"files":[]}',
        '{"run_id":"RUN","answer":null,"files":[{"private":"not-path"}]}',
        '{"run_id":"RUN","files":[]}',
    ],
)
def test_corrupt_private_result_is_unavailable(tmp_path: Path, payload: str) -> None:
    from atlasos.app import workbench_projection as projection

    run_id = "wb-" + "a" * 24
    root = tmp_path / run_id
    root.mkdir()
    journal = projection.RunJournal(root)
    journal.append("run", {"run_id": run_id, "status": "completed", "mode": "static_dag"})
    target = root / "workbench-result.json"
    target.write_text(payload.replace("RUN", run_id), encoding="utf-8")
    client = _client(
        create_app(runs_root=tmp_path, provider="deterministic", sandbox_enabled=False)
    )
    response = client.get(f"{PREFIX}/runs/{run_id}/result")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "STORAGE_UNAVAILABLE"
    assert "private" not in response.text
    assert target.read_text(encoding="utf-8") == payload.replace("RUN", run_id)
