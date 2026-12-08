"""WP2 actual local MCP + existing M3/M4/M6 + Workbench, without a real Provider."""

from __future__ import annotations

import ctypes
import json
import sqlite3
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlasos.app.tool_governance import stores
from atlasos.app.web import create_app
from atlasos.tools.mcp_governance import MCPToolGrant

PREFIX = "/api/workbench/v1"


def client_at(root: Path, **kwargs):
    app = create_app(
        runs_root=root, provider="deterministic", sandbox_enabled=False, local_mcp=True, **kwargs
    )
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 123)), app


def start(client, scenario="write"):
    response = client.post(
        PREFIX + "/runs",
        json={
            "goal": "local MCP test",
            "mode": "main_direct",
            "task_type": "mcp",
            "profile_id": "local-tools",
            "scenario": scenario,
            "value": "demo",
        },
    )
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def wait(client, run, states=("completed", "failed", "cancelled", "waiting_approval")):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        response = client.get(PREFIX + "/runs/" + run)
        assert response.status_code == 200, response.text
        data = response.json()
        if data["state"]["run"]["status"] in states:
            return data
        time.sleep(0.05)
    pytest.fail("MCP run did not reach requested state: " + str(data))


def decide(client, run, detail, decision="APPROVED"):
    challenge = detail["state"]["governance"]["approvals"][0]
    return client.post(
        f"{PREFIX}/runs/{run}/approvals/{challenge['approval_id']}",
        json={"decision": decision, "expected_version": challenge["version"]},
    )


def assert_process_closed(state: Path):
    """Read-only Windows process handle check; never signal/kill a process to test liveness."""
    import sys

    pid = json.loads((state / "server-pid.json").read_text())["pid"]
    if sys.platform == "win32":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            assert ctypes.get_last_error() == 87
            return
        code = ctypes.c_ulong()
        try:
            assert kernel.GetExitCodeProcess(handle, ctypes.byref(code))
            assert code.value != 259, "owned MCP server is still active"
        finally:
            kernel.CloseHandle(handle)
    else:
        import os

        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


@pytest.mark.parametrize("decision", ["APPROVED", "REJECTED"])
def test_real_mcp_write_waits_then_exactly_once_or_never(tmp_path: Path, decision: str):
    client, app = client_at(tmp_path)
    run = start(client)
    held = wait(client, run)
    assert held["state"]["run"]["status"] == "waiting_approval", held
    challenge = held["state"]["governance"]["approvals"][0]
    assert challenge["review"]["value"] == "demo"
    assert challenge["review"]["action_digest"] == challenge["action_digest"]
    state = tmp_path / run / "local-mcp-state"
    assert not (state / "writes.jsonl").exists()
    assert not any(e["kind"] == "mcp_dispatch" for e in held["state"]["governance"]["events"])
    assert_process_closed(state)
    response = decide(client, run, held, decision)
    assert response.status_code == 200, response.text
    final = wait(client, run, ("completed", "failed", "cancelled"))
    assert final["state"]["run"]["status"] == (
        "completed" if decision == "APPROVED" else "failed"
    ), final
    assert decide(client, run, held, decision).status_code == 200
    delivery = client.get(f"{PREFIX}/runs/{run}/result").json()
    assert delivery["files"] == ([str(state / "note.json")] if decision == "APPROVED" else [])
    if decision == "APPROVED":
        assert len((state / "writes.jsonl").read_text().splitlines()) == 1
        assert (
            json.loads((state / "note.json").read_text())["value"] == challenge["review"]["value"]
        )
        assert final["state"]["actions"]["records"][0]["state"] == "COMPLETED"
    else:
        assert not (state / "writes.jsonl").exists()
    assert run not in app.state.workbench.pending_mcp
    events = final["state"]["governance"]["events"]
    assert sum(e["kind"] == "mcp_dispatch" for e in events) == (decision == "APPROVED")
    assert events[-1]["kind"] == "mcp_closed"
    assert_process_closed(state)
    sse = client.get(f"{PREFIX}/runs/{run}/stream", params={"after": held["cursor"]}).text
    assert "governance.updated" in sse
    projected = client.get(f"{PREFIX}/observe/runs/{run}").json()
    assert projected["source_kind"] == "offline_substitute"
    assert len(projected["nodes"]) == 1 and projected["nodes"][0]["role"] == "main"


