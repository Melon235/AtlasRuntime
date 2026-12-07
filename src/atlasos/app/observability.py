"""Read-only Workbench views over its journal and reviewed, packaged Replay projections.

No evidence path, execution control, raw message or body lookup is accepted by this API.
Normal runs use the existing journal/cursor/SSE. Historical cases never become SSE events.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import suppress
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

from anycode.types import LLMAdapter, LLMChatOptions, LLMMessage, LLMResponse
from fastapi import APIRouter

from atlasos.app import workbench_projection as p
from atlasos.app.workbench import Workbench, WorkbenchError, WorkbenchRoute
from atlasos.metrics.requests import JournaledAdapter, RequestJournal, RequestRecord
from atlasos.planning.planner import _supports_response_format

DATA = Path(__file__).parent / "static" / "observability-cases.json"
GUIDE = Path(__file__).parent / "static" / "mode-guide.json"
STAGES = ("requested", "granted", "resolved", "rendered", "sdk_delivered")


def stage(value: Any, source: str | None = None) -> dict[str, Any]:
    return {
        "state": "yes" if value is True else "no" if value is False else "unknown",
        "source": source,
    }


def reported_usage(raw: dict[str, Any]) -> dict[str, int | None]:
    """Reuse the recorded Provider total or AnyCode's miss + cache-read convention."""
    total = p.count(raw.get("prompt_tokens"))
    hit = p.count(raw.get("cache_hit_tokens", raw.get("cache_read_input_tokens")))
    miss = p.count(raw.get("cache_miss_tokens", raw.get("input_tokens")))
    if total is None and "input_tokens" in raw and hit is not None and miss is not None:
        total = miss + hit
    return {
        "input_tokens": total,
        "output_tokens": p.count(raw.get("completion_tokens", raw.get("output_tokens"))),
        "cache_hit_tokens": hit,
        "cache_miss_tokens": miss,
    }


def request_view(raw: dict[str, Any]) -> dict[str, Any]:
    """Metadata allowlist. No error text, messages, tools' arguments or provider payload."""
    usage = p.obj(raw.get("usage")) if raw.get("usage_reported") is True else {}
    return {
        "request_id": p.identifier(raw.get("request_id")),
        "node_id": p.identifier(raw.get("agent")),
        "role": "planner" if raw.get("agent") == "planner" else "worker",
        "status": p.identifier(raw.get("status")),
        "started_at": p.safe_timestamp(raw.get("started_at")),
        "ended_at": p.safe_timestamp(raw.get("finished_at")),
        "duration_ms": None,
        **reported_usage(usage),
        "standardized_usd": None,
        "evidence_type": "adapter_observation",
        "sdk_body": "not_captured",
        "input_sections": [],
        "source": "workbench/observations",
    }


class WorkbenchRequests(RequestJournal):
    """Publish existing adapter accounting into the existing RunJournal, without payloads.

    Observer persistence failure is logged without changing provider results or execution policy.
    This is presentation telemetry, not a replacement for the authoritative execution ledger.
    """

    def __init__(self, log: p.RunJournal, model: str, *, synthetic: bool) -> None:
        super().__init__(run_id=log.run_id, provider="workbench", requested_model=model)
        self.log = log
        self.synthetic = synthetic

    def publish(self) -> None:
        try:
            self.log.append(
                "observations",
                {
                    "source_kind": "offline_substitute" if self.synthetic else "normal_run",
                    "requests": [request_view(row) for row in self.snapshot()["records"]],
                    "boundary": "adapter; SDK body not captured",
                },
                "adapter_observation",
            )
        except (OSError, ValueError, RuntimeError):
            logging.getLogger(__name__).warning("Workbench observation unavailable", exc_info=False)

    def begin(self, **kwargs: Any) -> RequestRecord:
        record = super().begin(**kwargs)
        self.publish()
        return record

    def complete(self, record: RequestRecord, **kwargs: Any) -> None:
        super().complete(record, **kwargs)
        self.publish()

    def fail(self, record: RequestRecord, error: BaseException, **kwargs: Any) -> None:
        super().fail(record, error, **kwargs)
        self.publish()

    def cancel(self, record: RequestRecord, *, partial: bool = False) -> None:
        super().cancel(record, partial=partial)
        self.publish()


