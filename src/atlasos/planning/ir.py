"""Plan Schema / IR v1 and Frozen Execution Plan data structures.

The model-facing ``RawPlanCandidate`` schema enforces strict unknown-field rejection
(``extra="forbid"``), bounded collections, and complete absence of execution authority fields
(no ``AgentConfig``, tool schemas, commands, absolute paths, permissions, budget caps, or
provider credentials).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import Annotated, Any, Literal

from anycode.core.orchestrator import TaskSpec
from anycode.types import AgentConfig
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from atlasos.planning.strict_json import MAX_JSON_BYTES

PLAN_SCHEMA_VERSION = "plan-ir-v1"
PLAN_COMPILER_VERSION = "plan-compiler-v3"
PLANNED_CONTEXT_LAYOUT_VERSION = "unified_v1"
PLANNED_CONTEXT_POLICY_ID = "atlas-planned-dag-context-v1"
OUTPUT_PORTS_ENVELOPE_KEY = "ports"

MAX_PLAN_NODES = 16
MAX_EXECUTION_EDGES = 64
MAX_CONTEXT_BINDINGS = 64
MAX_OUTPUT_PORTS_PER_NODE = 8
MAX_EVIDENCE_HANDLES_PER_NODE = 16
MAX_WORKSPACE_PATHS_PER_NODE = 16
MAX_CAPABILITIES_PER_NODE = 8

PORTABLE_ID_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
SLOT_ID_PATTERN = r"^[a-z][a-z0-9_]*$"
PROFILE_ALIAS_PATTERN = r"^[a-z][a-z0-9_]*$"

_PORTABLE_ID_RE = re.compile(PORTABLE_ID_PATTERN)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

OutputPortValueType = Literal["text", "markdown", "json", "diff_summary"]
OutputProtocol = Literal["raw", "json", "ports_envelope"]
BindingExpectedType = Literal["text", "markdown", "json", "diff_summary", "evidence"]


class PlanError(ValueError):
    """Base error for Phase 2B planning, validation, compilation, and execution gates."""

    def __init__(self, message: str, *, reason_code: str = "PLAN_ERROR") -> None:
        super().__init__(message)
        self.reason_code = reason_code


class FrozenPlanDriftError(PlanError):
    """Raised when a frozen plan fails integrity or Host-envelope binding verification."""

    def __init__(self, message: str, *, reason_code: str = "FROZEN_PLAN_DRIFT") -> None:
        super().__init__(message, reason_code=reason_code)


def canonical_json_bytes(payload: Any) -> bytes:
    """Serialize *payload* into deterministic canonical UTF-8 JSON bytes."""

    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )


def canonical_sha256(payload: Any) -> str:
    """Lowercase SHA-256 hex digest of canonical JSON bytes."""

    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


class WorkspaceIntentSpec(BaseModel):
    """Declarative relative-path workspace intent proposed by the planner (never an ACL grant)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["read_only", "write_paths"] = "read_only"
    paths: tuple[str, ...] = Field(default=(), max_length=MAX_WORKSPACE_PATHS_PER_NODE)
    read_paths: tuple[str, ...] = Field(default=(), max_length=MAX_WORKSPACE_PATHS_PER_NODE)


class OutputPortSpec(BaseModel):
    """Typed output port declared on a plan node."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    port_name: str = Field(min_length=1, max_length=64, pattern=SLOT_ID_PATTERN)
    value_type: OutputPortValueType = "markdown"
    description: str = Field(default="", max_length=400)


class PlanNodeSpec(BaseModel):
    """One proposed node inside ``RawPlanCandidate``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node_id: str = Field(min_length=1, max_length=64, pattern=PORTABLE_ID_PATTERN)
    title: str = Field(min_length=1, max_length=120)
    objective: str = Field(min_length=1, max_length=4000)
    profile_alias: str = Field(min_length=1, max_length=64, pattern=PROFILE_ALIAS_PATTERN)
    requested_capabilities: tuple[str, ...] = Field(
        default=(), max_length=MAX_CAPABILITIES_PER_NODE
    )
    workspace_intent: WorkspaceIntentSpec = Field(default_factory=WorkspaceIntentSpec)
    output_ports: tuple[OutputPortSpec, ...] = Field(
        default=(), max_length=MAX_OUTPUT_PORTS_PER_NODE
    )
    output_protocol: OutputProtocol | None = Field(
        default=None,
        description=(
            "Worker reply format. Defaults to raw for one text or markdown port, json for one "
            "JSON port, and ports_envelope for multiple ports. Select ports_envelope explicitly "
            "to wrap a single port. Leave unset when no ports are declared."
        ),
    )
    expected_deliverable: str = Field(default="markdown", min_length=1, max_length=400)
    evidence_handles: tuple[str, ...] = Field(default=(), max_length=MAX_EVIDENCE_HANDLES_PER_NODE)

    @field_validator("title", "objective", "expected_deliverable")
    @classmethod
    def _non_blank_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("value must not be blank")
        return stripped


