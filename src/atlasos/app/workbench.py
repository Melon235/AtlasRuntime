"""Loopback application adapter for the versioned Workbench API."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal
from urllib.parse import urlsplit

from anycode.types import LLMAdapter, OrchestratorEvent
from fastapi import APIRouter, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from atlasos.app import workbench_projection as project
from atlasos.app import workbench_result
from atlasos.app.coding import ScriptedAdapter
from atlasos.app.goal_sandbox import GoalSandboxOptions
from atlasos.app.main_driven import GoalRunOptions
from atlasos.app.replay import ReplayError, ReplayService
from atlasos.app.service import (
    DEFAULT_BUDGET_TOKENS,
    DEFAULT_MAIN_TURNS,
    DETERMINISTIC_MODEL,
    DETERMINISTIC_PROVIDER,
    MAIN_DIRECT,
    MAIN_DYNAMIC,
    ApplicationError,
    AtlasApplicationService,
    _pricing,
    _workflow,
)
from atlasos.app.workbench_projects import ProjectCatalog, ProjectInput, project_id
from atlasos.app.workspace import WorkspaceError, WorkspaceSeed
from atlasos.config import AtlasConfig, ContextConfig, PlacementConfig, ProviderConfig
from atlasos.integrations.deepseek import DeepSeekAdapter
from atlasos.metrics.models import InferenceObservation
from atlasos.planning import (
    ExplorerPrincipal,
    FrozenExecutionPlan,
    GraphCodingRun,
    HostPolicySnapshot,
    PlanError,
    PlannedExecutionAdapter,
    PlannedExecutionResult,
    PlannerConfig,
    PlanningRun,
    PlanRequest,
    RawPlanCandidate,
    RepositoryExplorer,
    RepoSnapshot,
)
from atlasos.planning.coding_oracle import GraphOracle
from atlasos.runtime import AtlasRuntime

if TYPE_CHECKING:
    from atlasos.app.tool_governance import MCPHost

Mode = Literal["static_dag", "planned_dag", "main_direct", "main_dynamic"]
TaskType = Literal["no_tools", "coding", "mcp"]

PREFIX = "/api/workbench/v1"
_MODELS: tuple[tuple[Mode, TaskType], ...] = (
    ("static_dag", "no_tools"),
    ("static_dag", "coding"),
    ("planned_dag", "no_tools"),
    ("planned_dag", "coding"),
    ("main_direct", "coding"),
    ("main_dynamic", "coding"),
    ("main_direct", "mcp"),
)
_BODY_LIMIT = 256 * 1024
_GRAPH_DIRECTORY = "graph"
_NEW_RUN = re.compile(r"wb-[a-f0-9]{24}")
_LOG = logging.getLogger(__name__)
AdapterFactory = Callable[[str], LLMAdapter]
MainOptions = Callable[[GoalRunOptions], GoalRunOptions]
BudgetLimit = Annotated[int, Field(ge=1, le=2_000_000, strict=True)]
Turns = Annotated[int, Field(ge=1, le=40, strict=True)]
Alias = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9_.:@-]+$")]


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    goal: str = Field(min_length=1, max_length=8000, pattern=r"\S")
    profile_id: Alias


class WorkflowIntent(Intent):
    mode: Literal["static_dag"]
    task_type: Literal["no_tools"]


class WithFixture(Intent):
    fixture_id: Alias
    project_commit: str | None = Field(default=None, pattern=r"^[a-f0-9]{40}$")
    budget_tokens: BudgetLimit = DEFAULT_BUDGET_TOKENS


class StaticGraphIntent(WithFixture):
    mode: Literal["static_dag"]
    task_type: Literal["no_tools", "coding"]
    graph: RawPlanCandidate


class PlannedIntent(WithFixture):
    mode: Literal["planned_dag"]
    task_type: Literal["no_tools", "coding"]


class MainIntent(WithFixture):
    mode: Literal["main_direct", "main_dynamic"]
    task_type: Literal["coding"]
    max_turns: Turns = DEFAULT_MAIN_TURNS


class MCPIntent(Intent):
    mode: Literal["main_direct"]
    task_type: Literal["mcp"]
    scenario: Alias = "read"
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    value: str = Field(default="Owner approved local task", min_length=1, max_length=80)

    @field_validator("arguments")
    @classmethod
    def bounded_arguments(cls, args: dict[str, JsonValue]) -> dict[str, JsonValue]:
        if len(json.dumps(args, allow_nan=False, ensure_ascii=False).encode()) > 16384:
            raise ValueError("MCP input exceeds limit")
        return args


class NewProject(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=64)


class MCPDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    decision: Literal["APPROVED", "REJECTED"]
    expected_version: int = Field(ge=0)


_INTENT = TypeAdapter(WorkflowIntent | StaticGraphIntent | PlannedIntent | MainIntent | MCPIntent)
RequestIntent = WorkflowIntent | StaticGraphIntent | PlannedIntent | MainIntent | MCPIntent


@dataclass(frozen=True)
class WorkbenchFixture:
    """A Host-pinned repository and the metadata the Host permits the API to disclose."""

    snapshot: RepoSnapshot
    write_paths: tuple[str, ...] = ()
    protected_paths: tuple[str, ...] = ()
    sandbox: GoalSandboxOptions | None = None
    oracle: GraphOracle | None = None
    public_evidence: bool = False
    disk_hard_quota_enforced: bool | None = None

    def __post_init__(self) -> None:
        approved = self.snapshot.tracked_files
        if not set(self.write_paths).union(self.protected_paths) <= approved or set(
            self.write_paths
        ).intersection(self.protected_paths):
            raise ValueError("Workbench fixture grants must be tracked and disjoint")


class FixtureDeclaration(BaseModel):
    """Configuration read only from a file selected by the local Host operator."""

    model_config = ConfigDict(extra="forbid")

    file_tools: bool = False
    id: Alias
    repository: Path
    commit_sha: str = Field(pattern=r"^[a-f0-9]{40}$")
    tracked_files: list[str] = Field(min_length=1, max_length=300)
    write_paths: list[str] = Field(default_factory=list, max_length=80)
    protected_paths: list[str] = Field(default_factory=list, max_length=80)
    public_evidence: bool = False


def read_workbench_fixture(
    file: Path, *, sandbox_enabled: bool, sandbox_image: str | None = None
) -> WorkbenchFixture:
    path = file.resolve(strict=True)
    data = FixtureDeclaration.model_validate_json(
        project.bounded_file(path.parent, path.name, _BODY_LIMIT)
    )
    repository = data.repository if data.repository.is_absolute() else path.parent / data.repository
    pin = RepoSnapshot.from_directory(
        repository,
        snapshot_id=data.id,
        commit_sha=data.commit_sha,
        tracked_files=data.tracked_files,
    )
    return WorkbenchFixture(
        pin,
        write_paths=tuple(data.write_paths),
        protected_paths=tuple(data.protected_paths),
        sandbox=GoalSandboxOptions(image=sandbox_image)
        if sandbox_enabled and (data.file_tools or data.write_paths)
        else None,
        public_evidence=data.public_evidence,
    )


@dataclass(frozen=True)
class WorkbenchProfile:
    """Immutable server choices. Requests can select a profile and propose a budget."""

    id: str
    mode: Mode
    task_type: TaskType
    label: str
    model: str = "deepseek-chat"
    fixture: WorkbenchFixture | None = None
    workspaces: tuple[str, ...] = ()
    adapter_factory: AdapterFactory | None = None
    main_options: MainOptions | None = None
    context_protocol: Literal["legacy", "unified_v1"] = "legacy"
    budget_default: int = DEFAULT_BUDGET_TOKENS
    budget_ceiling: int = 2_000_000
    turns_default: int = DEFAULT_MAIN_TURNS
    turns_ceiling: int = 40
    mcp_host: MCPHost | None = None

    project_name: str | None = None
    custom_graph: bool = False

    def __post_init__(self) -> None:
        if (
            (self.mode, self.task_type) not in _MODELS
            or project.identifier(self.id) is None
            or not 1 <= self.budget_default <= self.budget_ceiling <= 2_000_000
            or not 1 <= self.turns_default <= self.turns_ceiling <= 40
            or (self.is_graph and self.fixture is None and not self.project_name)
            or (
                self.is_graph
                and self.can_cancel
                and not self.project_name
                and (not self.fixture or self.fixture.sandbox is None)
            )
            or (self.task_type == "mcp" and self.mcp_host is None)
        ):
            raise ValueError("invalid Workbench profile")

    @property
    def is_graph(self) -> bool:
        return (
            self.mode == "planned_dag"
            or self.mode == "static_dag"
            and (self.task_type == "coding" or self.custom_graph)
        )

    @property
    def can_cancel(self) -> bool:
        return (
            self.mode in {"static_dag", "planned_dag"} and self.task_type == "coding"
        ) or self.mcp_host is not None

    @property
    def fixtures(self) -> tuple[str, ...]:
        return (self.fixture.snapshot.snapshot_id,) if self.fixture is not None else self.workspaces

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "project_name": self.project_name,
            "label": self.label,
            "mode": self.mode,
            "task_type": self.task_type,
            "fixtures": list(self.fixtures),
            "graph_required": self.mode == "static_dag" and self.is_graph,
            "design_paths": {
                "read": sorted(self.fixture.snapshot.tracked_files),
                "write": sorted(self.fixture.write_paths),
            }
            if self.fixture and self.fixture.public_evidence and self.task_type == "coding"
            else None,
            "budget_default": None
            if self.mode == "static_dag" and not self.is_graph
            else self.budget_default,
            "max_turns_default": self.turns_default
            if self.mode in {MAIN_DIRECT, MAIN_DYNAMIC}
            else None,
            "context_protocol": self.context_protocol,
            "model": self.model,
        }


class WorkbenchError(Exception):
    def __init__(
        self, status: int, category: str, code: str, message: str, *, field: str | None = None
    ) -> None:
        self.status = status
        self.body = {"error": project.safe_error(category, code, message, field)}
        super().__init__(code)


@dataclass
class ActiveRun:
    journal: project.RunJournal
    profile: WorkbenchProfile
    task: asyncio.Task[str] | None = None
    loop: asyncio.AbstractEventLoop | None = None
    cancel_receipt: dict[str, Any] | None = None
    project_input: ProjectInput | None = None


class Workbench:
    def __init__(
        self,
        service: AtlasApplicationService,
        replay: ReplayService,
        profiles: tuple[WorkbenchProfile, ...] | None,
        *,
        read_only: bool,
        fixtures: tuple[WorkbenchFixture, ...] = (),
        projects_root: Path | None = None,
    ) -> None:
        self.service = service
        self.replay_service = replay
        self.read_only = read_only
        self.projects = (
            ProjectCatalog(projects_root)
            if projects_root and not read_only and service.sandbox_enabled and profiles is None
            else None
        )
        configured = self.default_profiles(fixtures) if profiles is None else profiles
        self.profiles = {profile.id: profile for profile in configured}
        if len(self.profiles) != len(configured):
            raise ValueError("duplicate Workbench profile")
        self.active: dict[str, ActiveRun] = {}
        self.pending_mcp: dict[str, tuple[ActiveRun, MCPIntent]] = {}
        self.lock = threading.Lock()

    def default_profiles(
        self, fixtures: tuple[WorkbenchFixture, ...]
    ) -> tuple[WorkbenchProfile, ...]:
        deterministic = self.service.provider == DETERMINISTIC_PROVIDER
        model = DETERMINISTIC_MODEL if deterministic else "deepseek-chat"
        workspaces = tuple(
            dict.fromkeys(
                name
                for root in self.service.workspaces()["roots"]
                for name in root["workspaces"]
                if project.identifier(name) is not None
            )
        )[:100]
        defaults = (
            WorkbenchProfile(
                "workflow",
                "static_dag",
                "no_tools",
                "Research and review",
                model,
                adapter_factory=(lambda _: ScriptedAdapter([], [0])) if deterministic else None,
            ),
            WorkbenchProfile(
                "direct", "main_direct", "coding", "Direct coding", model, workspaces=workspaces
            ),
            WorkbenchProfile(
                "dynamic", "main_dynamic", "coding", "Dynamic coding", model, workspaces=workspaces
            ),
        )
        if deterministic:
            return defaults
        graph_profiles = []
        for fixture in fixtures:
            alias = fixture.snapshot.snapshot_id
            graph_profiles.append(
                WorkbenchProfile(
                    f"planned:{alias}",
                    "planned_dag",
                    "no_tools",
                    f"Plan · {alias}",
                    fixture=fixture,
                    context_protocol="unified_v1",
                )
            )
            graph_profiles.append(
                WorkbenchProfile(
                    f"static:{alias}",
                    "static_dag",
                    "no_tools",
                    f"Design · {alias}",
                    custom_graph=True,
                    fixture=fixture,
                    context_protocol="unified_v1",
                )
            )
            if fixture.sandbox is not None:
                for mode in ("static_dag", "planned_dag"):
                    graph_profiles.append(
                        WorkbenchProfile(
                            f"{mode}:{alias}",
                            mode,
                            "coding",
                            f"Governed coding · {alias}",
                            fixture=fixture,
                            context_protocol="unified_v1",
                        )
                    )
        return (*defaults, *graph_profiles)

    def _project_profile(self, mode: Mode, key: str, name: str) -> WorkbenchProfile:
        return WorkbenchProfile(
            f"project:{mode}:{key}",
            mode,
            "coding",
            name,
            model=DETERMINISTIC_MODEL
            if self.service.provider == DETERMINISTIC_PROVIDER
            else "deepseek-chat",
            workspaces=(key,),
            project_name=name,
            context_protocol="unified_v1" if mode.endswith("_dag") else "legacy",
        )

    def capabilities(self) -> dict[str, Any]:
        projects = self.projects.names() if self.projects else {}
        modes = []
        for mode, task_type in _MODELS:
            profiles = [
                profile
                for profile in self.profiles.values()
                if (profile.mode, profile.task_type) == (mode, task_type)
            ]
            if task_type == "coding" and (
                self.service.provider != DETERMINISTIC_PROVIDER or not mode.endswith("_dag")
            ):
                profiles.extend(
                    self._project_profile(mode, key, name) for key, name in projects.items()
                )
            enabled = not self.read_only and any(
                profile.fixtures
                or profile.mcp_host is not None
                or mode == "static_dag"
                and task_type == "no_tools"
                for profile in profiles
            )
            graph = mode in {"static_dag", "planned_dag"}
            governed = graph and task_type == "coding"
            features = {
                "launch": enabled,
                "host_graph": enabled and mode == "static_dag",
                "dag": graph,
                "planner": enabled and mode == "planned_dag",
                "delegation": enabled and mode == "main_dynamic",
                "web_cancel": enabled and (governed or task_type == "mcp"),
                "resume": False,
                "replay": True,
                "oracle": enabled
                and any(
                    profile.fixture and profile.fixture.oracle is not None for profile in profiles
                ),
            }
            modes.append(
                {
                    "mode": mode,
                    "task_type": task_type,
                    "profiles": [profile.public() for profile in profiles],
                    "features": [
                        {
                            "key": key,
                            "status": "SUPPORTED_WITH_CONDITIONS" if available else "NOT_SUPPORTED",
                            "reason_code": None
                            if available
                            else "PROFILE_UNAVAILABLE"
                            if not profiles
                            else "READ_ONLY"
                            if self.read_only and key == "launch"
                            else "UNSUPPORTED",
                        }
                        for key, available in features.items()
                    ],
                }
            )
        return {
            "schema_version": 1,
            "read_only": self.read_only,
            "modes": modes,
            "projects_enabled": self.projects is not None,
        }

    def _profile(self, intent: RequestIntent) -> WorkbenchProfile:
        profile = self.profiles.get(intent.profile_id)
        if (
            self.projects
            and isinstance(intent, WithFixture)
            and intent.task_type == "coding"
            and intent.profile_id == f"project:{intent.mode}:{intent.fixture_id}"
            and (
                self.service.provider != DETERMINISTIC_PROVIDER or not intent.mode.endswith("_dag")
            )
        ):
            name = self.projects.names().get(intent.fixture_id)
            if name is not None:
                profile = self._project_profile(intent.mode, intent.fixture_id, name)
        if profile is None or (intent.mode, intent.task_type) != (profile.mode, profile.task_type):
            raise WorkbenchError(
                422,
                "request",
                "PROFILE_UNAVAILABLE",
                "Choose an available Host profile.",
                field="profile_id",
            )
        if intent.mode == "static_dag" and profile.is_graph != isinstance(
            intent, StaticGraphIntent
        ):
            raise WorkbenchError(
                422,
                "request",
                "GRAPH_PROFILE_MISMATCH",
                "Choose a custom graph profile for a user-authored graph.",
            )
        if isinstance(intent, WithFixture):
            if intent.fixture_id not in profile.fixtures:
                raise WorkbenchError(
                    422,
                    "request",
                    "FIXTURE_UNAVAILABLE",
                    "Choose a fixture approved by the Host.",
                    field="fixture_id",
                )
            budget = (
                intent.budget_tokens
                if "budget_tokens" in intent.model_fields_set
                else profile.budget_default
            )
            if budget > profile.budget_ceiling:
                raise WorkbenchError(
                    422,
                    "request",
                    "BUDGET_LIMIT",
                    "Token budget exceeds the Host limit.",
                    field="budget_tokens",
                )
            intent.budget_tokens = budget
        if isinstance(intent, MainIntent):
            turns = (
                intent.max_turns
                if "max_turns" in intent.model_fields_set
                else profile.turns_default
            )
            if turns > profile.turns_ceiling:
                raise WorkbenchError(
                    422, "request", "TURN_LIMIT", "Turns exceed the Host limit.", field="max_turns"
                )
            intent.max_turns = turns
        if isinstance(intent, MCPIntent) and (
            profile.mcp_host is None
            or intent.scenario not in profile.mcp_host.scenario_tools
            or (
                profile.mcp_host.remote is not None
                and (
                    "scenario" not in intent.model_fields_set or "value" in intent.model_fields_set
                )
            )
            or (profile.mcp_host.remote is None and "arguments" in intent.model_fields_set)
        ):
            raise WorkbenchError(
                422, "request", "MCP_SCENARIO_UNAVAILABLE", "Unknown Host scenario."
            )
        return profile

    def project_seed(self, name: str) -> WorkspaceSeed:
        assert self.projects is not None
        try:
            return self.projects.seed(name)
        except (OSError, WorkspaceError) as exc:
            raise WorkbenchError(
                422,
                "request",
                "PROJECT_UNAVAILABLE",
                "Select a clean, supported Git project with committed files.",
            ) from exc

    def submit(self, intent: RequestIntent) -> dict[str, Any]:
        profile = self._profile(intent)
        seed = self.project_seed(profile.project_name) if profile.project_name else None
        if (
            isinstance(intent, WithFixture)
            and intent.project_commit
            and (not seed or intent.project_commit != seed.head)
        ):
            raise WorkbenchError(409, "request", "PROJECT_CHANGED", "Refresh the project version.")
        run_id = f"wb-{uuid.uuid4().hex[:24]}"
        root = self.service.runs_root / run_id
        prepared = None
        if seed:
            try:
                prepared = ProjectInput.freeze(seed, root)
            except WorkspaceError as exc:
                raise WorkbenchError(
                    409, "request", "PROJECT_CHANGED", "Refresh the project version."
                ) from exc
        else:
            root.mkdir(exist_ok=False)
        journal = project.RunJournal(root)
        run = ActiveRun(journal, profile, project_input=prepared)
        journal.append(
            "run",
            project.summary(
                run_id,
                mode=intent.mode,
                task_type=intent.task_type,
                profile_id=intent.profile_id,
                status="queued",
                cancel="available" if profile.can_cancel else "unavailable",
                created_at=project.now(),
            )
            | (
                {"project_name": seed.name, "project_commit": seed.head}
                if seed
                else {"project_name": intent.fixture_id}
                if isinstance(intent, WithFixture)
                else {}
            ),
        )
        snapshot = journal.detail()
        with self.lock:
            self.active[run_id] = run
        launch = threading.Thread(
            target=self._supervise, args=(run, intent), name=f"workbench-{run_id}", daemon=True
        )
        launch.start()
        return snapshot

    def _supervise(self, run: ActiveRun, intent: RequestIntent) -> None:
        try:
            asyncio.run(self._execute(run, intent))
        except Exception:
            _LOG.exception("Workbench could not persist outcome for %s", run.journal.run_id)
            with run.journal.changed:
                run.journal.corrupt = True
                run.journal.changed.notify_all()
        finally:
            with self.lock:
                if self.active.get(run.journal.run_id) is run:
                    self.active.pop(run.journal.run_id, None)

    async def _execute(self, run: ActiveRun, intent: RequestIntent) -> None:
        log = run.journal
        with log.changed:
            run.loop = asyncio.get_running_loop()
            task = asyncio.create_task(self._dispatch(run, intent))
            run.task = task
            if run.cancel_receipt is not None:
                task.cancel()
            else:
                log.append(
                    "run",
                    {
                        **log.detail()["state"]["run"],
                        "status": "running",
                        "started_at": log.detail()["state"]["run"].get("started_at")
                        or project.now(),
                    },
                )
        status = "failed"
        native = None
        error = None
        try:
            native = await task
            status = (
                "waiting_approval"
                if native == "waiting_approval"
                else "completed"
                if native == "succeeded"
                else "failed"
            )
            if status == "failed":
                state = log.detail()["state"]
                failed = next(
                    (
                        node
                        for node in project.rows(project.obj(state["graph"]).get("nodes"))
                        if node.get("state") == "failed" and node.get("reason_code")
                    ),
                    None,
                )
                code = failed["reason_code"] if failed else "RUNTIME_FAILED"
                error = self._runtime_error("worker", code)
        except asyncio.CancelledError:
            status = "cancelled"
        except PlanError as exc:
            state = log.detail()["state"]["plan"]
            category = "plan" if state and state["state"] != "frozen" else "worker"
            error = self._runtime_error(category, exc.reason_code)
            if category == "plan":
                log.append(
                    "plan", {**state, "state": "rejected", "diagnostics": [error]}, "planner"
                )
        except ApplicationError as exc:
            error = self._runtime_error("worker", self._application_code(exc))
        except Exception as exc:
            _LOG.warning("Workbench runtime failed for %s (%s)", log.run_id, type(exc).__name__)
            error = self._runtime_error("internal", "APPLICATION_ERROR")
        with self.lock, log.changed:
            run.task = None
            if (
                isinstance(intent, MCPIntent)
                and log.detail()["state"]["run"].get("cancel") == "requested"
                and status == "waiting_approval"
            ):
                status = "cancelled"
            if status == "waiting_approval" and isinstance(intent, MCPIntent):
                self.pending_mcp[log.run_id] = (run, intent)
            if run.profile.is_graph and run.profile.can_cancel and run.profile.fixture:
                self._project_graph_artifact(run)
            log.append(
                "run",
                {
                    **log.detail()["state"]["run"],
                    "status": status,
                    "native_status": native,
                    "cancel": "available" if status == "waiting_approval" else "closed",
                    "ended_at": None if status == "waiting_approval" else project.now(),
                    "error": error,
                },
                "execution_result",
            )

    @staticmethod
    def _application_code(exc: ApplicationError) -> str:
        name = re.sub(r"(?<!^)(?=[A-Z])", "_", type(exc).__name__).upper()
        return project.reason(name) or "APPLICATION_ERROR"

    @staticmethod
    def _runtime_error(category: str, raw: str | None) -> dict[str, Any]:
        code = project.reason(raw) or "RUNTIME_ERROR"
        if "BUDGET" in code:
            category = "budget"
        elif "CONTEXT" in code:
            category = "context"
        elif "SANDBOX" in code:
            category = "sandbox"
        elif "DENIED" in code and category != "context":
            category = "permission"
        return project.safe_error(category, code, "The runtime reported " + code + ".")

    def cancel(self, run_id: str) -> dict[str, Any]:
        candidate = self.active.get(run_id)
        if (
            run_id in self.pending_mcp
            or candidate is not None
            and candidate.profile.mcp_host is not None
        ):
            from atlasos.app.tool_governance import cancel

            return cancel(self, run_id)
        run = self.active.get(run_id)
        if run is None:
            journal = self._journal(run_id)
            if journal is not None and (receipt := journal.cancellation_receipt()) is not None:
                return receipt
            self.detail(run_id)
            raise WorkbenchError(
                409, "cancel", "CANCEL_UNAVAILABLE", "This run has no active cancellation handle."
            )
        log = run.journal
        with log.changed:
            if run.cancel_receipt:
                return run.cancel_receipt
            current = log.detail()["state"]["run"]
            if (
                not run.profile.can_cancel
                or current["status"] in project.TERMINAL
                or (current["status"] == "running" and (run.task is None or run.task.done()))
            ):
                raise WorkbenchError(
                    409, "cancel", "CANCEL_UNAVAILABLE", "This run cannot be cancelled."
                )
            event = log.append("run", {**current, "cancel": "requested"})
            run.cancel_receipt = {
                "run_id": run_id,
                "status": "requested",
                "cursor": event["event_id"],
            }
            if run.loop is not None and run.task is not None:
                run.loop.call_soon_threadsafe(run.task.cancel)
            return run.cancel_receipt

    def _adapter(self, profile: WorkbenchProfile, agent: str) -> LLMAdapter:
        if profile.adapter_factory is not None:
            return profile.adapter_factory(agent)
        return DeepSeekAdapter.from_env()

    async def _dispatch(self, run: ActiveRun, intent: RequestIntent) -> str:
        run.journal.append(
            "observations",
            {
                "source_kind": "offline_substitute"
                if (
                    run.profile.adapter_factory is not None
                    or run.profile.mcp_host is not None
                    or self.service.provider == DETERMINISTIC_PROVIDER
                )
                else "normal_run",
                "requests": [],
            },
            "observation_origin",
        )
        if isinstance(intent, MCPIntent):
            from atlasos.app.tool_governance import execute

            return await execute(self, run, intent)
        if isinstance(intent, WorkflowIntent):
            return await self._workflow(run, intent)
        if isinstance(intent, MainIntent):
            return await self._main(run, intent)
        return await self._graph(run, intent)

    async def _workflow(self, run: ActiveRun, intent: WorkflowIntent) -> str:
        from atlasos.app.observability import WorkbenchRequests, observe_adapter

        log = run.journal
        profile = run.profile
        workflow = _workflow(intent.goal.strip())
        graph = {
            "nodes": [
                project.default_node(
                    task.task_id, task.title, final=task.task_id == workflow.tasks[-1].task_id
                )
                for task in workflow.tasks
            ],
            "edges": [
                project.edge(previous, task.task_id)
                for task in workflow.tasks
                for previous in task.depends_on
            ],
        }
        log.append("graph", graph, "workflow_hook")

        requests = WorkbenchRequests(
            log, profile.model, synthetic=profile.adapter_factory is not None
        )
        pricing = (
            _pricing()
            if profile.model == "deepseek-chat" and profile.adapter_factory is None
            else None
        )

        def adapters(agent: str, on_call: Callable[[InferenceObservation], None]) -> LLMAdapter:
            if profile.adapter_factory is not None:
                adapter = profile.adapter_factory(agent)
            else:
                # A hidden SDK retry would not have its own attempt/usage observation.
                adapter = DeepSeekAdapter.from_env(on_call=on_call, max_retries=0)
            return observe_adapter(adapter, requests, agent)

        runtime = AtlasRuntime(
            AtlasConfig(
                provider=ProviderConfig(model=profile.model),
                context=ContextConfig(
                    policy="task_scoped",
                    renderer="stable_deterministic",
                    protocol=profile.context_protocol,
                ),
                placement=PlacementConfig(policy="bypass"),
                pricing=pricing,
            ),
            runs_root=log.run_dir / "atlas",
            adapter_factory=adapters,
            repo_root=self.service.repo_root,
            event_hook=self._progress(log, {task.title: task.task_id for task in workflow.tasks}),
        )
        result = await runtime.run(workflow, experiment="workbench", persist=True)
        observed = {task.task_id: task for task in result.tasks}
        current = log.detail()["state"]["graph"]
        for node in current["nodes"]:
            task = observed.get(node["node_id"])
            if task is not None:
                node.update(
                    state=project.node_status(task.status),
                    worker_id=project.identifier(task.agent),
                    duration_ms=round(task.duration_ms) if task.duration_ms is not None else None,
                    result_available=task.output is not None,
                    granted_tools=[],
                )
        log.append("graph", current, "execution_result")
        log.append(
            "budget",
            project.workflow_budget(
                result.inference_records, sum(requests.counts().values()), pricing
            ),
            "budget",
        )
        protocol = profile.context_protocol
        views = None
        if protocol == "unified_v1" and result.context_evidence:
            views = [
                view
                for key, raw in result.context_evidence.items()
                if (view := project.context_view(key, key, raw, None, allow_refs=False)) is not None
            ]
        log.append("context", {"protocol": protocol, "views": views}, "context_metadata")
        workbench_result.save(log.run_dir, result.final_output)
        return result.status

    @staticmethod
    def _progress(
        log: project.RunJournal, titles: dict[str, str]
    ) -> Callable[[OrchestratorEvent], None]:
        aliases: dict[str, str] = {}

        def on_progress(event: OrchestratorEvent) -> None:
            if event.type != "task_start":
                # AnyCode completion precedes the governed adapter's final evidence.
                return
            task = event.data
            node_id = titles.get(getattr(task, "title", ""))
            raw_id = project.identifier(getattr(task, "id", None) or event.task)
            if node_id and raw_id:
                aliases[raw_id] = node_id
            node_id = node_id or aliases.get(event.task or "")
            if node_id is None:
                return
            with log.changed:
                graph = log.detail()["state"]["graph"]
                if graph is None:
                    return
                for node in graph["nodes"]:
                    if node["node_id"] == node_id and node["state"] == "waiting":
                        node["state"] = "running"
                        log.append("graph", graph, "workflow_hook", task_id=node_id)
                        return

        return on_progress

    async def _graph(self, run: ActiveRun, intent: StaticGraphIntent | PlannedIntent) -> str:
        from atlasos.app.observability import WorkbenchRequests, observe_adapter

        log = run.journal
        profile = run.profile
        requests = WorkbenchRequests(
            log, profile.model, synthetic=profile.adapter_factory is not None
        )

        def observed_adapter(agent: str) -> LLMAdapter:
            return observe_adapter(self._adapter(profile, agent), requests, agent)

        fixture = profile.fixture
        if run.project_input:
            seed = run.project_input.seed
            # Only approved files enter the sandbox, including its Git history.
            directory = log.run_dir / "workspace"
            pin = await asyncio.to_thread(
                RepoSnapshot.from_directory,
                directory,
                snapshot_id=intent.fixture_id,
                commit_sha=run.project_input.commit,
                tracked_files=seed.tracked_files,
            )
            fixture = WorkbenchFixture(
                pin,
                write_paths=seed.write_scope,
                sandbox=GoalSandboxOptions(image=self.service.sandbox_image),
            )
            run.profile = replace(profile, fixture=fixture)
        assert fixture is not None
        pin = fixture.snapshot
        origin = "host_candidate" if isinstance(intent, StaticGraphIntent) else "planner"
        plan_state = {
            "state": "preparing",
            "origin": origin,
            "plan_digest": None,
            "proposal_nodes": None,
            "diagnostics": [],
            "snapshot_commit": pin.commit_sha,
            "snapshot_tree": pin.tree_sha,
        }
        log.append("plan", plan_state)
        explorer = RepositoryExplorer(
            snapshot=pin, principal=ExplorerPrincipal("host:workbench", log.run_id, pin.snapshot_id)
        )
        # Share the approved snapshot inventory with the Planner through the existing catalog.
        if isinstance(intent, PlannedIntent):
            await asyncio.to_thread(explorer.list_files)
        request = PlanRequest(
            run_id=log.run_id,
            user_goal=intent.goal.strip(),
            repo_snapshot=pin.to_ref(),
            host_policy_snapshot=HostPolicySnapshot(
                allowed_read_paths=tuple(sorted(pin.tracked_files)),
                allowed_write_paths=fixture.write_paths if profile.can_cancel else (),
                max_write_nodes=1 if profile.can_cancel else 0,
            ),
        )
        graph_run = None
        planning_run = None
        if profile.can_cancel:
            assert fixture.sandbox is not None
            graph_run = GraphCodingRun(
                request,
                explorer=explorer,
                limit_tokens=intent.budget_tokens,
                run_dir=log.run_dir / _GRAPH_DIRECTORY,
                sandbox=fixture.sandbox,
                protected_paths=fixture.protected_paths,
            )
            if isinstance(intent, StaticGraphIntent):
                log.append("plan", {**plan_state, "state": "validating"})
                plan = await asyncio.to_thread(
                    graph_run.prepare_static, intent.graph, model=profile.model
                )
            else:
                log.append("plan", {**plan_state, "state": "proposing"}, "planner")
                plan = await graph_run.prepare_planned(
                    planner_adapter=observed_adapter("planner"),
                    model=profile.model,
                    planner_config=PlannerConfig(model=profile.model),
                )
        else:
            planning_run = PlanningRun(
                request, explorer=explorer, limit_tokens=intent.budget_tokens
            )
            if isinstance(intent, StaticGraphIntent):
                log.append("plan", {**plan_state, "state": "validating"})
                plan = await asyncio.to_thread(
                    planning_run.freeze_static, intent.graph, model=profile.model
                )
            else:
                log.append("plan", {**plan_state, "state": "proposing"}, "planner")
                proposal = await planning_run.propose(
                    adapter=observed_adapter("planner"), config=PlannerConfig(model=profile.model)
                )
                if proposal.candidate is not None:
                    plan_state["proposal_nodes"] = [
                        node.node_id for node in proposal.candidate.nodes
                    ]
                    log.append("plan", {**plan_state, "state": "proposal_received"}, "planner")
                log.append("budget", project.budget(planning_run.budget_snapshot()), "budget")
                log.append("plan", {**plan_state, "state": "compiling"}, "planner")
                plan = await asyncio.to_thread(planning_run.freeze, model=profile.model)
        log.append(
            "plan",
            {**plan_state, "state": "frozen", "plan_digest": plan.plan_digest},
            "frozen_plan",
        )
        log.append("graph", self._frozen_graph(plan, fixture.public_evidence), "frozen_plan")
        progress = self._progress(log, {node.title: node.node_id for node in plan.nodes})

        def factory(agent: str) -> LLMAdapter:
            return observed_adapter(agent)

        if graph_run is not None:
            result = await graph_run.execute(
                plan, worker_adapter_factory=factory, oracle=fixture.oracle, on_progress=progress
            )
            seal = result.seal
            files = (
                [seal.patch_path, *(seal.candidate_root / p for p in seal.changed_paths)]
                if seal
                else []
            )
            workbench_result.save(log.run_dir, result.execution.final_output, files)
            self._project_graph_result(run, result.execution)
            return result.execution.status
        assert planning_run is not None
        execution = await PlannedExecutionAdapter().run(
            plan,
            run=planning_run,
            adapter_factory=factory,
            on_progress=progress,
        )
        workbench_result.save(log.run_dir, execution.final_output)
        self._project_graph_result(run, execution)
        return execution.status

    @staticmethod
    def _frozen_graph(plan: FrozenExecutionPlan, public_evidence: bool) -> dict[str, Any]:
        nodes = []
        for item in plan.nodes:
            node = project.default_node(
                item.node_id, item.node_id, final=item.node_id == plan.final_node
            )
            node.update(
                profile_alias=item.profile_alias,
                granted_tools=list(item.allowed_tools),
                output_ports=[port.port_name for port in item.output_ports],
                read_paths=list(item.read_paths) if public_evidence else None,
                write_paths=list(item.write_paths) if public_evidence else None,
            )
            nodes.append(node)
        edges = [project.edge(edge.source_node, edge.target_node) for edge in plan.execution_edges]
        edges += [
            project.edge(
                binding.producer_node,
                binding.consumer_node,
                source_kind=binding.source_kind,
                input_slot=binding.input_slot,
                output_port=binding.output_port,
                required=binding.required,
            )
            for binding in plan.context_bindings
        ]
        return {"nodes": nodes, "edges": edges}

    @staticmethod
    def _project_graph_result(run: ActiveRun, result: PlannedExecutionResult) -> None:
        log = run.journal
        graph = log.detail()["state"]["graph"]
        views = []
        for node in graph["nodes"]:
            record = result.nodes.get(node["node_id"])
            if record is None:
                continue
            node.update(
                state=project.node_status(record.status, record.reason_code),
                worker_id=project.identifier(record.agent_id),
                reason_code=project.reason(record.reason_code),
                blocked_by=list(record.blocked_by),
                published_ports=list(record.published_ports),
                result_available=record.output is not None and record.status == "completed",
            )
            view = project.context_view(
                record.node_id,
                record.agent_id,
                record.context_evidence,
                record.first_adapter_request,
                allow_refs=bool(run.profile.fixture and run.profile.fixture.public_evidence),
            )
            if view is not None:
                views.append(view)
        log.append("graph", graph, "execution_result")
        log.append(
            "context", {"protocol": "unified_v1", "views": views or None}, "context_metadata"
        )
        log.append("budget", project.budget(result.budget), "budget")

    def _project_graph_artifact(self, run: ActiveRun) -> None:
        log = run.journal
        fixture = run.profile.fixture
        assert fixture is not None
        try:
            raw = project.obj(
                json.loads(
                    project.bounded_file(
                        log.run_dir / _GRAPH_DIRECTORY, "graph-run.json", 16 * 1024 * 1024
                    )
                )
            )
        except (OSError, ValueError):
            raw = {}
        if raw.get("run_id") != log.run_id:
            current = log.detail()["state"]
            if project.obj(current["plan"]).get("state") == "frozen":
                log.append(
                    "limitations",
                    [project.limitation("evidence", "unavailable", "GRAPH_EVIDENCE_UNAVAILABLE")],
                )
            return
        graph = log.detail()["state"]["graph"]
        observed = project.obj(raw.get("execution"))
        if graph and observed:
            for node in graph["nodes"]:
                item = project.obj(observed.get(node["node_id"]))
                if item:
                    node.update(
                        state=project.node_status(item.get("status"), item.get("reason_code")),
                        worker_id=project.identifier(item.get("agent_id") or item.get("worker_id")),
                        reason_code=project.reason(item.get("reason_code")),
                    )
            log.append("graph", graph, "execution_result")
        seal = project.obj(raw.get("seal"))
        patch = None
        patch_digest = project.digest(seal.get("patch_digest"))
        if patch_digest:
            availability = "redacted"
            size = None
            if fixture.public_evidence:
                try:
                    _, size = project.patch_content(
                        log.run_dir / _GRAPH_DIRECTORY, patch_digest, fixture.write_paths
                    )
                    availability = "available"
                except (OSError, UnicodeError):
                    availability = "unavailable"
            patch = {
                "artifact_id": "workspace-patch",
                "kind": "patch",
                "availability": availability,
                "digest": patch_digest if fixture.public_evidence else None,
                "size_bytes": size,
                "label": "Workspace patch",
                "seal_id": patch_digest if fixture.public_evidence else None,
            }
        log.append("budget", project.budget(raw.get("budget")), "budget")
        log.append(
            "sandbox",
            project.sandbox(
                raw.get("sandbox"),
                cleanup=raw.get("cleanup"),
                snapshot=raw.get("snapshot"),
                ownership_digest=raw.get("ownership_digest"),
                graph=graph,
                disk_hard_quota_enforced=fixture.disk_hard_quota_enforced,
            ),
            "sandbox",
        )
        log.append(
            "actions",
            project.action_projection(
                raw.get("actions"),
                raw.get("ledger"),
                artifact=seal if patch is not None else None,
                allow_paths=fixture.public_evidence,
            ),
            "tool_audit",
        )
        log.append(
            "evidence",
            project.verification(
                raw.get("verification"),
                independent=True,
                semantic=raw.get("semantically_verified"),
                patch=patch,
                patch_produced=raw.get("patch_status") != "not_produced",
            ),
            "oracle",
        )
        limitations = []
        if raw.get("trajectory_failures"):
            limitations.append(
                project.limitation("actions", "partial", "TRAJECTORY_RECORDING_FAILED")
            )
        if not fixture.public_evidence:
            limitations.append(
                project.limitation("context", "redacted", "PRIVATE_CONTEXT_METADATA")
            )
        if fixture.disk_hard_quota_enforced is False:
            limitations.append(
                project.limitation(
                    "sandbox", "unsupported", "PER_SANDBOX_DISK_HARD_QUOTA_NOT_ENFORCED"
                )
            )
        if limitations:
            log.append("limitations", limitations)

    async def _main(self, run: ActiveRun, intent: MainIntent) -> str:
        from atlasos.app.observability import reported_usage

        log = run.journal
        record = await asyncio.to_thread(
            self.service.run_workbench_main,
            log.run_id,
            intent.goal.strip(),
            mode=intent.mode,
            workspace=run.project_input.seed.name if run.project_input else intent.fixture_id,
            project_input=run.project_input,
            budget_tokens=intent.budget_tokens,
            max_turns=intent.max_turns,
            options=run.profile.main_options,
        )
        session = project.obj(record.session)
        if session:
            main = project.obj(session.get("main"))
            files = await asyncio.to_thread(workbench_result.main_files, log.run_dir, session)
            workbench_result.save(log.run_dir, main.get("output"), files)
            dynamic_data = project.obj(session.get("dynamic_context"))
            renders = project.obj(dynamic_data.get("renders"))
            observations = []
            first_requests: dict[str, dict[str, Any]] = {}
            for value in project.rows(project.obj(session.get("model_requests")).get("records"))[
                :500
            ]:
                row = project.obj(value)
                key = project.identifier(row.get("request_id"))
                if key is None:
                    continue
                usage = project.obj(row.get("usage")) if row.get("usage_reported") is True else {}
                phase = row.get("phase")
                raw_status = str(row.get("status", "")).lower()
                req_status = {
                    "succeeded": "completed",
                    "completed": "completed",
                    "failed": "failed",
                    "started": "observed",
                    "cancelled": "failed",
                }.get(raw_status, "unknown")
                observed_context = project.obj(row.get("context_input"))
                metadata = project.obj(row.get("request_metadata"))
                usage_fields = reported_usage(usage)
                worker = project.identifier(observed_context.get("worker_id"))
                prompt_count = usage_fields["input_tokens"]
                completion_count = project.count(
                    usage.get("completion_tokens", usage.get("output_tokens"))
                )
                if worker is not None:
                    first_requests.setdefault(
                        worker, {"request_id": key, "input_tokens": prompt_count}
                    )
                observations.append(
                    {
                        "request_id": key,
                        "agent_id": project.identifier(row.get("agent")),
                        "task_id": project.identifier(metadata.get("task_id")),
                        "role": metadata.get("role")
                        if metadata.get("role") in {"main", "worker", "planner"}
                        else None,
                        "transport": phase if phase in {"chat", "stream"} else None,
                        "status": req_status,
                        "prompt_tokens": prompt_count,
                        "completion_tokens": completion_count,
                        "cache_hit_tokens": usage_fields["cache_hit_tokens"],
                        "cache_miss_tokens": usage_fields["cache_miss_tokens"],
                    }
                )
            rounds = None
            if intent.mode == MAIN_DYNAMIC and session.get("delegation") is not None:
                rounds = self._rounds(log.run_id, session, dynamic_data)
            final_output = project.obj(session.get("final_output"))
            log.append(
                "main",
                {
                    "main_id": project.identifier(main.get("worker_id")),
                    "requests": observations if "model_requests" in session else None,
                    "rounds": rounds,
                    **(
                        {
                            "final_output": {
                                key: project.identifier(final_output.get(key))
                                for key in ("kind", "version", "validation")
                            }
                        }
                        if final_output
                        else {}
                    ),
                },
                "main_session",
            )
            context = {"protocol": "unified_v1" if dynamic_data else "legacy", "views": None}
            if renders:
                context["views"] = [
                    view
                    for worker, raw in list(renders.items())[:100]
                    if project.identifier(worker)
                    and (
                        view := project.context_view(
                            worker, worker, raw, first_requests.get(worker), allow_refs=False
                        )
                    )
                    is not None
                ]
            log.append("context", context, "context_metadata")
            log.append(
                "budget",
                project.budget(session.get("budget"), metrics=session.get("metrics")),
                "budget",
            )
            log.append("sandbox", project.sandbox(session.get("sandbox")), "sandbox")
            log.append("evidence", self._main_verification(session), "public_tests")
            self._main_actions(log, session)
            execution_ready = session.get("execution_succeeded") is True
            final_output_ready = not final_output or final_output.get("validation") == "passed"
            return "succeeded" if execution_ready and final_output_ready else "failed"
        if record.failure_class:
            raise ApplicationError("Main execution produced no session.")
        return "failed"

    @staticmethod
    def _rounds(
        run_id: str, session: dict[str, Any], dynamic_data: dict[str, Any]
    ) -> list[dict[str, Any]]:
        renders = project.obj(dynamic_data.get("renders"))
        outputs = project.obj(dynamic_data.get("handoff_bindings"))
        rounds = []
        for value in project.rows(project.obj(session.get("delegation")).get("batches"))[:100]:
            batch = project.obj(value)
            ordinal = project.count(batch.get("round"))
            if not ordinal:
                continue
            workers = []
            parents: set[str] = set()
            for item in project.rows(batch.get("children"))[:50]:
                child = project.obj(item)
                worker = project.identifier(child.get("worker_id"))
                if worker is None:
                    continue
                native = str(child.get("status", "")).lower()
                state = {
                    "succeeded": "completed",
                    "completed": "completed",
                    "running": "running",
                    "failed": "failed",
                    "cancelled": "cancelled",
                    "skipped": "skipped",
                    "rejected": "skipped",
                    "timeout": "failed",
                }.get(native, "unknown")
                render = project.obj(renders.get(worker))
                parent = project.identifier(render.get("parent_task_id"))
                if parent:
                    parents.add(parent)
                selected = [
                    project.opaque_identity(run_id, handoff, prefix="handoff")
                    for entry in project.rows(render.get("main_selection"))
                    if (handoff := project.identifier(project.obj(entry).get("handoff_id")))
                ]
                published = project.identifier(project.obj(outputs.get(worker)).get("handoff_id"))
                workers.append(
                    {
                        "worker_id": worker,
                        "parent_id": parent,
                        "profile_alias": project.identifier(child.get("profile_id")),
                        "state": state,
                        "reason_code": project.reason(child.get("stop_reason")),
                        "granted_tools": None,
                        "objective_summary": None,
                        "background_status": "redacted",
                        "selected_ref_ids": selected if render else None,
                        "handoff_ids": [
                            project.opaque_identity(run_id, published, prefix="handoff")
                        ]
                        if published
                        else None,
                    }
                )
            rounds.append(
                {
                    "round_id": f"round-{ordinal}",
                    "parent_id": next(iter(parents)) if len(parents) == 1 else None,
                    "decision": project.identifier(batch.get("route")),
                    "workers": workers,
                }
            )
        return rounds

    @staticmethod
    def _main_verification(session: dict[str, Any]) -> dict[str, Any]:
        public = project.obj(session.get("public_tests"))
        observations = project.rows(public.get("runs"))
        raw: dict[str, Any] = {}
        if observations:
            last = project.obj(observations[-1])
            status = {"PASS": "passed", "FAIL": "failed", "ERROR": "inconclusive"}.get(
                str(last.get("status")), "unknown"
            )
            exit_code = last.get("exit_code")
            raw = {
                "tests": status
                if status in {"passed", "failed", "not_run", "inconclusive"}
                else "unknown",
                "test_exit_code": exit_code,
            }
        elif public.get("status") == "NOT_CONFIGURED":
            raw = {"tests": "not_run"}
        return project.verification(raw, independent=False)

    @staticmethod
    def _main_actions(log: project.RunJournal, session: dict[str, Any]) -> None:
        runtime_id = f"goal-{log.run_id}"
        if session.get("run_id") == runtime_id:
            root = log.run_dir / runtime_id
            calls = project.main_call_evidence(root, runtime_id)
            ledger = project.main_ledger_evidence(root, runtime_id)
            if calls is not None or ledger is not None:
                projected = project.action_projection(None, ledger)
                log.append(
                    "actions",
                    {
                        "calls": calls[:500] if calls is not None else None,
                        "ledger": project.obj(projected).get("ledger"),
                    },
                    "tool_audit",
                )
                return
        # The Main result supplies ordered tool names, without an authorization or action identity.
        tools = project.obj(session.get("main")).get("tool_calls")
        if isinstance(tools, list):
            calls = [
                {
                    "tool_call_id": f"main-call-{index}",
                    "worker_id": project.identifier(
                        project.obj(session.get("main")).get("worker_id")
                    ),
                    "tool": tool,
                    "operation": None,
                    "decision": "unknown",
                    "reason_code": None,
                    "action_id": None,
                    "event_source": "transcript",
                }
                for index, tool in enumerate(tools[:500], 1)
                if project.identifier(tool)
            ]
            log.append("actions", {"calls": calls, "ledger": None}, "main_session")

    @staticmethod
    def _check_run_id(run_id: str) -> None:
        if project.identifier(run_id) is None or run_id in {".", ".."}:
            raise WorkbenchError(404, "unavailable", "RUN_UNAVAILABLE", "The run is unavailable.")

    def _journal(self, run_id: str) -> project.RunJournal | None:
        self._check_run_id(run_id)
        active = self.active.get(run_id)
        if active is not None:
            return active.journal
        pending = self.pending_mcp.get(run_id)
        if pending is not None:
            return pending[0].journal
        if _NEW_RUN.fullmatch(run_id) is None:
            return None
        try:
            return project.RunJournal.load(self.service.runs_root / run_id)
        except OSError:
            return None

    def _legacy(self, run_id: str) -> dict[str, Any]:
        source = None
        try:
            raw = project.bounded_file(self.service.runs_root / run_id, "run.json", 1024 * 1024)
            source = project.obj(json.loads(raw))
            if source.get("run_id") != run_id:
                source = None
        except (OSError, ValueError):
            pass
        if source is None:
            try:
                source = self.replay_service.summary_of(run_id)
            except ReplayError as exc:
                raise WorkbenchError(
                    404, "unavailable", "RUN_UNAVAILABLE", "The run is unavailable."
                ) from exc
        state = project.empty_state()
        status = self._legacy_status(source.get("status"))
        run_mode = source.get("mode")
        mode = {"workflow": "static_dag", MAIN_DIRECT: MAIN_DIRECT, MAIN_DYNAMIC: MAIN_DYNAMIC}.get(
            str(run_mode)
        )
        legacy = project.summary(
            run_id,
            mode=mode,
            status=status,
            created_at=project.safe_timestamp(source.get("created_at")),
        )
        legacy["legacy_mode"] = project.identifier(run_mode)
        legacy["task_type"] = "no_tools" if mode == "static_dag" else "coding" if mode else None
        state["run"] = legacy
        state["limitations"] = [
            project.limitation("timeline", "unavailable", "LEGACY_SNAPSHOT_ONLY")
        ]
        return {
            "schema_version": 1,
            "run_id": run_id,
            "cursor": project.opaque_identity(run_id, "snapshot", prefix="legacy") + ":0",
            "sequence": 0,
            "history_kind": "legacy_snapshot",
            "state": state,
        }

    @staticmethod
    def _legacy_status(raw: Any) -> str:
        status = str(raw).lower()
        if status in project.TERMINAL:
            return status
        return {"succeeded": "completed", "running": "unknown", "submitted": "unknown"}.get(
            status, "unknown"
        )

    def detail(self, run_id: str) -> dict[str, Any]:
        journal = self._journal(run_id)
        if journal is None:
            return self._legacy(run_id)
        snapshot = journal.detail()
        state = snapshot["state"]
        if journal.corrupt or (
            run_id not in self.active
            and run_id not in self.pending_mcp
            and project.obj(state["run"]).get("status") not in project.TERMINAL
        ):
            interrupted = state["run"] or project.summary(run_id)
            if interrupted["status"] not in project.TERMINAL:
                state["run"] = {**interrupted, "status": "interrupted", "cancel": "closed"}
            if state["sandbox"] and state["sandbox"]["cleanup"] != "destroyed":
                state["sandbox"]["cleanup"] = "unknown"
            state["limitations"].append(
                project.limitation(
                    "timeline",
                    "partial",
                    "JOURNAL_INCOMPLETE" if journal.corrupt else "RUN_OWNER_UNAVAILABLE",
                )
            )
            snapshot.update(
                history_kind="legacy_snapshot",
                sequence=0,
                cursor=project.opaque_identity(run_id, "snapshot", prefix="legacy") + ":0",
            )
        return snapshot

    def list_runs(self, limit: int, offset: int) -> dict[str, Any]:
        index: dict[str, dict[str, Any]] = {}
        for path in self.service.runs_root.iterdir():
            if not (path / project.JOURNAL).is_file() and not (path / "run.json").is_file():
                continue
            try:
                summary = self.detail(path.name)["state"]["run"]
            except WorkbenchError:
                continue
            if summary:
                index[path.name] = summary
        for row in self.replay_service.summaries():
            run_key = project.identifier(row.get("run_key"))
            legacy_id = project.identifier(row.get("run_id"))
            if run_key and run_key not in index and legacy_id not in index:
                index[run_key] = self._legacy(run_key)["state"]["run"]
        ordered = sorted(
            index.values(),
            key=lambda item: (item["created_at"] or "", item["run_id"]),
            reverse=True,
        )
        stop = offset + limit
        return {"items": ordered[offset:stop], "next_offset": stop if stop < len(ordered) else None}

    def replay(
        self, run_id: str, after: str | None, through: str | None, limit: int
    ) -> dict[str, Any]:
        detail = self.detail(run_id)
        if detail["history_kind"] == "legacy_snapshot":
            if (after and after != detail["cursor"]) or (through and through != detail["cursor"]):
                raise project.CursorConflict("snapshot cursor differs")
            return {
                "baseline": detail,
                "through": detail["cursor"],
                "events": [],
                "next_after": None,
            }
        journal = self._journal(run_id)
        assert journal is not None
        return journal.replay(after, through or detail["cursor"], limit)

    def artifact(self, run_id: str, artifact_id: str) -> dict[str, Any]:
        detail = self.detail(run_id)
        state = detail["state"]
        evidence = project.obj(state["evidence"])
        artifact = next(
            (
                item
                for item in project.rows(evidence.get("artifacts"))
                if item.get("artifact_id") == artifact_id
                and item.get("availability") == "available"
            ),
            None,
        )
        if artifact_id == "workspace-patch" and artifact is not None and artifact.get("digest"):
            allowed = tuple(
                {
                    path
                    for node in project.rows(project.obj(state["graph"]).get("nodes"))
                    for path in project.rows(node.get("write_paths"))
                }
            )
            try:
                payload, _ = project.patch_content(
                    self.service.runs_root / run_id / _GRAPH_DIRECTORY, artifact["digest"], allowed
                )
                return {"artifact": artifact, "format": "unified_diff", "text": payload}
            except (OSError, UnicodeError):
                pass
        if artifact is not None:
            area = {"test_summary": "tests", "oracle_summary": "oracle"}.get(artifact.get("kind"))
            details = project.obj(evidence.get(area)) if area else {}
            if details.get("artifact_id") == artifact_id:
                return {
                    "artifact": artifact,
                    "format": "safe_summary",
                    "text": project.summary_text(details),
                }
        raise WorkbenchError(
            404, "unavailable", "ARTIFACT_UNAVAILABLE", "The artifact is unavailable."
        )

    def stream(self, run_id: str, cursor: str | None) -> StreamingResponse:
        if cursor is None:
            raise WorkbenchError(422, "request", "CURSOR_REQUIRED", "Start from the run snapshot.")
        journal = self._journal(run_id)
        if journal is None or self.detail(run_id)["history_kind"] != "journal":
            raise project.CursorConflict("stream is unavailable for this snapshot")
        start = journal.validate_cursor(cursor)

        async def frames() -> AsyncIterator[str]:
            sequence = start
            while True:
                events, terminal, corrupt = await asyncio.to_thread(journal.wait, sequence, 15.0)
                for event in events:
                    data = json.dumps(event, ensure_ascii=False)
                    yield f"id: {event['event_id']}\nevent: workbench\ndata: {data}\n\n"
                    sequence = event["sequence"]
                if corrupt:
                    yield 'event: reset\ndata: {"reason_code":"JOURNAL_INCOMPLETE"}\n\n'
                    return
                if terminal and not events:
                    return
                if not events:
                    yield ": heartbeat\n\n"

        return StreamingResponse(
            frames(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )


def local_origin(request: Request) -> None:
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")
    try:
        parsed = urlsplit("//" + host)
        local = parsed.hostname in {"127.0.0.1", "localhost", "::1"} and (
            not parsed.username
            and not parsed.password
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
        )
        peer = ip_address(request.client.host) if request.client is not None else None
        if isinstance(peer, IPv6Address) and peer.ipv4_mapped is not None:
            peer = peer.ipv4_mapped
        local = local and peer is not None and peer.is_loopback
    except ValueError:
        local = False
    if (
        not local
        or (origin is not None and origin != f"{request.url.scheme}://{host}")
        or (request.headers.get("sec-fetch-site") == "cross-site")
    ):
        raise WorkbenchError(
            403, "permission", "LOCAL_ORIGIN_REQUIRED", "Use the local Workbench origin."
        )


class WorkbenchRoute(APIRoute):
    def get_route_handler(self) -> Callable[..., Any]:
        handle = super().get_route_handler()

        async def guarded(request: Request) -> Any:
            try:
                local_origin(request)
                response = await handle(request)
                response.headers.setdefault("Cache-Control", "no-store")
                return response
            except WorkbenchError as exc:
                return JSONResponse(
                    exc.body, status_code=exc.status, headers={"Cache-Control": "no-store"}
                )
            except RequestValidationError:
                error = project.safe_error(
                    "request", "INVALID_QUERY", "The request parameters are invalid."
                )
                return JSONResponse({"error": error}, status_code=422)
            except project.CursorConflict:
                error = project.safe_error(
                    "request", "CURSOR_UNAVAILABLE", "Load a fresh run snapshot."
                )
                return JSONResponse({"error": error}, status_code=409)
            except project.InvalidCursor:
                error = project.safe_error(
                    "request", "INVALID_CURSOR", "The supplied cursor is invalid."
                )
                return JSONResponse({"error": error}, status_code=422)
            except OSError:
                error = project.safe_error(
                    "unavailable", "STORAGE_UNAVAILABLE", "Run evidence is temporarily unavailable."
                )
                return JSONResponse({"error": error}, status_code=503)

        return guarded


def create_workbench_router(workbench: Workbench) -> APIRouter:
    router = APIRouter(prefix=PREFIX, route_class=WorkbenchRoute)

    def require_writer() -> None:
        if workbench.read_only:
            raise WorkbenchError(
                403, "permission", "READ_ONLY", "This Workbench is configured for replay."
            )

    @router.get("/capabilities")
    def capabilities() -> dict[str, Any]:
        return workbench.capabilities()

    @router.post("/projects", status_code=201)
    def create_project(body: NewProject) -> dict[str, str]:
        require_writer()
        if workbench.projects is None:
            raise WorkbenchError(403, "permission", "PROJECTS_DISABLED", "Projects are disabled.")
        try:
            with workbench.lock:
                workbench.projects.create(body.name)
        except FileExistsError as exc:
            raise WorkbenchError(
                409, "request", "PROJECT_EXISTS", "Project already exists."
            ) from exc
        except WorkspaceError as exc:
            raise WorkbenchError(
                422, "request", "INVALID_PROJECT", "Check the project name and repository."
            ) from exc
        return {"id": project_id(body.name), "name": body.name}

    @router.get("/projects/{key}")
    def project_info(key: str) -> dict[str, Any]:
        name = workbench.projects.names().get(key) if workbench.projects else None
        if name is None:
            raise WorkbenchError(404, "request", "PROJECT_UNAVAILABLE", "Unknown project.")
        seed = workbench.project_seed(name)
        return {
            "name": name,
            "commit": seed.head,
            "read": seed.tracked_files,
            "write": seed.write_scope,
        }

    @router.get("/mcp")
    def mcp_catalog() -> dict[str, Any]:
        return {
            "read_only": workbench.read_only,
            "profiles": [
                {
                    "id": p.id,
                    "label": p.label,
                    "servers": sorted(p.mcp_host.grants),
                    "scenarios": sorted(p.mcp_host.scenario_tools),
                    "transport": "streamable-http" if p.mcp_host.remote else "stdio",
                    **(
                        {
                            "tools": [
                                {
                                    "name": t.name,
                                    "decision": t.decision,
                                    "description": t.description,
                                }
                                for t in p.mcp_host.remote.tools
                                if t.decision != "DENY"
                            ]
                        }
                        if p.mcp_host.remote
                        else {}
                    ),
                    "authority": "Host configuration; server descriptions do not grant access",
                }
                for p in workbench.profiles.values()
                if p.mcp_host is not None
            ],
        }

    @router.get("/runs/{run_id}/approvals/{approval_id}/review")
    def mcp_review(run_id: str, approval_id: str) -> JSONResponse:
        require_writer()
        from atlasos.app.tool_governance import remote_review

        return JSONResponse(
            remote_review(workbench, run_id, approval_id), headers={"Cache-Control": "no-store"}
        )

    @router.post("/runs/{run_id}/approvals/{approval_id}")
    def mcp_decision(run_id: str, approval_id: str, body: MCPDecision) -> dict[str, Any]:
        require_writer()
        from atlasos.app.tool_governance import resolve

        return resolve(workbench, run_id, approval_id, body.decision, body.expected_version)

    @router.get("/runs")
    def listing(
        limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0
    ) -> dict[str, Any]:
        return workbench.list_runs(limit, offset)

    @router.post("/runs", status_code=202)
    async def submit(request: Request) -> dict[str, Any]:
        require_writer()
        if (
            request.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            raise WorkbenchError(
                422, "request", "INVALID_CONTENT_TYPE", "Send an application/json request."
            )
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > _BODY_LIMIT:
                raise WorkbenchError(
                    413, "request", "BODY_TOO_LARGE", "The run request is too large."
                )
            body.extend(chunk)
        try:
            intent = _INTENT.validate_json(body)
        except ValidationError as exc:
            issues = exc.errors(include_input=False, include_url=False)
            field = next(
                (
                    str(item["loc"][1])
                    for item in issues
                    if len(item["loc"]) > 1 and item["type"] != "literal_error"
                ),
                None,
            )
            raise WorkbenchError(
                422,
                "request",
                "INVALID_RUN_REQUEST",
                "Check the selected mode and its fields.",
                field=field,
            ) from exc
        return await asyncio.to_thread(workbench.submit, intent)

    @router.get("/runs/{run_id}")
    def detail(run_id: str) -> dict[str, Any]:
        return workbench.detail(run_id)

    @router.get("/runs/{run_id}/result")
    def result(run_id: str) -> dict[str, Any]:
        # Public replay stays metadata-only. The local execution UI owns the deliverables.
        require_writer()
        if workbench._journal(run_id) is None:
            raise WorkbenchError(404, "unavailable", "RUN_UNAVAILABLE", "No local run result.")
        return workbench_result.load(workbench.service.runs_root / run_id)

    @router.post("/runs/{run_id}/cancel", status_code=202)
    def cancel(run_id: str) -> dict[str, Any]:
        require_writer()
        return workbench.cancel(run_id)

    @router.get("/runs/{run_id}/stream")
    def stream(run_id: str, request: Request, after: str | None = None) -> StreamingResponse:
        return workbench.stream(run_id, request.headers.get("last-event-id") or after)

    @router.get("/runs/{run_id}/replay")
    def replay(
        run_id: str,
        after: str | None = None,
        through: str | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> dict[str, Any]:
        return workbench.replay(run_id, after, through, limit)

    @router.get("/runs/{run_id}/artifacts/{artifact_id}")
    def artifacts(run_id: str, artifact_id: str) -> dict[str, Any]:
        return workbench.artifact(run_id, artifact_id)

    return router
