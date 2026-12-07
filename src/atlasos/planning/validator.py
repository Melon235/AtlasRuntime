"""Deterministic, pure-function Plan IR v1 Validator.

Performs zero I/O, zero model calls, and emits stably ordered ``ValidationDiagnostic`` entries.
Checks schema/bounds, profile & capability intersection against the Host ``WorkerCatalog``,
evidence handle pinning, normalized workspace intent & D06 single-writer enforcement, typed
output ports, context bindings, and combined graph topology
(``scheduler_edges = execution_edges | producer->consumer(context_bindings)``).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping

from atlasos.ownership.models import path_is_within
from atlasos.ownership.paths import OwnershipPathError, normalize_declared_path
from atlasos.planning.ir import (
    OUTPUT_PORTS_ENVELOPE_KEY,
    PLAN_SCHEMA_VERSION,
    EvidenceRef,
    ExecutionEdgeSpec,
    OutputProtocol,
    PlanNodeSpec,
    PlanRequest,
    RawPlanCandidate,
    ValidatedNodeInfo,
    ValidatedPlan,
    ValidationDiagnostic,
    ValidationReport,
    canonical_sha256,
)
from atlasos.planning.paths import portable_path
from atlasos.workers.catalog import WorkerCatalog

# Both planned execution modes use the same typed Context transport.
SUPPORTED_OUTPUT_TYPES = ("text", "markdown", "json")
EVIDENCE_BINDING_TYPES = ("evidence", "text", "markdown")


def _diagnostic_sort_key(diag: ValidationDiagnostic) -> tuple[str, str, str, str, str]:
    return (
        diag.code,
        diag.field_path,
        diag.node_id or "",
        diag.edge_id or "",
        diag.message,
    )


def _node_capabilities(catalog: WorkerCatalog, profile_alias: str) -> frozenset[str]:
    profile = catalog.profiles[profile_alias]
    return frozenset(profile.operating_scope)


def catalog_identity(catalog: WorkerCatalog) -> str:
    return canonical_sha256(
        {key: profile.model_dump(mode="json") for key, profile in catalog.profiles.items()}
    )


def _host_path(raw: str, *, workspace_root: str) -> str:
    return portable_path(
        normalize_declared_path(raw, workspace_root=workspace_root), allow_directory=True
    )


class PlanValidator:
    """Pure validator for ``RawPlanCandidate`` against frozen Host inputs."""

    def __init__(self, *, catalog: WorkerCatalog | None = None) -> None:
        self._catalog = catalog or WorkerCatalog()

    def validate(
        self,
        candidate: RawPlanCandidate,
        request: PlanRequest,
        *,
        evidence: Mapping[str, EvidenceRef],
        available_budget_tokens: int | None = None,
    ) -> tuple[ValidatedPlan | None, ValidationReport]:
        return validate_plan(
            candidate,
            request=request,
            evidence=evidence,
            catalog=self._catalog,
            available_budget_tokens=available_budget_tokens,
        )


def validate_plan(
    candidate: RawPlanCandidate,
    *,
    request: PlanRequest,
    evidence: Mapping[str, EvidenceRef],
    catalog: WorkerCatalog | None = None,
    available_budget_tokens: int | None = None,
) -> tuple[ValidatedPlan | None, ValidationReport]:
    """Validate *candidate* deterministically against Host policy, catalog, and pinned evidence."""

    resolved_catalog = catalog or WorkerCatalog()
    policy = request.host_policy_snapshot
    diagnostics: list[ValidationDiagnostic] = []

    def add(
        code: str,
        field_path: str,
        message: str,
        *,
        node_id: str | None = None,
        edge_id: str | None = None,
    ) -> None:
        diagnostics.append(
            ValidationDiagnostic(
                code=code,
                field_path=field_path,
                node_id=node_id,
                edge_id=edge_id,
                message=message,
            )
        )

    if candidate.schema_version != PLAN_SCHEMA_VERSION:
        add(
            "UNSUPPORTED_SCHEMA_VERSION",
            "schema_version",
            f"expected {PLAN_SCHEMA_VERSION!r}, got {candidate.schema_version!r}",
        )

    if (
        available_budget_tokens is not None
        and available_budget_tokens < policy.min_execution_reserve_tokens
    ):
        add(
            "INSUFFICIENT_EXECUTION_BUDGET",
            "budget",
            f"available budget {available_budget_tokens} is below minimum reserve "
            f"{policy.min_execution_reserve_tokens}",
        )

    if len(candidate.nodes) > policy.max_nodes:
        add(
            "MAX_NODES_EXCEEDED",
            "nodes",
            f"node count {len(candidate.nodes)} exceeds max_nodes={policy.max_nodes}",
        )
    if len(candidate.execution_edges) > policy.max_execution_edges:
        add(
            "MAX_EXECUTION_EDGES_EXCEEDED",
            "execution_edges",
            f"execution edge count {len(candidate.execution_edges)} exceeds "
            f"max_execution_edges={policy.max_execution_edges}",
        )
    if len(candidate.context_bindings) > policy.max_context_bindings:
        add(
            "MAX_CONTEXT_BINDINGS_EXCEEDED",
            "context_bindings",
            f"context binding count {len(candidate.context_bindings)} exceeds "
            f"max_context_bindings={policy.max_context_bindings}",
        )

    nodes_by_id: dict[str, PlanNodeSpec] = {}
    seen_titles: dict[str, str] = {}
    granted_caps_by_node: dict[str, tuple[str, ...]] = {}
    read_paths_by_node: dict[str, tuple[str, ...]] = {}
    write_paths_by_node: dict[str, tuple[str, ...]] = {}
    output_ports_by_node: dict[str, dict[str, str]] = {}
    output_protocols_by_node: dict[str, OutputProtocol | None] = {}
    write_nodes: list[str] = []

    allowed_read_normalized: tuple[str, ...] | None = None
    if policy.allowed_read_paths is not None:
        allowed_read_list: list[str] = []
        for raw_allowed in policy.allowed_read_paths:
            try:
                allowed_read_list.append(
                    _host_path(raw_allowed, workspace_root=policy.workspace_root)
                )
            except OwnershipPathError as error:
                add(
                    "INVALID_HOST_POLICY_PATH",
                    "host_policy_snapshot.allowed_read_paths",
                    f"invalid Host allowed_read_paths entry {raw_allowed!r}: {error}",
                )
        allowed_read_normalized = tuple(sorted(allowed_read_list))

    allowed_write_normalized: tuple[str, ...] | None = None
    if policy.allowed_write_paths is not None:
        allowed_list: list[str] = []
        for raw_allowed in policy.allowed_write_paths:
            try:
                allowed_list.append(_host_path(raw_allowed, workspace_root=policy.workspace_root))
            except OwnershipPathError as error:
                add(
                    "INVALID_HOST_POLICY_PATH",
                    "host_policy_snapshot.allowed_write_paths",
                    f"invalid Host allowed_write_paths entry {raw_allowed!r}: {error}",
                )
        allowed_write_normalized = tuple(sorted(allowed_list))

    for idx, node in enumerate(candidate.nodes):
        node_path = f"nodes[{idx}]"
        if node.node_id in nodes_by_id:
            add(
                "DUPLICATE_NODE_ID",
                f"{node_path}.node_id",
                f"duplicate node_id {node.node_id!r}",
                node_id=node.node_id,
            )
        else:
            nodes_by_id[node.node_id] = node

        if node.title in seen_titles:
            add(
                "DUPLICATE_NODE_TITLE",
                f"{node_path}.title",
                f"duplicate title {node.title!r} (also on {seen_titles[node.title]!r})",
                node_id=node.node_id,
            )
        else:
            seen_titles[node.title] = node.node_id

        # Profile & capability intersection against Host policy and catalog.
        if node.profile_alias not in policy.allowed_profiles:
            add(
                "PROFILE_NOT_ALLOWED",
                f"{node_path}.profile_alias",
                f"profile_alias {node.profile_alias!r} is not in Host allowed_profiles",
                node_id=node.node_id,
            )
        if node.profile_alias not in resolved_catalog.profiles:
            add(
                "UNKNOWN_PROFILE",
                f"{node_path}.profile_alias",
                f"profile_alias {node.profile_alias!r} is absent from WorkerCatalog",
                node_id=node.node_id,
            )
        else:
            host_caps = _node_capabilities(resolved_catalog, node.profile_alias)
            requested_set = set(node.requested_capabilities)
            denied_caps = sorted(requested_set - host_caps)
            if denied_caps:
                add(
                    "CAPABILITY_DENIED",
                    f"{node_path}.requested_capabilities",
                    f"capabilities {denied_caps} are outside Host profile {node.profile_alias!r}",
                    node_id=node.node_id,
                )
            granted_caps_by_node[node.node_id] = (
                tuple(sorted(requested_set & host_caps))
                if node.requested_capabilities
                else tuple(sorted(host_caps))
            )

        # Output ports.
        if len(node.output_ports) > policy.max_output_ports:
            add(
                "MAX_OUTPUT_PORTS_EXCEEDED",
                f"{node_path}.output_ports",
                f"output_ports count {len(node.output_ports)} exceeds "
                f"max_output_ports={policy.max_output_ports}",
                node_id=node.node_id,
            )
        port_map: dict[str, str] = {}
        for port_idx, port in enumerate(node.output_ports):
            if port.port_name == OUTPUT_PORTS_ENVELOPE_KEY:
                add(
                    "RESERVED_OUTPUT_PORT",
                    f"{node_path}.output_ports[{port_idx}].port_name",
                    "ports is reserved for the named output envelope",
                    node_id=node.node_id,
                )
            if port.value_type not in SUPPORTED_OUTPUT_TYPES:
                add(
                    "UNSUPPORTED_OUTPUT_TYPE",
                    f"{node_path}.output_ports[{port_idx}].value_type",
                    f"{port.value_type!r} is unavailable in planned execution",
                    node_id=node.node_id,
                )
            if port.port_name in port_map:
                add(
                    "DUPLICATE_OUTPUT_PORT",
                    f"{node_path}.output_ports[{port_idx}].port_name",
                    f"duplicate output port {port.port_name!r} on node {node.node_id!r}",
                    node_id=node.node_id,
                )
            else:
                port_map[port.port_name] = port.value_type
        output_ports_by_node[node.node_id] = port_map
        default_protocol: OutputProtocol | None = None
        if len(node.output_ports) > 1:
            default_protocol = "ports_envelope"
        elif node.output_ports:
            default_protocol = "json" if node.output_ports[0].value_type == "json" else "raw"
        protocol = node.output_protocol or default_protocol
        if protocol != default_protocol and (protocol != "ports_envelope" or not port_map):
            add(
                "OUTPUT_PROTOCOL_MISMATCH",
                f"{node_path}.output_protocol",
                f"{protocol!r} is incompatible with the declared output ports",
                node_id=node.node_id,
            )
        output_protocols_by_node[node.node_id] = protocol

        # Evidence handles.
        if len(node.evidence_handles) > policy.max_evidence_refs:
            add(
                "MAX_EVIDENCE_REFS_EXCEEDED",
                f"{node_path}.evidence_handles",
                f"evidence_handles count {len(node.evidence_handles)} exceeds "
                f"max_evidence_refs={policy.max_evidence_refs}",
                node_id=node.node_id,
            )
        seen_handles: set[str] = set()
        for h_idx, handle in enumerate(node.evidence_handles):
            if handle in seen_handles:
                add(
                    "DUPLICATE_EVIDENCE_HANDLE",
                    f"{node_path}.evidence_handles[{h_idx}]",
                    f"duplicate evidence handle {handle!r} on node {node.node_id!r}",
                    node_id=node.node_id,
                )
            seen_handles.add(handle)
            ev = evidence.get(handle)
            if ev is None:
                add(
                    "UNKNOWN_EVIDENCE_HANDLE",
                    f"{node_path}.evidence_handles[{h_idx}]",
                    f"unknown evidence handle {handle!r}",
                    node_id=node.node_id,
                )
            elif (
                ev.evidence_id != handle
                or ev.snapshot_id != request.repo_snapshot.snapshot_id
                or ev.snapshot_digest != request.repo_snapshot.manifest_digest
            ):
                add(
                    "EVIDENCE_SNAPSHOT_MISMATCH",
                    f"{node_path}.evidence_handles[{h_idx}]",
                    f"evidence {handle!r} belongs to snapshot {ev.snapshot_id!r}, "
                    f"expected {request.repo_snapshot.snapshot_id!r}",
                    node_id=node.node_id,
                )

        # Workspace intent & D06 single-writer enforcement.
        intent = node.workspace_intent
        normalized_read: list[str] = []
        for r_idx, raw_read in enumerate(intent.read_paths):
            try:
                norm_read = portable_path(raw_read, allow_directory=True)
            except OwnershipPathError as error:
                add(
                    "INVALID_WORKSPACE_PATH",
                    f"{node_path}.workspace_intent.read_paths[{r_idx}]",
                    f"invalid workspace read path {raw_read!r}: {error}",
                    node_id=node.node_id,
                )
                continue
            if allowed_read_normalized is None or not any(
                path_is_within(allowed, norm_read) for allowed in allowed_read_normalized
            ):
                add(
                    "READ_PATH_DENIED",
                    f"{node_path}.workspace_intent.read_paths[{r_idx}]",
                    f"read path {norm_read!r} is outside Host allowed_read_paths",
                    node_id=node.node_id,
                )
                continue
            if norm_read not in normalized_read:
                normalized_read.append(norm_read)
        read_paths_by_node[node.node_id] = tuple(sorted(normalized_read))

        normalized_paths: list[str] = []
        if intent.mode == "read_only":
            if intent.paths:
                add(
                    "READ_ONLY_WITH_WRITE_PATHS",
                    f"{node_path}.workspace_intent.paths",
                    "read_only workspace_intent must not declare paths",
                    node_id=node.node_id,
                )
        else:
            write_nodes.append(node.node_id)
            if not intent.paths:
                add(
                    "WRITE_NODE_REQUIRES_PATHS",
                    f"{node_path}.workspace_intent.paths",
                    "write_paths workspace_intent requires at least one relative path",
                    node_id=node.node_id,
                )
            if node.profile_alias in resolved_catalog.profiles:
                profile = resolved_catalog.profiles[node.profile_alias]
                if not ({"file_write", "file_edit"} & set(profile.base_tools)):
                    add(
                        "PROFILE_CANNOT_WRITE",
                        f"{node_path}.workspace_intent.mode",
                        f"profile {node.profile_alias!r} has no write tools for write_paths",
                        node_id=node.node_id,
                    )
            for p_idx, raw_path in enumerate(intent.paths):
                try:
                    norm_path = portable_path(raw_path, allow_directory=True)
                except OwnershipPathError as error:
                    add(
                        "INVALID_WORKSPACE_PATH",
                        f"{node_path}.workspace_intent.paths[{p_idx}]",
                        f"invalid workspace path {raw_path!r}: {error}",
                        node_id=node.node_id,
                    )
                    continue
                if allowed_write_normalized is None or not any(
                    path_is_within(allowed, norm_path) for allowed in allowed_write_normalized
                ):
                    add(
                        "WORKSPACE_PATH_DENIED",
                        f"{node_path}.workspace_intent.paths[{p_idx}]",
                        f"write path {norm_path!r} is outside Host allowed_write_paths",
                        node_id=node.node_id,
                    )
                    continue
                if norm_path not in normalized_paths:
                    normalized_paths.append(norm_path)
        write_paths_by_node[node.node_id] = tuple(sorted(normalized_paths))

    if len(write_nodes) > policy.max_write_nodes:
        add(
            "MULTIPLE_WRITERS_FORBIDDEN",
            "nodes",
            f"plan declares {len(write_nodes)} write nodes ({sorted(write_nodes)}), "
            f"exceeding max_write_nodes={policy.max_write_nodes} (D06 single-writer)",
        )

    # Validate execution edges.
    seen_exec_edges: set[tuple[str, str]] = set()
    for idx, edge in enumerate(candidate.execution_edges):
        edge_id = f"{edge.source_node}->{edge.target_node}"
        edge_path = f"execution_edges[{idx}]"
        if edge.source_node not in nodes_by_id:
            add(
                "UNKNOWN_EDGE_NODE",
                f"{edge_path}.source_node",
                f"unknown source_node {edge.source_node!r}",
                edge_id=edge_id,
            )
        if edge.target_node not in nodes_by_id:
            add(
                "UNKNOWN_EDGE_NODE",
                f"{edge_path}.target_node",
                f"unknown target_node {edge.target_node!r}",
                edge_id=edge_id,
            )
        if edge.source_node == edge.target_node:
            add(
                "SELF_DEPENDENCY",
                edge_path,
                f"node {edge.source_node!r} cannot depend on itself",
                node_id=edge.source_node,
                edge_id=edge_id,
            )
        pair = (edge.source_node, edge.target_node)
        if pair in seen_exec_edges:
            add(
                "DUPLICATE_EXECUTION_EDGE",
                edge_path,
                f"duplicate execution edge {edge_id!r}",
                edge_id=edge_id,
            )
        seen_exec_edges.add(pair)

    # Validate context bindings.
    seen_slots: set[tuple[str, str]] = set()
    seen_evidence_bindings: set[tuple[str, str]] = set()
    seen_port_bindings: set[tuple[str, str, str]] = set()
    producer_edges: set[tuple[str, str]] = set()
    for idx, binding in enumerate(candidate.context_bindings):
        b_path = f"context_bindings[{idx}]"
        consumer_id = binding.consumer_node
        if consumer_id not in nodes_by_id:
            add(
                "UNKNOWN_BINDING_NODE",
                f"{b_path}.consumer_node",
                f"unknown consumer_node {consumer_id!r}",
                node_id=consumer_id,
            )
        slot_key = (consumer_id, binding.input_slot)
        if slot_key in seen_slots:
            add(
                "DUPLICATE_INPUT_SLOT",
                f"{b_path}.input_slot",
                f"duplicate input_slot {binding.input_slot!r} on consumer {consumer_id!r}",
                node_id=consumer_id,
            )
        seen_slots.add(slot_key)

        if binding.source_kind == "evidence_ref":
            assert binding.evidence_id is not None
            evidence_key = (consumer_id, binding.evidence_id)
            if evidence_key in seen_evidence_bindings:
                add(
                    "DUPLICATE_EVIDENCE_BINDING",
                    f"{b_path}.evidence_id",
                    "consumer already binds this exact evidence reference",
                    node_id=consumer_id,
                )
            seen_evidence_bindings.add(evidence_key)
            ev = evidence.get(binding.evidence_id)
            if ev is None:
                add(
                    "UNKNOWN_EVIDENCE_HANDLE",
                    f"{b_path}.evidence_id",
                    f"unknown evidence_id {binding.evidence_id!r}",
                    node_id=consumer_id,
                )
            elif (
                ev.evidence_id != binding.evidence_id
                or ev.snapshot_id != request.repo_snapshot.snapshot_id
                or ev.snapshot_digest != request.repo_snapshot.manifest_digest
            ):
                add(
                    "EVIDENCE_SNAPSHOT_MISMATCH",
                    f"{b_path}.evidence_id",
                    f"evidence {binding.evidence_id!r} belongs to another snapshot",
                    node_id=consumer_id,
                )
            if (
                consumer_id in nodes_by_id
                and binding.evidence_id not in nodes_by_id[consumer_id].evidence_handles
            ):
                add(
                    "UNAUTHORIZED_EVIDENCE_BINDING",
                    f"{b_path}.evidence_id",
                    f"consumer {consumer_id!r} bound evidence {binding.evidence_id!r} "
                    "outside its declared evidence_handles",
                    node_id=consumer_id,
                )
            if binding.expected_type not in EVIDENCE_BINDING_TYPES:
                add(
                    "EVIDENCE_TYPE_MISMATCH",
                    f"{b_path}.expected_type",
                    f"evidence binding cannot expect type {binding.expected_type!r}",
                    node_id=consumer_id,
                )
        elif binding.source_kind == "task_output":
            if binding.expected_type not in SUPPORTED_OUTPUT_TYPES:
                add(
                    "UNSUPPORTED_TASK_OUTPUT_TYPE",
                    f"{b_path}.expected_type",
                    "full task output supports text, markdown, or strict JSON",
                    node_id=consumer_id,
                )
            assert binding.producer_node is not None
            producer_id = binding.producer_node
            edge_id = f"{producer_id}->{consumer_id}"
            if producer_id not in nodes_by_id:
                add(
                    "UNKNOWN_PRODUCER_NODE",
                    f"{b_path}.producer_node",
                    f"unknown producer_node {producer_id!r}",
                    node_id=consumer_id,
                    edge_id=edge_id,
                )
            if producer_id == consumer_id:
                add(
                    "SELF_DEPENDENCY",
                    b_path,
                    f"node {consumer_id!r} cannot bind its own task output",
                    node_id=consumer_id,
                    edge_id=edge_id,
                )
            port_key = (consumer_id, producer_id, "__task_output__")
            if port_key in seen_port_bindings:
                add(
                    "DUPLICATE_PORT_BINDING",
                    b_path,
                    f"duplicate task_output binding for {producer_id!r} on {consumer_id!r}",
                    node_id=consumer_id,
                    edge_id=edge_id,
                )
            seen_port_bindings.add(port_key)
            producer_edges.add((producer_id, consumer_id))
        else:
            assert binding.producer_node is not None and binding.output_port is not None
            producer_id = binding.producer_node
            port_name = binding.output_port
            edge_id = f"{producer_id}->{consumer_id}"
            if producer_id not in nodes_by_id:
                add(
                    "UNKNOWN_PRODUCER_NODE",
                    f"{b_path}.producer_node",
                    f"unknown producer_node {producer_id!r}",
                    node_id=consumer_id,
                    edge_id=edge_id,
                )
            if producer_id == consumer_id:
                add(
                    "SELF_DEPENDENCY",
                    b_path,
                    f"node {consumer_id!r} cannot bind its own output port",
                    node_id=consumer_id,
                    edge_id=edge_id,
                )
            port_key = (consumer_id, producer_id, port_name)
            if port_key in seen_port_bindings:
                add(
                    "DUPLICATE_PORT_BINDING",
                    b_path,
                    f"duplicate binding for ({producer_id}.{port_name}) on {consumer_id!r}",
                    node_id=consumer_id,
                    edge_id=edge_id,
                )
            seen_port_bindings.add(port_key)

            if producer_id in output_ports_by_node:
                declared_ports = output_ports_by_node[producer_id]
                if port_name not in declared_ports:
                    add(
                        "UNKNOWN_OUTPUT_PORT",
                        f"{b_path}.output_port",
                        f"producer {producer_id!r} does not declare output_port {port_name!r}",
                        node_id=consumer_id,
                        edge_id=edge_id,
                    )
                elif declared_ports[port_name] != binding.expected_type:
                    add(
                        "PORT_TYPE_MISMATCH",
                        f"{b_path}.expected_type",
                        f"port {producer_id}.{port_name} has type {declared_ports[port_name]!r}, "
                        f"binding expects {binding.expected_type!r}",
                        node_id=consumer_id,
                        edge_id=edge_id,
                    )
            producer_edges.add((producer_id, consumer_id))

    # Combined scheduler graph = execution_edges | producer->consumer(context_bindings).
    combined_pairs = sorted(seen_exec_edges | producer_edges)
    valid_pairs = [
        (src, dst)
        for src, dst in combined_pairs
        if src in nodes_by_id and dst in nodes_by_id and src != dst
    ]

    adj: dict[str, list[str]] = {node_id: [] for node_id in sorted(nodes_by_id)}
    rev_adj: dict[str, list[str]] = {node_id: [] for node_id in sorted(nodes_by_id)}
    in_degree: dict[str, int] = {node_id: 0 for node_id in sorted(nodes_by_id)}
    out_degree: dict[str, int] = {node_id: 0 for node_id in sorted(nodes_by_id)}
    for src, dst in valid_pairs:
        adj[src].append(dst)
        rev_adj[dst].append(src)
        out_degree[src] += 1
        in_degree[dst] += 1

    for node_id in sorted(nodes_by_id):
        if out_degree[node_id] > policy.max_fanout:
            add(
                "MAX_FANOUT_EXCEEDED",
                "nodes",
                f"node {node_id!r} out-degree {out_degree[node_id]} exceeds "
                f"max_fanout={policy.max_fanout}",
                node_id=node_id,
            )
        if in_degree[node_id] > policy.max_fanout:
            add(
                "MAX_FANIN_EXCEEDED",
                "nodes",
                f"node {node_id!r} in-degree {in_degree[node_id]} exceeds "
                f"max_fanout={policy.max_fanout}",
                node_id=node_id,
            )

    # Topological sort (Kahn) for cycle detection & wave level computation.
    remaining_in = dict(in_degree)
    queue: deque[str] = deque(sorted(n for n, deg in remaining_in.items() if deg == 0))
    wave_levels: dict[str, int] = {n: 0 for n in queue}
    visited_count = 0
    while queue:
        current = queue.popleft()
        visited_count += 1
        for nxt in adj[current]:
            wave_levels[nxt] = max(wave_levels.get(nxt, 0), wave_levels[current] + 1)
            remaining_in[nxt] -= 1
            if remaining_in[nxt] == 0:
                queue.append(nxt)

    if visited_count != len(nodes_by_id):
        cycle_nodes = sorted(n for n, deg in remaining_in.items() if deg > 0)
        add(
            "GRAPH_CYCLE",
            "scheduler_edges",
            f"combined scheduler graph contains a cycle involving {cycle_nodes}",
        )
    elif wave_levels:
        max_wave_depth = max(wave_levels.values()) + 1
        if max_wave_depth > policy.max_depth:
            add(
                "MAX_DEPTH_EXCEEDED",
                "scheduler_edges",
                f"graph depth {max_wave_depth} exceeds max_depth={policy.max_depth}",
            )
        waves_by_level: dict[int, list[str]] = {}
        for nid, lvl in sorted(wave_levels.items()):
            waves_by_level.setdefault(lvl, []).append(nid)
        for lvl, members in sorted(waves_by_level.items()):
            if len(members) > policy.max_concurrency:
                add(
                    "MAX_CONCURRENCY_EXCEEDED",
                    "scheduler_edges",
                    f"wave {lvl} concurrency {len(members)} exceeds "
                    f"max_concurrency={policy.max_concurrency}",
                )

    # Parallel read-write conflict detection across unordered pairs in combined DAG.
    if visited_count == len(nodes_by_id):
        reaches: dict[str, set[str]] = {nid: set() for nid in nodes_by_id}
        for nid in sorted(nodes_by_id, key=lambda item: wave_levels[item], reverse=True):
            for nxt in adj[nid]:
                reaches[nid].add(nxt)
                reaches[nid].update(reaches[nxt])

        for write_nid in sorted(write_nodes):
            w_paths = write_paths_by_node.get(write_nid, ())
            if not w_paths:
                continue
            for other_nid in sorted(nodes_by_id):
                if other_nid == write_nid:
                    continue
                if other_nid in reaches[write_nid] or write_nid in reaches[other_nid]:
                    continue
                other_reads = list(read_paths_by_node.get(other_nid, ()))
                for handle in nodes_by_id[other_nid].evidence_handles:
                    if handle in evidence:
                        other_reads.append(evidence[handle].path)
                for w_path in w_paths:
                    for r_path in other_reads:
                        if path_is_within(w_path.casefold(), r_path.casefold()) or path_is_within(
                            r_path.casefold(), w_path.casefold()
                        ):
                            add(
                                "PARALLEL_READ_WRITE_CONFLICT",
                                "nodes",
                                f"concurrent node {other_nid!r} reads {r_path!r} overlapping "
                                f"write target {w_path!r} of {write_nid!r}",
                                node_id=other_nid,
                                edge_id=f"{write_nid}<->{other_nid}",
                            )

    # Unique final_node sink & full reachability.
    if candidate.final_node not in nodes_by_id:
        add(
            "UNKNOWN_FINAL_NODE",
            "final_node",
            f"unknown final_node {candidate.final_node!r}",
            node_id=candidate.final_node,
        )
    elif visited_count == len(nodes_by_id):
        sinks = sorted(n for n, deg in out_degree.items() if deg == 0)
        if out_degree.get(candidate.final_node, 0) > 0:
            add(
                "FINAL_NODE_NOT_SINK",
                "final_node",
                f"final_node {candidate.final_node!r} must have no outgoing edges",
                node_id=candidate.final_node,
            )
        if sinks != [candidate.final_node]:
            add(
                "MULTIPLE_SINKS",
                "final_node",
                f"graph must have unique sink {candidate.final_node!r}, found sinks {sinks}",
                node_id=candidate.final_node,
            )
        # Reverse reachability from final_node.
        reachable: set[str] = {candidate.final_node}
        rev_q: deque[str] = deque([candidate.final_node])
        while rev_q:
            cur = rev_q.popleft()
            for pred in rev_adj[cur]:
                if pred not in reachable:
                    reachable.add(pred)
                    rev_q.append(pred)
        unreachable = sorted(set(nodes_by_id) - reachable)
        for node_id in unreachable:
            add(
                "NODE_CANNOT_REACH_FINAL",
                "nodes",
                f"node {node_id!r} cannot reach final_node {candidate.final_node!r}",
                node_id=node_id,
            )

    sorted_diags = tuple(sorted(diagnostics, key=_diagnostic_sort_key))
    report = ValidationReport(valid=len(sorted_diags) == 0, diagnostics=sorted_diags)
    if not report.valid:
        return None, report

    # Canonical normalized representation independent of candidate list permutations.
    normalized_nodes = tuple(
        ValidatedNodeInfo(
            node=PlanNodeSpec(
                node_id=node.node_id,
                title=node.title,
                objective=node.objective,
                profile_alias=node.profile_alias,
                requested_capabilities=tuple(sorted(set(node.requested_capabilities))),
                workspace_intent=node.workspace_intent.model_copy(
                    update={
                        "paths": write_paths_by_node[node.node_id],
                        "read_paths": read_paths_by_node[node.node_id],
                    }
                ),
                output_ports=tuple(sorted(node.output_ports, key=lambda p: p.port_name)),
                output_protocol=output_protocols_by_node[node.node_id],
                expected_deliverable=node.expected_deliverable,
                evidence_handles=tuple(sorted(node.evidence_handles)),
            ),
            granted_capabilities=granted_caps_by_node[node.node_id],
            normalized_read_paths=read_paths_by_node[node.node_id],
            normalized_write_paths=write_paths_by_node[node.node_id],
            wave_level=wave_levels[node.node_id],
        )
        for node_id in sorted(nodes_by_id)
        for node in (nodes_by_id[node_id],)
    )
    normalized_exec_edges = tuple(
        ExecutionEdgeSpec(source_node=src, target_node=dst) for src, dst in sorted(seen_exec_edges)
    )
    normalized_bindings = tuple(
        sorted(
            candidate.context_bindings,
            key=lambda b: (
                b.consumer_node,
                b.input_slot,
                b.source_kind,
                b.evidence_id or "",
                b.producer_node or "",
                b.output_port or "",
            ),
        )
    )
    scheduler_edges = tuple(
        ExecutionEdgeSpec(source_node=src, target_node=dst) for src, dst in valid_pairs
    )
    referenced_evidence = {
        handle: evidence[handle]
        for node_info in normalized_nodes
        for handle in node_info.node.evidence_handles
    }
    for binding in normalized_bindings:
        if binding.source_kind == "evidence_ref" and binding.evidence_id is not None:
            referenced_evidence[binding.evidence_id] = evidence[binding.evidence_id]

    normalized_candidate = RawPlanCandidate(
        schema_version=candidate.schema_version,
        nodes=tuple(info.node for info in normalized_nodes),
        execution_edges=normalized_exec_edges,
        context_bindings=normalized_bindings,
        final_node=candidate.final_node,
    )
    validated = ValidatedPlan(
        request=request,
        candidate=normalized_candidate,
        catalog_digest=catalog_identity(resolved_catalog),
        nodes=normalized_nodes,
        execution_edges=normalized_exec_edges,
        context_bindings=normalized_bindings,
        scheduler_edges=scheduler_edges,
        pinned_evidence={key: referenced_evidence[key] for key in sorted(referenced_evidence)},
        report=report,
    )
    return validated, report