class ExecutionEdgeSpec(BaseModel):
    """Ordering edge: ``target_node`` waits for ``source_node`` terminal success."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_node: str = Field(min_length=1, max_length=64, pattern=PORTABLE_ID_PATTERN)
    target_node: str = Field(min_length=1, max_length=64, pattern=PORTABLE_ID_PATTERN)


class ContextContract(BaseModel):
    """Optional limits on the delivered value of one producer binding."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    required_fields: tuple[
        Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")], ...
    ] = Field(default=(), max_length=32, description="Required top-level JSON object keys.")
    max_bytes: int | None = Field(default=None, strict=True, ge=1, le=MAX_JSON_BYTES)

    @model_validator(mode="after")
    def _validate_constraints(self) -> ContextContract:
        if not self.required_fields and self.max_bytes is None:
            raise ValueError("a delivery contract requires at least one constraint")
        if len(set(self.required_fields)) != len(self.required_fields):
            raise ValueError("required fields must be unique")
        return self


class ContextBindingSpec(BaseModel):
    """Explicit data dependency targeting a consumer input slot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    consumer_node: str = Field(min_length=1, max_length=64, pattern=PORTABLE_ID_PATTERN)
    input_slot: str = Field(min_length=1, max_length=64, pattern=SLOT_ID_PATTERN)
    source_kind: Literal["evidence_ref", "producer_port", "task_output"]
    evidence_id: str | None = Field(default=None, min_length=1, max_length=128)
    producer_node: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=PORTABLE_ID_PATTERN
    )
    output_port: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=SLOT_ID_PATTERN
    )
    expected_type: BindingExpectedType = "markdown"
    cardinality: Literal["single"] = "single"
    required: bool = Field(default=True, strict=True)
    contract: ContextContract | None = Field(
        default=None,
        description="Optional producer output limits. Omit for evidence or unconstrained inputs.",
    )

    @model_validator(mode="after")
    def _validate_source_fields(self) -> ContextBindingSpec:
        if self.contract is not None:
            if self.source_kind == "evidence_ref":
                raise ValueError("evidence_ref cannot declare a delivery contract")
            if self.contract.required_fields and self.expected_type != "json":
                raise ValueError("required_fields requires a JSON binding")
        if self.source_kind == "evidence_ref":
            if not self.evidence_id:
                raise ValueError("evidence_ref binding requires evidence_id")
            if self.producer_node is not None or self.output_port is not None:
                raise ValueError("evidence_ref binding must not set producer_node or output_port")
        elif self.source_kind == "task_output":
            if not self.producer_node:
                raise ValueError("task_output binding requires producer_node")
            if self.evidence_id is not None or self.output_port is not None:
                raise ValueError("task_output binding must not set evidence_id or output_port")
        else:
            if not self.producer_node or not self.output_port:
                raise ValueError("producer_port binding requires producer_node and output_port")
            if self.evidence_id is not None:
                raise ValueError("producer_port binding must not set evidence_id")
        return self


def json_task_producers(bindings: tuple[ContextBindingSpec, ...]) -> frozenset[str]:
    """Producers whose whole reply is consumed as JSON, independent of named ports."""
    return frozenset(
        b.producer_node
        for b in bindings
        if b.source_kind == "task_output" and b.expected_type == "json" and b.producer_node
    )


class RawPlanCandidate(BaseModel):
    """Untrusted Plan IR v1 proposal returned by the LLM Planner."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["plan-ir-v1"] = PLAN_SCHEMA_VERSION
    nodes: tuple[PlanNodeSpec, ...] = Field(min_length=1, max_length=MAX_PLAN_NODES)
    execution_edges: tuple[ExecutionEdgeSpec, ...] = Field(
        default=(), max_length=MAX_EXECUTION_EDGES
    )
    context_bindings: tuple[ContextBindingSpec, ...] = Field(
        default=(), max_length=MAX_CONTEXT_BINDINGS
    )
    final_node: str = Field(min_length=1, max_length=64, pattern=PORTABLE_ID_PATTERN)