@pytest.mark.parametrize(
    "scenario,expected", [("read", "completed"), ("denied", "failed"), ("error", "failed")]
)
def test_mcp_read_deny_error(tmp_path: Path, scenario: str, expected: str):
    client, _ = client_at(tmp_path)
    run = start(client, scenario)
    final = wait(client, run)
    assert final["state"]["run"]["status"] == expected, final
    view = final["state"]["governance"]
    assert len(view["tools"]) == 5
    assert not (tmp_path / run / "local-mcp-state/DENIED-DISPATCH").exists()
    if scenario == "denied":
        assert not any(e["kind"] == "mcp_dispatch" for e in view["events"])
        assert not view["approvals"]
    if scenario == "error":
        assert final["state"]["actions"]["records"][0]["state"] == "UNCERTAIN"
    raw = json.dumps(final)
    for forbidden in ("Authorization", "api_key", "C:/Users", "D:/Work", "command", "--state"):
        assert forbidden not in raw


def test_readonly_origin_and_arbitrary_config_refused(tmp_path: Path):
    client, _ = client_at(tmp_path, read_only=True)
    assert client.post(PREFIX + "/runs", json={}).status_code == 403
    assert (
        client.post(
            PREFIX + "/runs/wb-" + "a" * 24 + "/approvals/x",
            json={"decision": "APPROVED", "expected_version": 0},
        ).status_code
        == 403
    )
    assert (
        client.get(PREFIX + "/mcp", headers={"Origin": "https://untrusted.invalid"}).status_code
        == 403
    )
    client, _ = client_at(tmp_path / "other")
    assert (
        client.post(
            PREFIX + "/runs",
            json={
                "goal": "x",
                "mode": "main_direct",
                "task_type": "mcp",
                "profile_id": "local-tools",
                "command": "arbitrary shell",
            },
        ).status_code
        == 422
    )


def test_cross_run_and_cancelled_approval_cannot_dispatch(tmp_path: Path):
    client, _ = client_at(tmp_path)
    run = start(client)
    held = wait(client, run)
    approval = held["state"]["governance"]["approvals"][0]
    assert (
        client.post(
            PREFIX + "/runs/wb-" + "b" * 24 + "/approvals/" + approval["approval_id"],
            json={"decision": "APPROVED", "expected_version": 0},
        ).status_code
        == 404
    )
    response = client.post(f"{PREFIX}/runs/{run}/cancel")
    assert response.status_code == 202, response.text
    assert decide(client, run, held).status_code == 409
    assert not (tmp_path / run / "local-mcp-state/writes.jsonl").exists()


@pytest.mark.parametrize("change", ["arguments", "server", "permission", "expired"])
def test_stale_binding_or_expiry_never_dispatches(tmp_path: Path, change: str):
    client, app = client_at(tmp_path)
    run = start(client)
    held = wait(client, run)
    wb = app.state.workbench
    old = wb.profiles["local-tools"]
    host = old.mcp_host
    if change == "arguments":
        with sqlite3.connect(tmp_path / "suspension.db") as db:
            identity, payload = db.execute(
                "SELECT suspension_id,payload FROM execution_suspensions"
            ).fetchone()
            record = json.loads(payload)
            record["pending_invocations"][0]["canonical_input"] = {"value": "changed"}
            db.execute(
                "UPDATE execution_suspensions SET payload=? WHERE suspension_id=?",
                (json.dumps(record), identity),
            )
    elif change == "server":

        def altered(root):
            return tuple(c.model_copy(update={"timeout": 4.5}) for c in host.servers(root))

        wb.profiles[old.id] = replace(old, mcp_host=replace(host, servers=altered))
    elif change == "permission":
        grants = {
            "local": tuple(
                MCPToolGrant(g.tool, "DENY", g.side_effecting) if g.tool == "write_note" else g
                for g in host.grants["local"]
            )
        }
        wb.profiles[old.id] = replace(old, mcp_host=replace(host, grants=grants))
    else:
        # Host TTL is a real deadline; only the test's clock-independent config is shortened.
        pending, intent = wb.pending_mcp[run]
        pending.profile = replace(old, mcp_host=replace(host, approval_seconds=0))
    response = decide(client, run, held)
    assert response.status_code == (409 if change == "expired" else 200), response.text
    final = wait(client, run, ("failed", "cancelled"))
    assert not (tmp_path / run / "local-mcp-state/writes.jsonl").exists()
    assert not any(e["kind"] == "mcp_dispatch" for e in final["state"]["governance"]["events"])
    if change == "expired":
        assert final["state"]["governance"]["approvals"][0]["state"] == "SUPERSEDED"
    assert_process_closed(tmp_path / run / "local-mcp-state")


