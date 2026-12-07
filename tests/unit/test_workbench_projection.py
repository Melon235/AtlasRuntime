"""Verify Workbench evidence boundaries and the persisted stream prefix."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from atlasos.app import workbench_projection as project


def test_committed_prefix_survives_restart_and_truncated_tail(tmp_path: Path) -> None:
    log = project.RunJournal(tmp_path)
    run = project.summary(tmp_path.name, status="queued", cancel="available")
    start = log.append("run", run)
    requested = log.append("run", {**run, "status": "running", "cancel": "requested"})
    fixed = log.replay(None, requested["event_id"], 1)
    assert fixed["next_after"] == start["event_id"]
    terminal = log.append("run", {**run, "status": "cancelled", "cancel": "closed"})
    loaded = project.RunJournal.load(tmp_path)
    assert loaded.detail() == log.detail()
    assert project.RunJournal.load(tmp_path).cancellation_receipt() == {
        "run_id": tmp_path.name,
        "status": "requested",
        "cursor": requested["event_id"],
    }
    second = loaded.replay(fixed["next_after"], fixed["through"], 1)
    assert [event["event_id"] for event in second["events"]] == [requested["event_id"]]
    assert terminal["event_id"] != second["through"]
    with (tmp_path / project.JOURNAL).open("ab") as file:
        file.write(b'{"schema_version":')
    partial = project.RunJournal.load(tmp_path)
    assert partial.corrupt
    assert partial.detail() == log.detail()
    with pytest.raises(project.CursorConflict):
        partial.replay(None, None, 10)


def test_noncanonical_and_foreign_cursors_are_distinguished(tmp_path: Path) -> None:
    log = project.RunJournal(tmp_path)
    log.append("run", project.summary(tmp_path.name))
    for invalid in ("unparseable", "prefix:01", "prefix:9007199254740992"):
        with pytest.raises(project.InvalidCursor):
            log.validate_cursor(invalid)
    with pytest.raises(project.CursorConflict):
        log.validate_cursor("foreign:0")


def test_unknown_usage_during_writeoff_preserves_accounting() -> None:
    value = project.budget(
        {
            "requests_completed": 0,
            "requests_written_off": 1,
            "used_tokens": 0,
            "reserved_tokens": 0,
            "written_off_tokens": 14,
            "limit_tokens": 100,
            "remaining_tokens": 86,
        }
    )
    assert value is not None
    assert value["used_tokens"] is None and value["cache_hit_tokens"] is None
    assert value["reserved_tokens"] == 0 and value["written_off_tokens"] == 14


def test_exact_context_refs_and_private_metadata(tmp_path: Path) -> None:
    block = {
        "block_id": "test",
        "version": 2,
        "digest": "a" * 64,
        "scope": {"run_id": tmp_path.name},
    }
    private = {**block, "block_id": "private", "digest": "b" * 64}
    context = {
        "view_fingerprint": "c" * 64,
        "requested_refs": [block, private],
        "resolved_refs": [block],
        "rendered_refs": [block],
    }
    public = project.context_view("task", "agent", context, {}, allow_refs=True)
    assert public is not None
    assert [item["block_id"] for item in public["refs"]] == ["test"]
    redacted = project.context_view("task", "agent", context, {}, allow_refs=False)
    assert redacted is not None and redacted["refs"] == [] and redacted["view_fingerprint"] is None


def test_graph_tool_rejection_is_not_a_ledger_action() -> None:
    raw = [
        {
            "call_id": "denied",
            "tool": "file_edit",
            "reason": "GRAPH_SCOPE_DENIED",
            "authorization": "denied",
            "path": "private-value",
        },
        {
            "call_id": "corrected",
            "tool": "file_edit",
            "action_id": "new-action",
            "authorization": "allowed",
        },
    ]
    ledger = [{"action_id": "new-action", "state": "COMPLETED", "tool_name": "file_edit"}]
    data = project.action_projection(raw, ledger)
    assert data is not None
    assert data["calls"][0]["action_id"] is None
    assert data["calls"][0]["decision"] == "rejected"
    assert data["calls"][1]["action_id"] == data["ledger"][0]["action_id"]
    assert "private-value" not in str(data)


def test_patch_bytes_are_checked_against_scope_and_digest(tmp_path: Path) -> None:
    data = (
        b"diff --git a/example.py b/example.py\n--- a/example.py\n+++ b/example.py\n"
        b"@@ -1 +1 @@\n-a\n+b\n"
    )
    location = tmp_path / "workspace.patch"
    location.write_bytes(data)
    expected = hashlib.sha256(data).hexdigest()
    assert project.patch_content(tmp_path, expected, ("example.py",)) == (data.decode(), len(data))
    with pytest.raises(OSError):
        project.patch_content(tmp_path, expected, ("other.py",))
    location.write_bytes(data + b"tampered")
    with pytest.raises(OSError):
        project.patch_content(tmp_path, expected, ("example.py",))


def test_workflow_observation_does_not_claim_a_shared_budget_or_a_charge() -> None:
    observed = project.budget(
        None,
        metrics={
            "prompt_tokens": 4,
            "completion_tokens": 2,
            "cache_hit_tokens": None,
            "estimated_cost": 0.000031,
        },
    )
    assert observed is not None
    assert observed["usage_status"] == "reported" and observed["used_tokens"] == 6
    assert observed["limit_tokens"] is None and observed["remaining_tokens"] is None
    assert observed["cache_hit_tokens"] is None
    assert (
        observed["estimated_cost_usd_micros"] == 31 and observed["reported_cost_usd_micros"] is None
    )


def test_legacy_workflow_budget_is_conservative_without_rewriting(tmp_path: Path) -> None:
    journal = project.RunJournal(tmp_path)
    journal.append(
        "run",
        project.summary(
            tmp_path.name,
            mode="static_dag",
            task_type="no_tools",
            status="running",
        ),
    )
    journal.append(
        "budget",
        project.budget(
            None,
            metrics={
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "estimated_cost": 0.0,
            },
        ),
    )
    location = tmp_path / project.JOURNAL
    original = location.read_bytes()
    loaded = project.RunJournal.load(tmp_path)
    budget = loaded.detail()["state"]["budget"]
    assert budget["usage_status"] == "unknown" and budget["used_tokens"] is None
    assert budget["estimated_cost_usd_micros"] is None
    assert loaded.replay(None, None, 10)["events"][-1]["payload"] == budget
    assert location.read_bytes() == original