PlanProposal = RawPlanCandidate


class RepoSnapshotRef(BaseModel):
    """Host-pinned immutable repository snapshot identity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_id: str = Field(min_length=1, max_length=128)
    commit_sha: str = Field(min_length=1, max_length=128)
    manifest_digest: str = Field(min_length=64, max_length=64)
    workspace_root: str = "/workspace/project"

    @field_validator("manifest_digest")
    @classmethod
    def _validate_digest(cls, value: str) -> str:
        if not _SHA256_RE.match(value):
            raise ValueError("manifest_digest must be a lowercase SHA-256 hex digest")
        return value


class HostPolicySnapshot(BaseModel):
    """Host-owned immutable planning and compilation policy bounds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_id: str = Field(default="atlas-planning-policy-v1", min_length=1, max_length=128)
    policy_revision: str = Field(default="1", min_length=1, max_length=64)
    workspace_root: str = "/workspace/project"
    allowed_profiles: tuple[str, ...] = Field(
        default=("research_worker", "coding_worker", "data_worker", "general_worker"),
        min_length=1,
    )
    max_nodes: int = Field(default=8, ge=1, le=MAX_PLAN_NODES)
    max_depth: int = Field(default=6, ge=1, le=MAX_PLAN_NODES)
    max_fanout: int = Field(default=4, ge=1, le=MAX_PLAN_NODES)
    max_concurrency: int = Field(default=4, ge=1, le=MAX_PLAN_NODES)
    max_execution_edges: int = Field(default=32, ge=0, le=MAX_EXECUTION_EDGES)
    max_context_bindings: int = Field(default=32, ge=0, le=MAX_CONTEXT_BINDINGS)
    max_evidence_refs: int = Field(default=8, ge=0, le=MAX_EVIDENCE_HANDLES_PER_NODE)
    max_output_ports: int = Field(default=4, ge=0, le=MAX_OUTPUT_PORTS_PER_NODE)
    # D06: v1 Planned DAG allows at most one write node across the entire graph.
    max_write_nodes: int = Field(default=1, ge=0, le=1)
    allowed_read_paths: tuple[str, ...] | None = None
    allowed_write_paths: tuple[str, ...] | None = None
    # D07: repair defaults to disabled (0). At most 1 bounded structural repair if enabled.
    allow_repair: bool = False
    max_repairs: int = Field(default=0, ge=0, le=1)
    planner_sub_budget_tokens: int | None = Field(default=None, ge=1)
    min_execution_reserve_tokens: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _validate_policy(self) -> HostPolicySnapshot:
        if not self.allow_repair and self.max_repairs > 0:
            raise ValueError("max_repairs must be 0 when allow_repair is False")
        if len(set(self.allowed_profiles)) != len(self.allowed_profiles):
            raise ValueError("allowed_profiles must be unique")
        return self


class PlanRequest(BaseModel):
    """Host-authored planning request."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(min_length=1, max_length=128)
    user_goal: str = Field(min_length=1, max_length=8000)
    repo_snapshot: RepoSnapshotRef
    host_policy_snapshot: HostPolicySnapshot = Field(default_factory=HostPolicySnapshot)
    profile_catalog_revision: str = Field(default="default-v1", min_length=1, max_length=64)

    @field_validator("run_id", "user_goal")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("value must not be blank")
        return value


class EvidenceRef(BaseModel):
    """Pinned read-only repository observation produced by ``RepositoryExplorer``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_id: str = Field(min_length=1, max_length=128)
    snapshot_id: str = Field(min_length=1, max_length=128)
    snapshot_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    path: str = Field(min_length=1, max_length=512)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    content_sha256: str = Field(min_length=64, max_length=64)
    excerpt: str
    byte_length: int = Field(ge=0)
    kind: Literal["file_slice", "directory_listing", "search_match"]

    @model_validator(mode="after")
    def _validate_evidence(self) -> EvidenceRef:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        if not _SHA256_RE.match(self.content_sha256):
            raise ValueError("content_sha256 must be lowercase SHA-256")
        expected = hashlib.sha256(self.excerpt.encode("utf-8")).hexdigest()
        if expected != self.content_sha256 or len(self.excerpt.encode("utf-8")) != self.byte_length:
            raise ValueError("content_sha256 does not match excerpt UTF-8 bytes")
        return self