def test_approval_persistence_failure_never_schedules_resume(tmp_path: Path, monkeypatch):
    from atlasos.approvals.store import SQLiteApprovalStore

    client, app = client_at(tmp_path)
    run = start(client)
    held = wait(client, run)

    def fail(*args, **kwargs):
        raise OSError("injected local persistence failure")

    monkeypatch.setattr(SQLiteApprovalStore, "resolve", fail)
    refused = decide(client, run, held)
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "STORAGE_UNAVAILABLE"
    assert run in app.state.workbench.pending_mcp
    assert not (tmp_path / run / "local-mcp-state/writes.jsonl").exists()
    saved = stores(tmp_path)[0].get(held["state"]["governance"]["approvals"][0]["approval_id"])
    assert saved is not None and saved.state == "PENDING"
    assert client.post(f"{PREFIX}/runs/{run}/cancel").status_code == 202


def test_private_host_does_not_publish_demo_parameters(tmp_path: Path):
    client, app = client_at(tmp_path)
    profile = app.state.workbench.profiles["local-tools"]
    app.state.workbench.profiles[profile.id] = replace(
        profile, mcp_host=replace(profile.mcp_host, public_local_review=False)
    )
    run = start(client)
    held = wait(client, run)
    assert held["state"]["governance"]["approvals"][0]["review"] is None
    assert "local_reviews" not in held["state"]["governance"]
    assert client.post(f"{PREFIX}/runs/{run}/cancel").status_code == 202


def test_tampered_parameters_cannot_be_published_as_bound_review(tmp_path: Path):
    from atlasos.app.tool_governance import publish_local_review

    client, app = client_at(tmp_path)
    run = start(client)
    wait(client, run)
    active, _ = app.state.workbench.pending_mcp[run]
    with sqlite3.connect(tmp_path / "suspension.db") as db:
        identity, payload = db.execute(
            "SELECT suspension_id,payload FROM execution_suspensions"
        ).fetchone()
        record = json.loads(payload)
        record["pending_invocations"][0]["canonical_input"] = {"value": "not reviewed"}
        db.execute(
            "UPDATE execution_suspensions SET payload=? WHERE suspension_id=?",
            (json.dumps(record), identity),
        )
    before = active.journal.detail()["state"]["governance"]["local_reviews"]
    publish_local_review(active.journal, active.profile.mcp_host, stores(tmp_path)[1])
    after = active.journal.detail()["state"]["governance"]["local_reviews"]
    assert before == after
    assert all(review["value"] == "demo" for review in after.values())
    assert client.post(f"{PREFIX}/runs/{run}/cancel").status_code == 202


def test_cancel_inflight_retains_uncertain_effect_and_closes_process(tmp_path: Path):
    client, _ = client_at(tmp_path)
    run = start(client, "slow")
    state = tmp_path / run / "local-mcp-state"
    deadline = time.monotonic() + 15
    while not (state / "slow-started").exists() and time.monotonic() < deadline:
        time.sleep(0.025)
    assert (state / "slow-started").exists()
    assert client.post(f"{PREFIX}/runs/{run}/cancel").status_code == 202
    final = wait(client, run, ("cancelled",))
    assert final["state"]["actions"]["records"][0]["state"] == "UNCERTAIN"
    events = final["state"]["governance"]["events"]
    assert sum(e["kind"] == "mcp_dispatch" for e in events) == 1
    assert any(e["kind"] == "mcp_unknown" for e in events)
    assert_process_closed(state)