class PlainObservedAdapter:
    """Keep the wrapped chat signature: observation must not enable structured output."""

    def __init__(self, wrapped: JournaledAdapter) -> None:
        self.wrapped = wrapped

    @property
    def name(self) -> str:
        return self.wrapped.name

    async def chat(self, messages: list[LLMMessage], options: LLMChatOptions) -> LLMResponse:
        return await self.wrapped.chat(messages, options)

    def stream(self, messages: list[LLMMessage], options: LLMChatOptions) -> AsyncIterator[Any]:
        return self.wrapped.stream(messages, options)


def observe_adapter(inner: LLMAdapter, journal: RequestJournal, agent: str) -> LLMAdapter:
    wrapped = JournaledAdapter(inner, journal, agent=agent)
    return wrapped if _supports_response_format(inner) else PlainObservedAdapter(wrapped)


def _live_context(view: dict[str, Any], run_id: str) -> list[dict[str, Any]]:
    refs = []
    for ref in p.rows(view.get("refs")):
        grant = p.obj(ref.get("grant"))
        # A scope mismatch is never silently joined to the current run.
        if grant.get("scope") != run_id:
            continue
        block = ref.get("block_id")
        refs.append(
            {
                "ref_id": ref["ref_id"],
                "block_id": block,
                "version": ref.get("version"),
                "digest": ref.get("digest"),
                "scope": grant.get("scope"),
                "consumer": view.get("task_id"),
                "producer": ref.get("producer"),
                "kind": ref.get("source_kind")
                or (
                    "fixed_evidence"
                    if str(block).startswith("evidence:")
                    else "predecessor"
                    if str(block).startswith(("port-output:", "task-output:", "output:"))
                    else "task_context"
                ),
                "required": None,
                "bytes": None,
                "body": None,
                "body_access": "not_published",
                "lifecycle": "recorded_reference",
                "stages": {
                    "requested": stage(ref.get("requested"), "context.requested_refs"),
                    "granted": stage(
                        True if grant.get("outcome") == "granted" else None, "context.granted_refs"
                    ),
                    "resolved": stage(ref.get("resolved"), "context.resolved_refs"),
                    "rendered": stage(ref.get("rendered"), "context.rendered_refs"),
                    "sdk_delivered": stage(None),
                },
                "request_id": view.get("observed_request_id"),
                "render_digest": view.get("rendered_fingerprint"),
                "diagnostic": ref.get("omission_reason") or "SDK body not captured",
                "source": "workbench/context/" + str(view.get("view_id")),
            }
        )
    return refs


