"""Read-only product acceptance: real journal/SSE, offline adapters, evidence isolation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

import pytest
from anycode.types import LLMChatOptions, LLMMessage, TextBlock

from atlasos.app import observability as obs
from atlasos.app import workbench_projection as p
from atlasos.app.web import create_app
from atlasos.app.workbench import WorkbenchProfile
from atlasos.planning.planner import _supports_response_format
from tests.helpers.support_graph_coding_tools import ScriptedWorker
from tests.integration.test_workbench_v1 import (
    _client,
    _factory,
    _graph_fixture,
    _readonly_candidate,
    _submit,
    _terminal,
)


def test_curated_cases_have_exact_relationships_and_no_raw_payloads(tmp_path: Path) -> None:
    client = _client(create_app(runs_root=tmp_path, read_only=True))
    catalog = client.get("/api/workbench/v1/observe/runs").json()["items"]
    assert len(catalog) == 11
    cases = {
        row["id"]: client.get("/api/workbench/v1/observe/runs/" + row["id"]).json()
        for row in catalog
    }
    assert {row["mode"] for row in cases.values()} == {
        "static_dag",
        "planned_dag",
        "main_direct",
        "main_dynamic",
    }
    old, new = cases["replay-phase6-075"], cases["replay-wp0-075"]
    assert old["run_id"] != new["run_id"] and old["execution"] != new["execution"]
    assert old["verification"]["oracle"] == "failed"
    assert new["verification"]["oracle"] == "passed"
    for case in cases.values():
        ids = {n["node_id"] for n in case["nodes"]}
        assert all(r["node_id"] in ids for r in case["requests"])
        assert all(c["consumer"] in ids and c["scope"] == case["run_id"] for c in case["context"])
        assert all(set(c["stages"]) == set(obs.STAGES) for c in case["context"])
        assert case["source_kind"] == "historical_replay"
        assert len(case["sources"][0]["sha256"]) == 64
    public = [c for c in new["context"] if c["kind"] == "fixed_evidence"]
    assert len(public) == 2 and all(
        c["body"] and all(s["state"] == "yes" for s in c["stages"].values()) for c in public
    )
    assert all(
        c["stages"]["sdk_delivered"]["state"] == "yes"
        for c in old["context"]
        if c["kind"] == "predecessor"
    )
    bad = cases["replay-wp0-078"]
    assert bad["verification"]["oracle"] == "failed"
    assert all(
        c["stages"]["sdk_delivered"]["state"] == "yes"
        for c in bad["context"]
        if c["kind"] == "fixed_evidence"
    )
    direct = cases["replay-v1-004"]
    assert [n["role"] for n in direct["nodes"]] == ["main"]
    dynamic = cases["replay-v1-018"]
    assert [len(w["workers"]) for w in dynamic["rounds"]] == [2, 1]
    assert dynamic["rounds"][0]["actual_overlap"] is True
    assert cases["replay-v2-003"]["rounds"] == []
    rejected = cases["replay-v1-007"]
    assert all(not n["started"] for n in rejected["nodes"] if n["role"] == "worker")
    assert len(rejected["requests"]) == 1 and rejected["context"] == []
    stopped = cases["replay-v2-008"]
    assert len(stopped["denials"]) == 2 and stopped["batch_status"] == "STOPPED"
    assert any(n["state"] == "blocked_dependency" for n in stopped["nodes"])
    raw = json.dumps(cases)
    for forbidden in (
        "transport_payload",
        "transport_messages",
        "Authorization",
        "api_key",
        "C:/Users",
        "D:/Work",
        "expected_answer",
    ):
        assert forbidden not in raw


@pytest.mark.parametrize(
    "suffix",
    [
        "replay-v1-048/nodes/rollout-decision",
        "replay-wp0-075/nodes/repair",
        "replay-wp0-075/nodes/../../secret",
        "replay-unknown",
        "C:%5CWindows",
        "%2e%2e%2fsecret",
        "replay-wp0-075/nodes/rollout-decision/body/private",
    ],
)
def test_no_path_or_cross_run_node_lookup(tmp_path: Path, suffix: str) -> None:
    client = _client(create_app(runs_root=tmp_path, read_only=True))
    assert client.get("/api/workbench/v1/observe/runs/" + suffix).status_code in {400, 404, 422}


def test_origin_and_read_only_boundaries(tmp_path: Path) -> None:
    client = _client(create_app(runs_root=tmp_path, read_only=True))
    root = "/api/workbench/v1/observe"
    assert client.get(root + "/runs", headers={"Origin": "https://evil.invalid"}).status_code == 403
    assert client.get(root + "/runs", headers={"Host": "evil.invalid"}).status_code == 403
    assert client.post(root + "/runs", json={}).status_code == 405
    assert client.get("/api/replay/cases").status_code == 200
    assert client.get("/workbench").status_code == 200
    guide = client.get(root + "/guide").json()
    assert len(guide["modes"]) == 4
    for mode in guide["modes"]:
        assert client.get(root + "/runs/" + mode["example"]).status_code == 200
    assert "Tokens" not in client.get("/workbench").text


def test_missing_or_corrupt_catalog_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "broken.json"
    monkeypatch.setattr(obs, "DATA", path)
    client = _client(create_app(runs_root=tmp_path / "runs", read_only=True))
    assert client.get("/api/workbench/v1/observe/runs").status_code == 503
    path.write_text("{broken", encoding="utf-8")
    assert client.get("/api/workbench/v1/observe/runs").status_code == 503


def test_context_grant_is_not_inferred_and_scope_is_exact() -> None:
    ref = {"block_id": "public", "version": 1, "digest": "a" * 64, "scope": {"run_id": "run-a"}}
    other = {**ref, "scope": {"run_id": "run-b"}}
    view = p.context_view(
        "node",
        "agent",
        {
            "requested_refs": [ref],
            "resolved_refs": [ref],
            "rendered_refs": [ref],
            "granted_refs": [other],
        },
        None,
        allow_refs=True,
    )
    assert view is not None and view["refs"][0]["grant"]["outcome"] == "unknown"
    result = obs._live_context(view, "run-a")
    assert result[0]["stages"]["resolved"]["state"] == "yes"
    assert result[0]["stages"]["granted"]["state"] == "unknown"
    assert result[0]["stages"]["sdk_delivered"]["state"] == "unknown"
    assert obs._live_context(view, "run-b") == []
    private = p.context_view(
        "node", "agent", {"requested_refs": [ref], "resolved_refs": [ref]}, None, allow_refs=False
    )
    assert private is not None and private["refs"] == []


@pytest.mark.asyncio
async def test_observer_preserves_adapter_contract_and_no_message_publication(
    tmp_path: Path,
) -> None:
    inner = ScriptedWorker([TextBlock(text="answer")], [])
    journal = p.RunJournal(tmp_path / "wb-observed")
    journal.run_dir.mkdir(exist_ok=True)
    journal.append("run", p.summary("wb-observed", status="running"))
    requests = obs.WorkbenchRequests(journal, "offline", synthetic=True)
    wrapped = obs.observe_adapter(inner, requests, "worker")
    assert _supports_response_format(wrapped) == _supports_response_format(inner)
    message = LLMMessage(role="user", content=[TextBlock(text="private prompt api_key SECRET")])
    await wrapped.chat([message], LLMChatOptions(model="offline"))
    state = journal.detail()["state"]
    assert state["observations"]["source_kind"] == "offline_substitute"
    assert len(state["observations"]["requests"]) == 1
    assert "SECRET" not in json.dumps(state)
    assert state["observations"]["requests"][0]["sdk_body"] == "not_captured"


@pytest.mark.parametrize("mode", ["static_dag", "planned_dag"])
def test_real_workbench_journal_sse_and_context_with_offline_adapters(
    tmp_path: Path, mode: Literal["static_dag", "planned_dag"]
) -> None:
    fixture, _ = _graph_fixture(tmp_path)
    profile = WorkbenchProfile(
        "test",
        mode,
        "no_tools",
        "Offline product acceptance",
        fixture=fixture,
        adapter_factory=_factory(_readonly_candidate()),
        context_protocol="unified_v1",
    )
    client = _client(
        create_app(
            runs_root=tmp_path / "runs",
            provider="deterministic",
            sandbox_enabled=False,
            workbench_profiles=(profile,),
        )
    )
    args = {"mode": mode, "task_type": "no_tools", "profile_id": "test"}
    if mode == "planned_dag":
        args["fixture_id"] = "csv"
    start = _submit(client, **args)
    final = _terminal(client, start["run_id"])
    assert final["state"]["run"]["status"] == "completed"
    projected = client.get("/api/workbench/v1/observe/runs/" + start["run_id"]).json()
    assert projected["source_kind"] == "offline_substitute"
    assert projected["requests"]
    assert all(r["evidence_type"] == "adapter_observation" for r in projected["requests"])
    replay = client.get(f"/api/workbench/v1/runs/{start['run_id']}/replay?limit=200").json()
    events = replay["events"]
    assert any(e["event_type"] == "observations.updated" for e in events)
    assert any(e["event_type"] == "graph.updated" for e in events)
    assert any(e["event_type"] == "context.updated" for e in events)
    for node in projected["nodes"]:
        detail = client.get(
            f"/api/workbench/v1/observe/runs/{start['run_id']}/nodes/{node['node_id']}"
        )
        assert detail.status_code == 200
        assert all(c["consumer"] == node["node_id"] for c in detail.json()["context"])
    sse = client.get(
        f"/api/workbench/v1/runs/{start['run_id']}/stream", params={"after": start["cursor"]}
    )
    assert "event: workbench" in sse.text and "observations.updated" in sse.text
    assert "SECRET" not in sse.text


def test_request_metadata_allowlist() -> None:
    raw = {
        "request_id": "r",
        "agent": "main",
        "usage_reported": False,
        "usage": {"prompt_tokens": 0},
        "transport": {"Authorization": "SECRET"},
        "message": "SECRET",
        "request_metadata": {"messages": ["SECRET"]},
    }
    out = obs.request_view(raw)
    assert "SECRET" not in str(out)
    assert out["input_tokens"] is None
    assert out["sdk_body"] == "not_captured"
    assert (
        obs.reported_usage({"input_tokens": 4, "cache_read_input_tokens": 6})["input_tokens"] == 10
    )
    assert obs.reported_usage({"prompt_tokens": 10, "cache_hit_tokens": 6})["input_tokens"] == 10
    assert obs.reported_usage({"input_tokens": 4})["input_tokens"] is None


def test_unattributed_request_cannot_prove_node_or_planner_started() -> None:
    data = obs.project_run(
        {
            "run_id": "run-missing-identity",
            "state": {
                "run": {"mode": "planned_dag"},
                "graph": {"nodes": [{"node_id": "planned-only"}]},
                "plan": {"origin": "planner"},
                "observations": {"requests": [{"request_id": "r1", "node_id": None}]},
            },
        }
    )
    assert data["requests"][0]["node_id"] is None
    assert all(node["started"] is None for node in data["nodes"])
    assert data["request_count"] == 1


def test_normal_dynamic_has_real_children_and_preserves_private_history(tmp_path: Path) -> None:
    workspace = tmp_path / "workspaces" / "sample"
    (workspace / "solution").mkdir(parents=True)
    (workspace / "solution" / ".gitkeep").write_text("", encoding="utf-8")
    (workspace / "README.txt").write_text("offline workspace", encoding="utf-8")
    client = _client(
        create_app(
            runs_root=tmp_path / "runs",
            provider="deterministic",
            sandbox_enabled=False,
            workspace_roots=(workspace.parent,),
        )
    )
    start = _submit(
        client, mode="main_dynamic", task_type="coding", profile_id="dynamic", fixture_id="sample"
    )
    final = _terminal(client, start["run_id"])
    assert final["state"]["run"]["status"] == "completed"
    data = client.get("/api/workbench/v1/observe/runs/" + start["run_id"]).json()
    assert data["source_kind"] == "offline_substitute"
    assert data["rounds"] and any(n["role"] == "worker" for n in data["nodes"])
    assert data["requests"] and any(r["role"] == "main" for r in data["requests"])
    assert "messages" not in data and "tool_arguments" not in json.dumps(data)
    replay = client.get(f"/api/workbench/v1/runs/{start['run_id']}/replay?limit=200").json()
    assert any(
        e["event_type"] == "main.updated" and e["payload"].get("rounds") for e in replay["events"]
    )


@pytest.mark.asyncio
async def test_structured_adapter_keeps_identical_messages_options_and_schema() -> None:
    received = []

    class Structured(ScriptedWorker):
        async def chat(self, messages, options, *, response_format=None):
            received.append((messages, options, response_format))
            return await super().chat(messages, options)

    inner = Structured([TextBlock(text="{}")], [])
    from atlasos.metrics.requests import RequestJournal

    wrapped = obs.observe_adapter(
        inner, RequestJournal(run_id="r", provider="offline", requested_model="offline"), "planner"
    )
    messages = [LLMMessage(role="user", content=[TextBlock(text="exact input")])]
    options = LLMChatOptions(model="offline")
    schema = {"type": "json_object"}
    assert _supports_response_format(wrapped)
    await wrapped.chat(messages, options, response_format=schema)
    assert received[0][0] is messages and received[0][1] is options and received[0][2] is schema
