"""Bounded, run-scoped Workbench snapshots and safe execution evidence."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import threading
import uuid
from collections.abc import Sequence
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atlasos.config import Pricing
from atlasos.metrics.collector import RunMetrics, estimate_cost_for_run
from atlasos.metrics.models import InferenceRecord

DOMAINS = (
    "run",
    "plan",
    "graph",
    "main",
    "context",
    "actions",
    "budget",
    "sandbox",
    "evidence",
    "limitations",
    "observations",
    "governance",
)
TERMINAL = frozenset({"completed", "failed", "cancelled", "interrupted"})
JOURNAL = "workbench-v1.jsonl"
MAX_JOURNAL = 32 * 1024 * 1024
MAX_FRAME = 2 * 1024 * 1024
MAX_ARTIFACT = 512 * 1024
_ID = re.compile(r"[a-zA-Z0-9_.:@-]{1,160}")
_CURSOR = re.compile(r"([a-zA-Z0-9_-]{1,80}):(0|[1-9][0-9]{0,15})")
_HEX = re.compile(r"[a-f0-9]{64}")
_SHA = re.compile(r"[a-f0-9]{40}")
_CODE = re.compile(r"[A-Z][A-Z_0-9]{0,159}")
_PATH = re.compile(r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*")


class CursorConflict(ValueError):
    """The requested prefix belongs to another journal or does not exist."""


class InvalidCursor(ValueError):
    """The cursor does not satisfy the Workbench wire format."""


def now() -> str:
    return datetime.now(UTC).isoformat()


def obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def rows(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def identifier(value: Any) -> str | None:
    if isinstance(value, str) and _ID.fullmatch(value):
        return value
    return None


def reason(value: Any) -> str | None:
    return value if isinstance(value, str) and _CODE.fullmatch(value) else None


def digest(value: Any) -> str | None:
    if isinstance(value, str):
        value = value.removeprefix("sha256:")
        if _HEX.fullmatch(value):
            return value
    return None


def commit(value: Any) -> str | None:
    return value if isinstance(value, str) and _SHA.fullmatch(value) else None


def count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def boolean(value: Any) -> bool | None:
    return value if type(value) is bool else None


def relative_path(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 500 or not _PATH.fullmatch(value):
        return None
    if any(part.casefold() in {".", "..", ".git", ".env"} for part in value.split("/")):
        return None
    return value


def safe_error(category: str, code: str, message: str, field: str | None = None) -> dict[str, Any]:
    return {"category": category, "code": code, "message": message, "field": field}


def limitation(area: str, availability: str, code: str) -> dict[str, str]:
    return {"area": area, "availability": availability, "reason_code": code}


def opaque_identity(run_id: str, value: str, *, prefix: str) -> str:
    return prefix + "-" + hashlib.sha256(f"{run_id}:{value}".encode()).hexdigest()[:24]


def empty_state() -> dict[str, Any]:
    return {key: [] if key == "limitations" else None for key in DOMAINS}


def safe_timestamp(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.isoformat() if parsed.tzinfo else None


def summary(
    run_id: str,
    *,
    mode: str | None = None,
    task_type: str | None = None,
    profile_id: str | None = None,
    status: str = "unknown",
    cancel: str = "unavailable",
    created_at: str | None = None,
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "mode": mode,
        "task_type": task_type,
        "legacy_mode": None,
        "profile_id": profile_id,
        "status": status,
        "native_status": None,
        "created_at": created_at,
        "started_at": None,
        "ended_at": None,
        "cancel": cancel,
        "error": None,
    }


def _reparse(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def bounded_file(root: Path, filename: str, size: int) -> bytes:
    """Read a bounded regular file from a private, explicitly selected directory."""
    if Path(filename).name != filename or _reparse(root):
        raise OSError("unsafe evidence path")
    path = root / filename
    info = path.lstat()
    if _reparse(path) or not stat.S_ISREG(info.st_mode) or info.st_size > size:
        raise OSError("unsafe evidence file")
    with path.open("rb") as file:
        data = file.read(size + 1)
    if len(data) > size:
        raise OSError("evidence too large")
    return data


class RunJournal:
    """Own one persisted, sequential projection. The condition protects its visible prefix."""

    def __init__(self, run_dir: Path, *, generation: str | None = None) -> None:
        self.run_dir = run_dir
        self.run_id = run_dir.name
        self.generation = generation or uuid.uuid4().hex
        self.changed = threading.Condition()
        self._events: list[dict[str, Any]] = []
        self._state = empty_state()
        self._bytes = 0
        self.corrupt = False

    @classmethod
    def load(cls, run_dir: Path) -> RunJournal:
        log = cls(run_dir)
        data = bounded_file(run_dir, JOURNAL, MAX_JOURNAL)
        log._bytes = len(data)
        for line in data.splitlines(keepends=True):
            try:
                if len(line) > MAX_FRAME or not line.endswith(b"\n"):
                    raise ValueError("incomplete frame")
                event = obj(json.loads(line))
                if not log._events:
                    log.generation = cls.parse_cursor(event["event_id"])[0]
                area = event["event_type"].removesuffix(".updated")
                expected = len(log._events) + 1
                if (
                    event["schema_version"] != 1
                    or event["run_id"] != log.run_id
                    or event["generation"] != log.generation
                    or event["sequence"] != expected
                    or event["event_id"] != log.cursor(expected)
                    or area not in DOMAINS
                    or event["event_type"] != area + ".updated"
                    or event["source"] not in SOURCES
                    or (area == "run" and obj(event.get("payload")).get("run_id") != log.run_id)
                    or obj(log._state["run"]).get("status") in TERMINAL
                ):
                    raise ValueError("invalid frame")
                payload = event["payload"]
                if (
                    area == "limitations"
                    and not isinstance(payload, list)
                    or area != "limitations"
                    and payload is not None
                    and not isinstance(payload, dict)
                ):
                    raise ValueError("invalid payload")
                run = obj(log._state["run"])
                if (
                    area == "budget"
                    and isinstance(payload, dict)
                    and run.get("mode") == "static_dag"
                    and run.get("task_type") == "no_tools"
                    and log._state["plan"] is None
                    and payload.get("usage_basis") != "provider_observations"
                ):
                    # Earlier Workflow journals have no proof that their zeros were reported.
                    event["payload"] = workflow_budget((), 0, None)
                log._apply(event, area)
            except (KeyError, AttributeError, TypeError, ValueError):
                log.corrupt = True
                break
        if not log._events:
            log.corrupt = True
        return log

    def cursor(self, sequence: int) -> str:
        return f"{self.generation}:{sequence}"

    @staticmethod
    def parse_cursor(value: str) -> tuple[str, int]:
        match = _CURSOR.fullmatch(value)
        if match is None:
            raise InvalidCursor("invalid cursor")
        generation, digits = match.groups()
        if int(digits) > 2**53 - 1:
            raise InvalidCursor("invalid cursor")
        return generation, int(digits)

    def _sequence(self, cursor: str) -> int:
        generation, sequence = self.parse_cursor(cursor)
        if generation != self.generation or sequence > len(self._events) or self.corrupt:
            raise CursorConflict("cursor unavailable")
        return sequence

    def _apply(self, event: dict[str, Any], area: str) -> None:
        self._state[area] = event["payload"]
        self._events.append(event)

    def append(
        self,
        area: str,
        payload: Any,
        source: str = "application",
        *,
        task_id: str | None = None,
        worker_id: str | None = None,
        action_id: str | None = None,
        request_id: str | None = None,
        occurred_at: str | None = None,
    ) -> dict[str, Any]:
        if area not in DOMAINS or source not in SOURCES:
            raise ValueError("unknown projection")
        with self.changed:
            if self.corrupt or obj(self._state["run"]).get("status") in TERMINAL:
                raise OSError("projection closed")
            sequence = len(self._events) + 1
            event = {
                "schema_version": 1,
                "run_id": self.run_id,
                "generation": self.generation,
                "sequence": sequence,
                "event_id": self.cursor(sequence),
                "event_type": area + ".updated",
                "source": source,
                "recorded_at": now(),
                "occurred_at": safe_timestamp(occurred_at),
                "correlation": {
                    "task_id": identifier(task_id),
                    "worker_id": identifier(worker_id),
                    "action_id": identifier(action_id),
                    "request_id": identifier(request_id),
                },
                "payload": deepcopy(payload),
            }
            frame = (
                json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
            ).encode()
            if len(frame) > MAX_FRAME or self._bytes + len(frame) > MAX_JOURNAL:
                raise OSError("projection limit reached")
            try:
                with (self.run_dir / JOURNAL).open("ab") as file:
                    file.write(frame)
                    file.flush()
                    os.fsync(file.fileno())
            except OSError:
                self.corrupt = True
                self.changed.notify_all()
                raise
            self._bytes += len(frame)
            self._apply(event, area)
            self.changed.notify_all()
            return deepcopy(event)

    def _snapshot(self, sequence: int, state: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "run_id": self.run_id,
            "cursor": self.cursor(sequence),
            "sequence": sequence,
            "history_kind": "journal",
            "state": deepcopy(state),
        }

    def detail(self) -> dict[str, Any]:
        with self.changed:
            return self._snapshot(len(self._events), self._state)

    def replay(self, after: str | None, through: str | None, limit: int) -> dict[str, Any]:
        with self.changed:
            start = self._sequence(after or self.cursor(0))
            end = self._sequence(through or self.cursor(len(self._events)))
            if start > end:
                raise CursorConflict("replay cursor exceeds watermark")
            state = empty_state()
            for event in self._events[:start]:
                state[event["event_type"].removesuffix(".updated")] = event["payload"]
            stop = min(start + limit, end)
            return {
                "baseline": self._snapshot(start, state),
                "through": self.cursor(end),
                "events": deepcopy(self._events[start:stop]),
                "next_after": self.cursor(stop) if stop < end else None,
            }

    def validate_cursor(self, cursor: str) -> int:
        with self.changed:
            return self._sequence(cursor)

    def cancellation_receipt(self) -> dict[str, Any] | None:
        with self.changed:
            for event in self._events:
                if (
                    event["event_type"] == "run.updated"
                    and event["payload"]["cancel"] == "requested"
                ):
                    return {
                        "run_id": self.run_id,
                        "status": "requested",
                        "cursor": event["event_id"],
                    }
            return None

    def wait(self, after: int, timeout: float) -> tuple[list[dict[str, Any]], bool, bool]:
        with self.changed:

            def ready() -> bool:
                return (
                    len(self._events) > after
                    or self.corrupt
                    or obj(self._state["run"]).get("status") in TERMINAL
                )

            self.changed.wait_for(ready, timeout)
            return (
                deepcopy(self._events[after : after + 100]),
                obj(self._state["run"]).get("status") in TERMINAL,
                self.corrupt,
            )


SOURCES = frozenset(
    {
        "adapter_observation",
        "mcp_governance",
        "observation_origin",
        "application",
        "workflow_hook",
        "planner",
        "frozen_plan",
        "execution_result",
        "main_session",
        "transcript",
        "context_metadata",
        "tool_audit",
        "ledger",
        "budget",
        "sandbox",
        "workspace_seal",
        "public_tests",
        "oracle",
        "legacy_evidence",
    }
)


_NODE_STATES = {
    "pending": "waiting",
    "queued": "waiting",
    "waiting": "waiting",
    "not_started": "waiting",
    "running": "running",
    "in_progress": "running",
    "completed": "completed",
    "succeeded": "completed",
    "failed": "failed",
    "blocked_dependency": "blocked",
    "blocked": "blocked",
    "cancelled": "cancelled",
}


def node_status(value: Any, code: Any = None) -> str:
    if code == "BLOCKED_DEPENDENCY":
        return "blocked"
    return _NODE_STATES.get(str(value).lower(), "unknown")


def default_node(node_id: str, title: str, *, final: bool) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "title": title[:120],
        "profile_alias": None,
        "worker_id": None,
        "state": "waiting",
        "reason_code": None,
        "duration_ms": None,
        "is_final": final,
        "granted_tools": None,
        "read_paths": None,
        "write_paths": None,
        "output_ports": None,
        "published_ports": None,
        "blocked_by": None,
        "result_available": None,
    }


def edge(source: str | None, target: str, **binding: Any) -> dict[str, Any]:
    return {
        "kind": "binding" if binding else "execution",
        "source_node": source,
        "target_node": target,
        "source_kind": None,
        "input_slot": None,
        "output_port": None,
        "evidence_id": None,
        "required": None,
        **binding,
    }


def budget(raw: Any, *, metrics: Any = None) -> dict[str, Any] | None:
    data = obj(raw)
    observed = obj(metrics)
    if not data and not observed:
        return None
    fields = {
        name: count(data.get(name))
        for name in (
            "limit_tokens",
            "used_tokens",
            "used_prompt_tokens",
            "used_completion_tokens",
            "written_off_tokens",
            "reserved_tokens",
            "remaining_tokens",
            "in_flight",
            "admission_rejections",
        )
    }
    writeoffs = count(data.get("requests_written_off"))
    complete = count(data.get("requests_completed"))
    if not data:
        prompt = count(observed.get("prompt_tokens"))
        completion = count(observed.get("completion_tokens"))
        fields["used_prompt_tokens"] = prompt
        fields["used_completion_tokens"] = completion
        if prompt is not None and completion is not None:
            fields["used_tokens"] = count(prompt + completion)
            usage = "reported"
        else:
            usage = "partial" if prompt is not None or completion is not None else "unknown"
    elif complete is not None and complete > 0:
        usage = "partial" if writeoffs or count(data.get("in_flight")) else "reported"
    else:
        usage = "unknown"
        for key in ("used_tokens", "used_prompt_tokens", "used_completion_tokens"):
            fields[key] = None
    buckets = []
    for key, row in list(obj(data.get("workers")).items())[:100]:
        if identifier(key) is None:
            continue
        bucket = obj(row)
        settled = count(bucket.get("used_tokens"))
        buckets.append(
            {
                "id": key,
                "role": "planner" if key == "planner" else "main" if key == "main" else "worker",
                "settled_tokens": settled,
                "written_off_tokens": count(bucket.get("written_off_tokens")),
            }
        )
    cost = observed.get("estimated_cost")
    estimate = (
        round(cost * 1_000_000)
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and 0 <= cost < 10**9
        else None
    )
    return {
        **fields,
        "cache_hit_tokens": count(observed.get("cache_hit_tokens")),
        "cache_miss_tokens": count(observed.get("cache_miss_tokens")),
        "stop_reason": "BUDGET_EXHAUSTED" if data.get("stop_reason") else None,
        "usage_status": usage,
        "reported_cost_usd_micros": None,
        "estimated_cost_usd_micros": estimate,
        "buckets": buckets if data.get("workers") is not None else None,
    }


def workflow_budget(
    records: Sequence[InferenceRecord], request_count: int, pricing: Pricing | None
) -> dict[str, Any]:
    """Project reported observations using the existing adapter-attempt count."""
    usages = [record.reported_usage for record in records]
    if len(usages) > request_count:
        usages = []
    observed = {
        field: [
            value
            for usage in usages
            if usage is not None
            if (value := count(getattr(usage, field))) is not None
        ]
        for field in ("prompt_tokens", "completion_tokens", "cache_hit_tokens", "cache_miss_tokens")
    }
    totals = {
        field: count(sum(values)) if request_count and len(values) == request_count else None
        for field, values in observed.items()
    }
    prompt, completion = totals["prompt_tokens"], totals["completion_tokens"]
    known = observed["prompt_tokens"] + observed["completion_tokens"]
    complete = prompt is not None and completion is not None
    estimate = None
    if prompt is not None and completion is not None:
        metrics = RunMetrics(
            total_prompt_tokens=prompt,
            total_completion_tokens=completion,
            total_latency_ms=0,
            total_cache_hit_tokens=totals["cache_hit_tokens"],
            total_cache_miss_tokens=totals["cache_miss_tokens"],
        )
        estimate = estimate_cost_for_run(metrics, pricing)
    projection = budget(None, metrics={**totals, "estimated_cost": estimate})
    assert projection is not None
    return {
        **projection,
        "usage_basis": "provider_observations",
        "usage_status": "reported" if complete else "partial" if known else "unknown",
        "known_subtotal_tokens": count(sum(known)) if known and not complete else None,
    }


def sandbox(
    raw: Any,
    *,
    cleanup: str | None = None,
    snapshot: Any = None,
    ownership_digest: Any = None,
    graph: Any = None,
    disk_hard_quota_enforced: bool | None = None,
) -> dict[str, Any] | None:
    data = obj(raw)
    if not data and cleanup is None:
        return None
    state = "not_created" if data.get("created") is False or cleanup == "not_created" else "unknown"
    if data.get("created") is True and cleanup == "pending":
        state = "active"
    safe_cleanup = (
        cleanup
        if cleanup in {"not_created", "pending", "destroyed", "failed", "unknown"}
        else (
            "destroyed"
            if data.get("destroyed") is True
            else "not_created"
            if state == "not_created"
            else "unknown"
        )
    )
    nodes = [obj(row) for row in rows(obj(graph).get("nodes"))]
    writers = [node["node_id"] for node in nodes if node.get("write_paths")]
    readers = [node["node_id"] for node in nodes if node.get("read_paths")]
    paths = {
        path
        for node in nodes
        for path in rows(node.get("read_paths")) + rows(node.get("write_paths"))
    }
    pin = obj(snapshot)
    return {
        "provider": identifier(data.get("provider")),
        "sandbox_id": identifier(data.get("sandbox_id")),
        "lifecycle": state,
        "cleanup": safe_cleanup,
        "workspace_binding_id": identifier(data.get("binding_id")),
        "ownership_digest": digest(ownership_digest),
        "writer_id": writers[0] if len(writers) == 1 else None,
        "reader_ids": readers if nodes else None,
        "granted_paths": sorted(paths)[:100] if nodes else None,
        "snapshot_commit": commit(pin.get("commit")),
        "snapshot_tree": commit(pin.get("tree")),
        "disk_hard_quota_enforced": boolean(disk_hard_quota_enforced),
    }


def _ref_key(value: Any) -> tuple[str, int, str, str | None] | None:
    item = obj(value)
    block = identifier(item.get("block_id"))
    version = count(item.get("version"))
    fingerprint = digest(item.get("digest"))
    scope = identifier(obj(item.get("scope")).get("run_id"))
    return (block, version, fingerprint, scope) if block and version and fingerprint else None


def context_view(
    task_id: str,
    consumer_id: str,
    raw: Any,
    first_request: Any,
    *,
    allow_refs: bool,
    policy_fallback: str | None = None,
) -> dict[str, Any] | None:
    data = obj(raw)
    if not data:
        return None
    requested = data.get("requested_refs")
    requested_rows = (
        rows(requested.get("required")) + rows(requested.get("optional"))
        if isinstance(requested, dict)
        else rows(requested)
    )
    stages = {
        key: {_ref_key(ref) for ref in rows(data.get(key))}
        for key in ("granted_refs", "resolved_refs", "rendered_refs")
    }
    omissions = {
        _ref_key(obj(row).get("ref")): obj(row).get("reason") for row in rows(data.get("omissions"))
    }
    policy = identifier(data.get("policy_id")) or identifier(policy_fallback)
    refs = []
    if allow_refs:
        for value in requested_rows[:200]:
            key = _ref_key(value)
            if key is None:
                continue
            block, version, fingerprint, scope = key
            scope = identifier(obj(obj(value).get("scope")).get("run_id"))
            resolved = key in stages["resolved_refs"]
            granted = key in stages["granted_refs"]
            # Preserve the public-evidence visibility boundary; resolution is not a grant.
            if not (granted or resolved or omissions.get(key) == "missing"):
                continue
            ref_id = (
                "ctx-"
                + hashlib.sha256(f"{scope}:{block}:{version}:{fingerprint}".encode()).hexdigest()[
                    :24
                ]
            )
            refs.append(
                {
                    "ref_id": ref_id,
                    "block_id": block,
                    "version": version,
                    "digest": fingerprint,
                    "producer": None,
                    "source_kind": None,
                    "requested": True,
                    "grant": {
                        "scope": scope,
                        "consumer_id": consumer_id,
                        "policy_id": policy,
                        "outcome": "granted" if granted else "unknown",
                        "reason_code": None,
                    },
                    "resolved": resolved,
                    "rendered": key in stages["rendered_refs"],
                    "omission_reason": "OPTIONAL_CONTEXT_MISSING"
                    if omissions.get(key) == "missing"
                    else None,
                }
            )
    observed = obj(first_request)
    return {
        "view_id": f"view-{task_id}"[:160],
        "task_id": task_id,
        "consumer_id": consumer_id,
        "view_fingerprint": digest(data.get("view_fingerprint")) if allow_refs else None,
        "rendered_fingerprint": digest(data.get("render_fingerprint")) if allow_refs else None,
        "observed_request_id": identifier(observed.get("request_id")),
        "observation_scope": "first_adapter_request" if observed else "none",
        "observed_prompt_tokens": count(observed.get("input_tokens")),
        "refs": refs,
    }


def action_projection(
    audit: Any, ledger: Any, *, artifact: Any = None, allow_paths: bool = False
) -> dict[str, Any] | None:
    if audit is None and ledger is None:
        return None
    descriptor = obj(artifact)
    sealed = set(rows(descriptor.get("action_ids")))
    calls = []
    for value in rows(audit)[:500]:
        row = obj(value)
        call = identifier(row.get("call_id") or row.get("occurrence_id"))
        tool = identifier(row.get("tool"))
        if not call or not tool:
            continue
        auth = row.get("authorization")
        calls.append(
            {
                "tool_call_id": call,
                "worker_id": identifier(row.get("worker_id")),
                "tool": tool,
                "operation": None,
                "decision": {"denied": "rejected", "allowed": "allowed"}.get(str(auth), "unknown"),
                "reason_code": reason(row.get("reason")),
                "action_id": identifier(row.get("action_id")),
                "event_source": "tool_audit",
            }
        )
    actions: dict[str, Any] = {}
    for value in rows(ledger)[:500]:
        row = obj(value)
        key = identifier(row.get("action_id"))
        state = identifier(row.get("state"))
        if not key or not state:
            continue
        resource = row.get("resource")
        path = (
            relative_path(resource.removeprefix("filesystem:"))
            if (allow_paths and isinstance(resource, str) and resource.startswith("filesystem:"))
            else None
        )
        actions[key] = {
            "action_id": key,
            "worker_id": identifier(row.get("worker_id")),
            "tool": identifier(row.get("tool_name")),
            "state": state,
            "decision": None,
            "observation": reason(row.get("completion_kind")),
            "duration_ms": None,
            "affected_paths": [path] if path else None,
            "artifact_ids": ["workspace-patch"] if key in sealed else [],
        }
    return {
        "calls": calls if audit is not None else None,
        "ledger": list(actions.values()) if ledger is not None else None,
    }


def verification(
    raw: Any,
    *,
    independent: bool,
    semantic: Any = None,
    patch: Any = None,
    patch_produced: bool | None = None,
) -> dict[str, Any]:
    source = obj(raw)
    verifications = {"passed", "failed", "not_run", "inconclusive"}
    tests = source.get("tests")
    oracle = source.get("oracle")
    exit_code = source.get("test_exit_code")
    result = None
    if source:
        result = {
            "state": tests if tests in verifications else "unknown",
            "exit_code": exit_code if type(exit_code) is int else None,
            "tests_collected": count(source.get("tests_collected")),
            "tests_executed": count(source.get("tests_executed")),
            "reason_code": ("TEST_EXECUTION_INCONCLUSIVE" if tests == "inconclusive" else None),
            "artifact_id": None,
        }
    oracle_summary = (
        {
            "state": oracle if oracle in verifications else "unknown",
            "semantically_verified": boolean(semantic),
            "artifact_id": None,
            "expected_summary": None,
            "observed_summary": None,
            "reason_code": "ORACLE_REJECTED" if oracle == "failed" else None,
        }
        if independent and source
        else None
    )
    artifacts = [patch] if patch is not None else []
    for kind, label, details in (
        ("test_summary", "Public test summary", result),
        ("oracle_summary", "Independent Oracle summary", oracle_summary),
    ):
        if details is None or details["state"] in {"unknown", "not_run"}:
            continue
        details["artifact_id"] = kind.replace("_", "-")
        text = summary_text(details)
        data = text.encode("utf-8")
        artifacts.append(
            {
                "artifact_id": details["artifact_id"],
                "kind": kind,
                "availability": "available",
                "digest": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data),
                "label": label,
                "seal_id": None,
            }
        )
    return {
        "patch_state": "available"
        if obj(patch).get("availability") == "available"
        else "not_produced"
        if patch_produced is False
        else "unknown",
        "artifacts": artifacts,
        "tests": result,
        "oracle": oracle_summary,
    }


def summary_text(details: dict[str, Any]) -> str:
    return json.dumps(details, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def patch_content(run_dir: Path, expected: str, allowed_paths: tuple[str, ...]) -> tuple[str, int]:
    data = bounded_file(run_dir, "workspace.patch", MAX_ARTIFACT)
    if hashlib.sha256(data).hexdigest() != expected:
        raise OSError("artifact digest mismatch")
    text = data.decode("utf-8")
    files = []
    for line in text.splitlines():
        if line.startswith("diff --git "):
            fields = line.split()
            if len(fields) != 4 or not fields[2].startswith("a/") or not fields[3].startswith("b/"):
                raise OSError("unrecognized patch paths")
            source, target = (field[2:] for field in fields[2:])
            if source != target or source not in allowed_paths or not relative_path(source):
                raise OSError("patch outside approved paths")
            files.append(source)
        elif line.startswith(
            ("GIT binary patch", "Binary files ", "rename ", "new file mode", "deleted file mode")
        ):
            raise OSError("patch outside approved format")
    if not files or len(files) != len(set(files)) or "\0" in text:
        raise OSError("unrecognized patch")
    return text, len(data)


def main_call_evidence(run_dir: Path, runtime_id: str) -> list[dict[str, Any]] | None:
    """Consume existing recorded decisions. The arguments and texts never leave the reader."""
    trajectory = run_dir / "trajectory"
    try:
        if _reparse(run_dir) or _reparse(trajectory):
            return None
        data = bounded_file(trajectory / runtime_id, "transcript.jsonl", 8 * 1024 * 1024)
    except OSError:
        return None
    calls: dict[tuple[str | None, str], dict[str, Any]] = {}
    for raw in data.splitlines():
        try:
            env = obj(obj(obj(json.loads(raw)).get("payload")).get("atlas_trajectory"))
        except ValueError:
            continue
        if env.get("event_type") not in {
            "action_proposed",
            "action_decision",
            "tool_observation",
            "execution_outcome",
        }:
            continue
        corr = obj(env.get("correlation"))
        item = obj(env.get("data"))
        key = identifier(corr.get("call_id") or item.get("call_id"))
        tool = identifier(corr.get("tool_id") or item.get("tool_id"))
        if key is None or tool is None:
            continue
        worker = identifier(corr.get("worker_id"))
        record = calls.setdefault(
            (worker, key),
            {
                "tool_call_id": key,
                "worker_id": worker,
                "tool": tool,
                "operation": None,
                "decision": "unknown",
                "reason_code": None,
                "action_id": None,
                "event_source": "trajectory",
            },
        )
        action = identifier(corr.get("action_id") or item.get("action_id"))
        if action is not None:
            record["action_id"] = action
        operation = identifier(item.get("canonical_action"))
        if operation is not None:
            record["operation"] = operation
        if env.get("event_type") == "action_decision":
            decision = str(item.get("decision", "")).upper()
            if decision in {"ALLOW", "DENY"}:
                record["decision"] = "allowed" if decision == "ALLOW" else "rejected"
                codes = rows(item.get("reason_codes"))
                record["reason_code"] = next(
                    (safe for code in codes if (safe := reason(code))), None
                )
        if len(calls) > 500:
            break
    return list(calls.values())


def main_ledger_evidence(run_dir: Path, runtime_id: str) -> list[dict[str, Any]] | None:
    """Read completed Main ledger records without initializing or migrating the store."""
    path = run_dir / "ledger.db"
    try:
        if (
            _reparse(run_dir)
            or _reparse(path)
            or not path.is_file()
            or path.stat().st_size > MAX_JOURNAL
        ):
            return None
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
            # Bound both row count and encoded size. The existing store owns the DB schema.
            records = connection.execute(
                "SELECT payload FROM action_ledger "
                "WHERE length(payload) <= ? ORDER BY updated_at LIMIT 501",
                (MAX_FRAME,),
            ).fetchall()
        value = [obj(json.loads(raw)) for (raw,) in records]
        return [row for row in value if row.get("run_id") == runtime_id]
    except (OSError, sqlite3.Error, ValueError):
        return None