def project_run(detail: dict[str, Any]) -> dict[str, Any]:
    """Only already-safe Workbench state enters this projection; no raw artifact reads."""
    state = detail["state"]
    run = p.obj(state.get("run"))
    graph = p.obj(state.get("graph"))
    main = p.obj(state.get("main"))
    obs = p.obj(state.get("observations"))
    nodes = []
    for n in p.rows(graph.get("nodes")):
        nodes.append(
            {
                **n,
                "role": "worker",
                "objective": None,
                "started": True if n.get("worker_id") else None,
                "source": "workbench/graph/nodes",
            }
        )
    rounds = p.rows(main.get("rounds"))
    if run.get("mode") in {"main_direct", "main_dynamic"}:
        nodes.append(
            {
                "node_id": "main",
                "worker_id": main.get("main_id"),
                "title": "Main",
                "role": "main",
                "state": run.get("status"),
                "started": True
                if any(
                    e.get("kind") == "agent_started" and e.get("node_id") == "main"
                    for e in p.rows(p.obj(state.get("governance")).get("events"))
                )
                else None,
                "objective": None,
                "source": "workbench/main",
            }
        )
        for wave in rounds:
            for child in p.rows(wave.get("workers")):
                nodes.append(
                    {
                        "node_id": child["worker_id"],
                        "title": child["worker_id"],
                        "role": "worker",
                        "state": child.get("state"),
                        "worker_id": child["worker_id"],
                        "started": None,
                        "round": wave.get("round_id"),
                        "objective": None,
                        "reason_code": child.get("reason_code"),
                        "source": "workbench/main/rounds",
                    }
                )
    requests = p.rows(obs.get("requests"))
    if not requests:
        for req in p.rows(main.get("requests")):
            agent = req.get("task_id") or req.get("agent_id")
            main_request = req.get("role") == "main" or (
                agent is not None and agent == main.get("main_id")
            )
            requests.append(
                {
                    "request_id": req.get("request_id"),
                    "node_id": "main" if main_request else agent,
                    "role": "main" if main_request else req.get("role", "unknown"),
                    "status": req.get("status"),
                    "input_tokens": req.get("prompt_tokens"),
                    "output_tokens": req.get("completion_tokens"),
                    "cache_hit_tokens": req.get("cache_hit_tokens"),
                    "cache_miss_tokens": req.get("cache_miss_tokens"),
                    "evidence_type": "adapter_observation",
                    "sdk_body": "not_captured",
                    "source": "workbench/main/requests",
                    "input_sections": [],
                }
            )
    for req in requests:
        if not req.get("node_id"):
            continue
        node = next(
            (n for n in nodes if req.get("node_id") in {n.get("node_id"), n.get("worker_id")}), None
        )
        if node:
            req["node_id"] = node["node_id"]
            node["started"] = True
    plan = p.obj(state.get("plan"))
    if plan.get("origin") == "planner":
        nodes.insert(
            0,
            {
                "node_id": "planner",
                "title": "Planner",
                "role": "planner",
                "state": plan.get("state"),
                "started": any(r.get("node_id") == "planner" for r in requests) or None,
                "source": "workbench/plan",
            },
        )
    context = [
        ref
        for view in p.rows(p.obj(state.get("context")).get("views"))
        for ref in _live_context(view, detail["run_id"])
    ]
    evidence = p.obj(state.get("evidence"))
    edges = p.rows(graph.get("edges"))
    for wave in rounds:
        for worker in p.rows(wave.get("workers")):
            edges.append(
                {
                    "kind": "delegation",
                    "source_node": "main",
                    "target_node": worker["worker_id"],
                    "round": wave.get("round_id"),
                    "source": "workbench/main/rounds",
                }
            )
    budget = p.obj(state.get("budget"))
    started_at, ended_at = run.get("started_at"), run.get("ended_at")
    duration = None
    if isinstance(started_at, str) and isinstance(ended_at, str):
        with suppress(ValueError):
            duration = max(
                0,
                (
                    datetime.fromisoformat(ended_at) - datetime.fromisoformat(started_at)
                ).total_seconds()
                * 1000,
            )
    public = evidence.get("tests")
    oracle = evidence.get("oracle")
    return {
        "schema_version": 1,
        "id": detail["run_id"],
        "run_id": detail["run_id"],
        "title": detail["run_id"],
        "task_id": None,
        "mode": run.get("mode"),
        "status": run.get("status"),
        "source_kind": obs.get("source_kind", "normal_run"),
        "history_kind": detail.get("history_kind"),
        "cursor": detail.get("cursor"),
        "execution": None,
        "config": run.get("profile_id"),
        "binding": None,
        "nodes": nodes,
        "edges": edges,
        "requests": requests,
        "request_count": len(requests)
        if (
            isinstance(main.get("requests"), list)
            or not str(run.get("mode")).startswith("main_")
            and isinstance(obs.get("requests"), list)
        )
        else None,
        "plan": plan,
        "rounds": rounds,
        "context": context,
        "actions": p.obj(state.get("actions")),
        "governance": p.obj(state.get("governance")),
        "sandbox": p.obj(state.get("sandbox")),
        "verification": {
            "public": public if public is not None else "N/A",
            "oracle": oracle if oracle is not None else "N/A",
        },
        "resources": {
            **budget,
            "prompt_tokens": budget.get("used_prompt_tokens"),
            "completion_tokens": budget.get("used_completion_tokens"),
            "duration_ms": duration,
            "standardized_usd": budget["estimated_cost_usd_micros"] / 1_000_000
            if budget.get("estimated_cost_usd_micros") is not None
            else None,
        },
        "timeline": [],
        "diagnostics": [],
        "limitations": [
            "Private goals, messages and tool arguments are not published.",
            "No SDK body capture on the Workbench adapter observation path.",
            "Main session details become visible after the existing session is saved.",
            "Unrecorded independent Oracle: N/A; absent observation: Unknown.",
        ],
        "sources": [{"id": "workbench", "kind": detail.get("history_kind")}],
    }