def test_approval_then_tool_failure_is_not_success(tmp_path: Path):
    client, app = client_at(tmp_path)
    old = app.state.workbench.profiles["local-tools"]
    host = old.mcp_host
    grants = {
        "local": tuple(
            MCPToolGrant(g.tool, "REQUIRE_HUMAN", True) if g.tool == "fail_tool" else g
            for g in host.grants["local"]
        )
    }
    app.state.workbench.profiles[old.id] = replace(old, mcp_host=replace(host, grants=grants))
    run = start(client, "error")
    held = wait(client, run)
    assert held["state"]["run"]["status"] == "waiting_approval"
    assert decide(client, run, held).status_code == 200
    final = wait(client, run, ("failed",))
    assert final["state"]["governance"]["approvals"][0]["state"] == "APPROVED"
    assert final["state"]["actions"]["records"][0]["state"] == "UNCERTAIN"
    assert_process_closed(tmp_path / run / "local-mcp-state")


def test_cancel_races_approval_and_no_post_cancel_dispatch(tmp_path: Path):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    client, _ = client_at(tmp_path)
    run = start(client)
    held = wait(client, run)
    barrier = threading.Barrier(2)

    def approve():
        barrier.wait()
        return decide(client, run, held)

    def cancel_run():
        barrier.wait()
        return client.post(f"{PREFIX}/runs/{run}/cancel")

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(approve), pool.submit(cancel_run)
        assert a.result().status_code in (200, 409)
        assert b.result().status_code == 202
    final = wait(client, run, ("cancelled",))
    assert final["state"]["run"]["status"] == "cancelled"
    assert not (tmp_path / run / "local-mcp-state/writes.jsonl").exists()
    assert decide(client, run, held).status_code == 409
    assert_process_closed(tmp_path / run / "local-mcp-state")


def test_projection_persistence_failure_still_closes_owned_process(tmp_path: Path, monkeypatch):
    import atlasos.app.tool_governance as governance

    client, _ = client_at(tmp_path)

    def fail(*args):
        raise OSError("injected projection persistence failure")

    monkeypatch.setattr(governance, "publish_approvals", fail)
    run = start(client, "read")
    final = wait(client, run, ("failed",))
    assert final["state"]["run"]["error"]["code"] == "APPLICATION_ERROR"
    assert_process_closed(tmp_path / run / "local-mcp-state")


def test_orphan_challenge_and_version_conflict_cannot_wake(tmp_path: Path):
    client, _ = client_at(tmp_path)
    run = start(client)
    assert wait(client, run)["state"]["run"]["status"] == "waiting_approval"
    store, _ = stores(tmp_path)
    challenge = store.list_all()[0]
    orphan = challenge.model_copy(update={"approval_id": "f" * 64, "suspension_id": "orphan"})
    store.create_if_absent(orphan)
    response = client.post(
        f"{PREFIX}/runs/{run}/approvals/{orphan.approval_id}",
        json={"decision": "APPROVED", "expected_version": 0},
    )
    assert response.status_code == 409
    response = client.post(
        f"{PREFIX}/runs/{run}/approvals/{challenge.approval_id}",
        json={"decision": "APPROVED", "expected_version": 99},
    )
    assert response.status_code == 409
    saved = store.get(challenge.approval_id)
    assert saved is not None and saved.state == "PENDING"
    assert not (tmp_path / run / "local-mcp-state/writes.jsonl").exists()
    assert client.post(f"{PREFIX}/runs/{run}/cancel").status_code == 202


def test_sanitized_server_name_collision_fails_before_dispatch(tmp_path: Path):
    client, app = client_at(tmp_path)
    profile = app.state.workbench.profiles["local-tools"]
    host = profile.mcp_host

    def servers(root):
        configs = []
        for name in ("local-a", "local.a"):
            child = root / name
            child.mkdir()
            configs.append(host.servers(child)[0].model_copy(update={"name": name}))
        return tuple(configs)

    configured = replace(
        host,
        servers=servers,
        grants={name: host.grants["local"] for name in ("local-a", "local.a")},
    )
    app.state.workbench.profiles[profile.id] = replace(profile, mcp_host=configured)
    run = start(client, "read")
    final = wait(client, run, ("failed",))
    assert not any(e["kind"] == "mcp_dispatch" for e in final["state"]["governance"]["events"])
    for name in ("local-a", "local.a"):
        assert_process_closed(tmp_path / run / name / "local-mcp-state")