class ValidationDiagnostic(BaseModel):
    """Deterministic diagnostic entry emitted by ``PlanValidator``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    field_path: str
    node_id: str | None = None
    edge_id: str | None = None
    message: str


class ValidationReport(BaseModel):
    """Ordered report emitted by ``PlanValidator``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    valid: bool
    diagnostics: tuple[ValidationDiagnostic, ...] = ()


class ValidatedNodeInfo(BaseModel):
    """Host-resolved node metadata produced by ``PlanValidator``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node: PlanNodeSpec
    granted_capabilities: tuple[str, ...]
    normalized_read_paths: tuple[str, ...] = ()
    normalized_write_paths: tuple[str, ...]
    wave_level: int = Field(ge=0)


class ValidatedPlan(BaseModel):
    """Normalized, Host-validated plan ready for compilation and freezing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request: PlanRequest
    candidate: RawPlanCandidate
    catalog_digest: str
    nodes: tuple[ValidatedNodeInfo, ...]
    execution_edges: tuple[ExecutionEdgeSpec, ...]
    context_bindings: tuple[ContextBindingSpec, ...]
    scheduler_edges: tuple[ExecutionEdgeSpec, ...]
    pinned_evidence: dict[str, EvidenceRef]
    report: ValidationReport

    def node_info(self, node_id: str) -> ValidatedNodeInfo:
        for item in self.nodes:
            if item.node.node_id == node_id:
                return item
        raise KeyError(node_id)


class FrozenPlanNode(BaseModel):
    """Immutable compiled node bound to a Host ``WorkerProfile`` and system prompt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    node_id: str
    title: str
    objective: str
    agent_id: str
    profile_alias: str
    granted_capabilities: tuple[str, ...]
    workspace_intent_mode: Literal["read_only", "write_paths"]
    read_paths: tuple[str, ...] = ()
    write_paths: tuple[str, ...]
    output_ports: tuple[OutputPortSpec, ...]
    output_protocol: OutputProtocol | None
    expected_deliverable: str = "markdown"
    evidence_handles: tuple[str, ...]
    wave_level: int
    system_prompt: str
    system_prompt_sha256: str
    allowed_tools: tuple[str, ...]
    max_turns: int


class PlanProvenance(BaseModel):
    """Host run-envelope provenance recorded alongside the frozen plan."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    host_principal: str
    repair_count: int = Field(ge=0, le=1)
    compiler_version: str = PLAN_COMPILER_VERSION
    context_layout_version: str = PLANNED_CONTEXT_LAYOUT_VERSION
    placement_policy: str = "bypass"


@dataclass(frozen=True)
class FrozenTaskSpec:
    """Immutable execution row produced by the legacy workflow lowering."""

    title: str
    description: str
    assignee: str
    depends_on: tuple[str, ...]