class Observability:
    def __init__(self, workbench: Workbench) -> None:
        self.workbench = workbench

    @staticmethod
    def cases() -> list[dict[str, Any]]:
        try:
            data = json.loads(p.bounded_file(DATA.parent, DATA.name, 4 * 1024 * 1024))
            if data["schema_version"] != 1 or not isinstance(data["cases"], list):
                raise ValueError("invalid catalog")
            ids = set()
            for case in data["cases"]:
                if case["id"] in ids or not str(case["id"]).startswith("replay-"):
                    raise ValueError("invalid case identity")
                ids.add(case["id"])
                nodes = {n["node_id"] for n in case["nodes"]}
                if len(nodes) != len(case["nodes"]):
                    raise ValueError("ambiguous nodes")
                for ref in case["context"]:
                    if (
                        ref["consumer"] not in nodes
                        or ref["scope"] != case["run_id"]
                        or p.digest(ref["digest"]) is None
                        or type(ref["version"]) is not int
                        or set(ref["stages"]) != set(STAGES)
                    ):
                        raise ValueError("invalid reference")
                if any(req["node_id"] not in nodes for req in case["requests"]):
                    raise ValueError("invalid request association")
            return data["cases"]
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise WorkbenchError(
                503, "evidence", "CATALOG_UNAVAILABLE", "Historical catalog is unavailable."
            ) from error

    def detail(self, run_id: str) -> dict[str, Any]:
        if p.identifier(run_id) != run_id:
            raise WorkbenchError(404, "evidence", "RUN_NOT_FOUND", "Run unavailable.")
        case = next((c for c in self.cases() if c["id"] == run_id), None)
        if case is not None:
            return deepcopy(case)
        if run_id.startswith("replay-"):
            raise WorkbenchError(404, "evidence", "RUN_NOT_FOUND", "Run unavailable.")
        return project_run(self.workbench.detail(run_id))

    def node(self, run_id: str, node_id: str) -> dict[str, Any]:
        run = self.detail(run_id)
        node = next((n for n in run["nodes"] if n["node_id"] == node_id), None)
        if node is None:
            raise WorkbenchError(404, "evidence", "NODE_NOT_FOUND", "Node unavailable in this run.")
        return {
            "run_id": run["run_id"],
            "node": node,
            "requests": [r for r in run["requests"] if r.get("node_id") == node_id],
            "context": [c for c in run["context"] if c.get("consumer") == node_id],
        }


def create_observability_router(workbench: Workbench) -> APIRouter:
    router = APIRouter(prefix="/api/workbench/v1/observe", route_class=WorkbenchRoute)
    service = Observability(workbench)

    @router.get("/runs")
    def runs() -> dict[str, Any]:
        history = [
            {
                k: c.get(k)
                for k in ("id", "run_id", "title", "mode", "status", "source_kind", "execution")
            }
            for c in service.cases()
        ]
        normal = [
            {
                "id": r["run_id"],
                "run_id": r["run_id"],
                "title": r["run_id"],
                "mode": r.get("mode"),
                "status": r.get("status"),
                "source_kind": "normal_run",
            }
            for r in workbench.list_runs(200, 0)["items"]
        ]
        return {"items": normal + history}

    @router.get("/guide")
    def guide() -> dict[str, Any]:
        return json.loads(p.bounded_file(GUIDE.parent, GUIDE.name, 256 * 1024))

    @router.get("/runs/{run_id}")
    def detail(run_id: str) -> dict[str, Any]:
        return service.detail(run_id)

    @router.get("/runs/{run_id}/nodes/{node_id}")
    def node(run_id: str, node_id: str) -> dict[str, Any]:
        return service.node(run_id, node_id)

    return router