@dataclass(frozen=True)
class FrozenExecutionPlan:
    """Canonical Host execution data, with no live AnyCode objects."""

    schema_version: str
    compiler_version: str
    context_layout_version: str
    request: PlanRequest
    catalog_digest: str
    team_name: str
    model: str
    provider: str
    max_tokens: int
    nodes: tuple[FrozenPlanNode, ...]
    task_specs: tuple[FrozenTaskSpec, ...]
    execution_edges: tuple[ExecutionEdgeSpec, ...]
    context_bindings: tuple[ContextBindingSpec, ...]
    scheduler_edges: tuple[ExecutionEdgeSpec, ...]
    final_node: str
    pinned_evidence: Mapping[str, EvidenceRef]
    provenance: PlanProvenance
    canonical_json: str = ""
    plan_digest: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "pinned_evidence", MappingProxyType(dict(self.pinned_evidence)))

    @property
    def run_id(self) -> str:
        return self.request.run_id

    @property
    def snapshot_id(self) -> str:
        return self.request.repo_snapshot.snapshot_id

    @property
    def snapshot_digest(self) -> str:
        return self.request.repo_snapshot.manifest_digest

    @property
    def policy_id(self) -> str:
        return self.request.host_policy_snapshot.policy_id

    @property
    def policy_revision(self) -> str:
        return self.request.host_policy_snapshot.policy_revision

    @property
    def catalog_revision(self) -> str:
        return self.request.profile_catalog_revision

    @property
    def placement_policy(self) -> str:
        return self.provenance.placement_policy

    def execution_specs(self) -> tuple[list[TaskSpec], list[AgentConfig]]:
        # AnyCode mutates scheduler-owned objects. Every call creates an isolated copy.
        tasks = [
            TaskSpec(spec.title, spec.description, spec.assignee, list(spec.depends_on))
            for spec in self.task_specs
        ]
        agents = [
            AgentConfig(
                name=node.agent_id,
                model=self.model,
                provider=self.provider,
                system_prompt=node.system_prompt,
                tools=list(node.allowed_tools),
                max_turns=node.max_turns,
                max_tokens=self.max_tokens,
            )
            for node in self.nodes
        ]
        return tasks, agents

    def node(self, node_id: str) -> FrozenPlanNode:
        for item in self.nodes:
            if item.node_id == node_id:
                return item
        raise KeyError(node_id)

    def node_by_title(self, title: str) -> FrozenPlanNode:
        for item in self.nodes:
            if item.title == title:
                return item
        raise KeyError(title)

    def canonical_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "compiler_version": self.compiler_version,
            "context_layout_version": self.context_layout_version,
            "request": self.request.model_dump(mode="json"),
            "catalog_digest": self.catalog_digest,
            "team_name": self.team_name,
            "model": self.model,
            "provider": self.provider,
            "max_tokens": self.max_tokens,
            "task_specs": [asdict(spec) for spec in self.task_specs],
            "provenance": self.provenance.model_dump(mode="json"),
            "nodes": [node.model_dump(mode="json") for node in self.nodes],
            "execution_edges": [edge.model_dump(mode="json") for edge in self.execution_edges],
            "context_bindings": [
                binding.model_dump(
                    mode="json", exclude={"contract"} if binding.contract is None else None
                )
                for binding in self.context_bindings
            ],
            "scheduler_edges": [edge.model_dump(mode="json") for edge in self.scheduler_edges],
            "final_node": self.final_node,
            "pinned_evidence": {
                key: self.pinned_evidence[key].model_dump(mode="json")
                for key in sorted(self.pinned_evidence)
            },
        }

    def verify_integrity(
        self,
        *,
        expected_request: PlanRequest | None = None,
        expected_catalog_digest: str | None = None,
        expected_run_id: str | None = None,
        expected_snapshot_id: str | None = None,
        expected_snapshot_digest: str | None = None,
        expected_policy_id: str | None = None,
        expected_policy_revision: str | None = None,
        expected_catalog_revision: str | None = None,
    ) -> None:
        """Fail closed if canonical JSON, SHA-256 digest, edge union, or Host bindings drifted."""

        if expected_request is not None:
            if self.request.repo_snapshot != expected_request.repo_snapshot:
                raise FrozenPlanDriftError(
                    "snapshot identity drifted", reason_code="SNAPSHOT_DRIFT"
                )
            if self.request.host_policy_snapshot != expected_request.host_policy_snapshot:
                raise FrozenPlanDriftError("Host policy drifted", reason_code="POLICY_DRIFT")
            if self.request.profile_catalog_revision != expected_request.profile_catalog_revision:
                raise FrozenPlanDriftError("Catalog revision drifted", reason_code="CATALOG_DRIFT")
            if self.request != expected_request:
                raise FrozenPlanDriftError("Host request drifted", reason_code="REQUEST_MISMATCH")
        if expected_catalog_digest is not None and self.catalog_digest != expected_catalog_digest:
            raise FrozenPlanDriftError("Catalog content drifted", reason_code="CATALOG_DRIFT")

        if self.schema_version != PLAN_SCHEMA_VERSION:
            raise FrozenPlanDriftError(
                f"unexpected plan schema_version {self.schema_version!r}",
                reason_code="SCHEMA_VERSION_MISMATCH",
            )
        if self.compiler_version != PLAN_COMPILER_VERSION:
            raise FrozenPlanDriftError(
                f"unexpected plan compiler_version {self.compiler_version!r}",
                reason_code="COMPILER_VERSION_MISMATCH",
            )
        if expected_run_id is not None and self.run_id != expected_run_id:
            raise FrozenPlanDriftError(
                f"frozen plan run_id {self.run_id!r} does not match {expected_run_id!r}",
                reason_code="RUN_ID_MISMATCH",
            )
        if expected_snapshot_id is not None and self.snapshot_id != expected_snapshot_id:
            raise FrozenPlanDriftError(
                f"frozen plan snapshot_id {self.snapshot_id!r} != {expected_snapshot_id!r}",
                reason_code="SNAPSHOT_DRIFT",
            )
        if (
            expected_snapshot_digest is not None
            and self.snapshot_digest != expected_snapshot_digest
        ):
            raise FrozenPlanDriftError(
                "frozen plan snapshot_digest does not match pinned repository snapshot",
                reason_code="SNAPSHOT_DRIFT",
            )
        if expected_policy_id is not None and self.policy_id != expected_policy_id:
            raise FrozenPlanDriftError(
                f"frozen plan policy_id {self.policy_id!r} != {expected_policy_id!r}",
                reason_code="POLICY_DRIFT",
            )
        if (
            expected_policy_revision is not None
            and self.policy_revision != expected_policy_revision
        ):
            raise FrozenPlanDriftError(
                f"frozen plan policy_revision {self.policy_revision!r} "
                f"!= {expected_policy_revision!r}",
                reason_code="POLICY_DRIFT",
            )
        if (
            expected_catalog_revision is not None
            and self.catalog_revision != expected_catalog_revision
        ):
            raise FrozenPlanDriftError(
                f"frozen plan catalog_revision {self.catalog_revision!r} "
                f"!= {expected_catalog_revision!r}",
                reason_code="CATALOG_DRIFT",
            )

        expected_edges = sorted(
            {
                *((edge.source_node, edge.target_node) for edge in self.execution_edges),
                *(
                    (binding.producer_node, binding.consumer_node)
                    for binding in self.context_bindings
                    if binding.source_kind in ("producer_port", "task_output")
                    and binding.producer_node is not None
                ),
            }
        )
        actual_edges = sorted((edge.source_node, edge.target_node) for edge in self.scheduler_edges)
        if actual_edges != expected_edges:
            raise FrozenPlanDriftError(
                "frozen scheduler_edges do not match execution_edges union context producer edges",
                reason_code="SCHEDULER_EDGE_DRIFT",
            )

        recomputed_bytes = canonical_json_bytes(self.canonical_payload())
        recomputed_json = recomputed_bytes.decode("utf-8")
        if recomputed_json != self.canonical_json:
            raise FrozenPlanDriftError(
                "frozen plan canonical_json does not match payload",
                reason_code="PLAN_TAMPERED",
            )
        recomputed_digest = hashlib.sha256(recomputed_bytes).hexdigest()
        if recomputed_digest != self.plan_digest:
            raise FrozenPlanDriftError(
                "frozen plan digest verification failed",
                reason_code="PLAN_TAMPERED",
            )
        if self.provenance.run_id != self.run_id:
            raise FrozenPlanDriftError(
                "frozen plan provenance run_id mismatch",
                reason_code="PROVENANCE_MISMATCH",
            )
        for node in self.nodes:
            if not _PORTABLE_ID_RE.match(node.node_id):
                raise FrozenPlanDriftError(
                    f"invalid node_id {node.node_id!r} in frozen plan",
                    reason_code="PLAN_TAMPERED",
                )
            expected_prompt_hash = hashlib.sha256(node.system_prompt.encode("utf-8")).hexdigest()
            if node.system_prompt_sha256 != expected_prompt_hash:
                raise FrozenPlanDriftError(
                    f"system_prompt_sha256 mismatch on node {node.node_id!r}",
                    reason_code="PLAN_TAMPERED",
                )
        for ev_id, ev in self.pinned_evidence.items():
            if (
                ev.evidence_id != ev_id
                or ev.snapshot_id != self.snapshot_id
                or ev.snapshot_digest != self.snapshot_digest
            ):
                raise FrozenPlanDriftError(
                    f"pinned evidence {ev_id!r} snapshot binding mismatch",
                    reason_code="EVIDENCE_DRIFT",
                )
