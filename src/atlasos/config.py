"""Experiment configuration for AtlasOS.

Configuration is the ablation boundary: every optimization must be switchable here so the
baseline stays reproducible. Unknown keys are rejected so typos cannot silently disable a
mechanism.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from anycode.types import MCPServerConfig
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from atlasos.remote_mcp import RemoteMCPServer

SchedulerPolicy = Literal["upstream_default", "capability", "context_aware", "cache_aware"]
ContextPolicy = Literal["upstream_default", "task_scoped"]
RendererPolicy = Literal[
    "upstream_default",
    "naive_execution_order",
    "stable_deterministic",
]
PromptLayoutPolicy = Literal["legacy", "shared_prefix"]
ContextProtocol = Literal["legacy", "unified_v1"]

# Only these policy/renderer pairs are honest for Stage 2; anything else fails fast.
_ALLOWED_CONTEXT_MODES: frozenset[tuple[str, str]] = frozenset(
    {
        ("upstream_default", "upstream_default"),
        ("task_scoped", "naive_execution_order"),
        ("task_scoped", "stable_deterministic"),
    }
)


class Pricing(BaseModel):
    """Provider pricing snapshot used to estimate run cost.

    Cost is optional: when pricing is absent or incomplete, cost is ``None`` and token metrics
    still work.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = "deepseek"
    cache_hit_input_per_million: float | None = Field(default=None, ge=0)
    cache_miss_input_per_million: float | None = Field(default=None, ge=0)
    output_per_million: float | None = Field(default=None, ge=0)
    snapshot_date: date | None = None

    @property
    def is_complete(self) -> bool:
        return (
            self.cache_hit_input_per_million is not None
            and self.cache_miss_input_per_million is not None
            and self.output_per_million is not None
        )


class ContextPilotOptions(BaseModel):
    """Options forwarded to the ContextPilot adapter (Stage 3)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reorder: bool = True
    deduplicate: bool = True


class ContextTransformConfig(BaseModel):
    """Per-request context transform (deduplication only; reorder is a batch policy)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Literal["identity", "contextpilot_dedup"] = "identity"


class ContextConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    policy: ContextPolicy = "upstream_default"
    renderer: RendererPolicy = "upstream_default"
    transform: ContextTransformConfig = ContextTransformConfig()
    #: Effective request layout. ``legacy`` keeps the historical bytes; ``shared_prefix`` moves the
    #: per-task dynamic text out of the worker system prompt and places the shared public block
    #: before the task-specific body. Ablation switch, default off.
    prompt_layout: PromptLayoutPolicy = "legacy"
    protocol: ContextProtocol = "legacy"
    # Coding graphs only. This affects the producer's prompt, never JSON validation.
    graph_json_reply_hint: bool = True
    # A single text-only correction within the coding worker's existing turn limit.
    graph_json_fence_repair: bool = Field(default=True, strict=True)
    # Deprecated Stage 1/2 fields retained only so historical configs still parse.
    contextpilot_enabled: bool = False
    contextpilot: ContextPilotOptions = ContextPilotOptions()

    @model_validator(mode="after")
    def _validate_mode_pair(self) -> ContextConfig:
        self.validate_protocol()
        if (self.policy, self.renderer) not in _ALLOWED_CONTEXT_MODES:
            raise ValueError(
                "unsupported context policy/renderer pair: "
                f"{self.policy!r}/{self.renderer!r}; allowed pairs are "
                f"{sorted(_ALLOWED_CONTEXT_MODES)}"
            )
        if self.transform.name != "identity" and (
            self.policy != "task_scoped" or self.renderer != "stable_deterministic"
        ):
            raise ValueError(
                "a non-identity context transform requires policy='task_scoped' and "
                "renderer='stable_deterministic'"
            )
        layout_ready = self.policy == "task_scoped" and self.renderer == "stable_deterministic"
        if self.prompt_layout != "legacy" and not layout_ready:
            raise ValueError(
                "context.prompt_layout='shared_prefix' requires policy='task_scoped' and "
                "renderer='stable_deterministic'; a layout cannot be shared over a context "
                "plane that is not rendering the task prompt"
            )
        if self.prompt_layout != "legacy" and self.transform.name != "identity":
            raise ValueError(
                "context.prompt_layout='shared_prefix' is only validated with "
                f"context.transform='identity', got {self.transform.name!r}; the interaction "
                "between a block-rewriting transform and the shared public block has no "
                "evidence, so it is refused rather than assumed"
            )
        return self

    @model_serializer(mode="wrap")
    def _serialize_without_legacy_protocol(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        # Existing experiment digests also consume the serialized AtlasConfig directly.
        payload = handler(self)
        if self.protocol == "legacy":
            payload.pop("protocol", None)
        return payload

    def validate_protocol(self) -> None:
        """Fail closed even when a programmatic model_copy bypassed field validation."""

        if self.protocol == "legacy":
            return
        if self.protocol != "unified_v1" or (
            self.policy != "task_scoped"
            or self.renderer != "stable_deterministic"
            or self.transform.name != "identity"
            or self.prompt_layout != "legacy"
            or self.contextpilot_enabled
        ):
            raise ValueError(
                "context.protocol='unified_v1' requires task_scoped, stable_deterministic, "
                "identity transform, legacy prompt layout and ContextPilot disabled"
            )


class SchedulerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    policy: SchedulerPolicy = "upstream_default"
    graph_coding_max_turns: int = Field(default=12, ge=4, le=20, strict=True)
    graph_turn_closeout: bool = Field(default=True, strict=True)


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Literal["deepseek"] = "deepseek"
    model: str = "deepseek-chat"
    base_url: str | None = None
    api_key_env: str = "DEEPSEEK_API_KEY"


class PlacementWeightsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    locality: float = Field(default=1.0, ge=0)
    load: float = Field(default=0.2, ge=0)


class PlacementConfig(BaseModel):
    """Task placement planning configuration (pre-placement)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy: Literal[
        "bypass",
        "static_baseline",
        "capability_only",
        "context_locality",
    ] = "bypass"
    weights: PlacementWeightsConfig = PlacementWeightsConfig()


class ToolsConfig(BaseModel):
    """Atlas V2 M1 tool-surface configuration.

    ``disabled`` preserves V1 behavior exactly. ``progressive`` exposes only core tools natively
    and hides external tools behind ``tool.search`` / ``dispatch_action``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["disabled", "progressive"] = "disabled"
    search_backend: Literal["keyword", "semantic"] = "keyword"
    embedding_model: str | None = None
    max_results: int = Field(default=3, ge=1, le=10)
    mcp_servers: tuple[MCPServerConfig, ...] = ()
    remote_mcp_servers: tuple[RemoteMCPServer, ...] = ()

    @model_serializer(mode="wrap")
    def _serialize_tools(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # Keep established experiment digests stable when remote MCP is disabled.
        value = handler(self)
        if not self.remote_mcp_servers:
            value.pop("remote_mcp_servers", None)
        return value

    @model_validator(mode="after")
    def check_mcp(self):
        if any(server.transport != "stdio" for server in self.mcp_servers):
            raise ValueError("declare HTTPS servers under tools.remote_mcp_servers")
        names = [s.name for s in (*self.mcp_servers, *self.remote_mcp_servers)]
        if len(set(names)) != len(names):
            raise ValueError("duplicate MCP server name")
        for remote in self.remote_mcp_servers:
            remote.check_progressive()
        return self


class TrajectoryConfig(BaseModel):
    """M7 durable trajectory evidence (never an execution semantic)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    store_root: str = "trajectory"

    @field_validator("store_root")
    @classmethod
    def _safe_store_root(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("trajectory.store_root must not be empty")
        path = Path(normalized)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("trajectory.store_root must be relative and traversal-free")
        return normalized


class SandboxConfig(BaseModel):
    """Trusted Atlas Sandbox selection (Atlas M5).

    Provider, image/snapshot, workspace, and network policy are deployment choices. Model output,
    tool arguments, and worker-profile text never reach this object.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: Literal["fake", "daytona", "opensandbox"] = "fake"
    endpoint: str = "localhost:8080"
    protocol: Literal["http", "https"] = "http"
    image: str | None = "python:3.12"
    snapshot: str | None = None
    workspace_root: str = "/workspace/project"
    network: Literal["none"] = "none"
    max_bundle_bytes: int = Field(default=64 * 1024 * 1024, ge=1024)
    timeout_minutes: int = Field(default=20, ge=1, le=120)
    ready_timeout_seconds: int = Field(default=180, ge=30, le=900)
    cpu: str = "1"
    memory: str = "1Gi"
    use_server_proxy: bool = True
    # Graph coding only. Disable to keep strict past-EOF errors for all reads.
    graph_read_offset_recovery: bool = True
    # Operator-only debug switch. Normal completion and failure both destroy the remote sandbox.
    retain_on_failure: bool = False

    @model_validator(mode="after")
    def _validate_trusted_selection(self) -> SandboxConfig:
        if self.network != "none":
            raise ValueError("Atlas M5 requires sandbox.network='none'")
        if self.workspace_root != "/workspace/project":
            raise ValueError("Atlas M5 workspace_root must be '/workspace/project'")
        if bool(self.image) == bool(self.snapshot):
            raise ValueError("sandbox requires exactly one of image or snapshot")
        selected = (self.image or self.snapshot or "").strip()
        if not selected or selected.lower() in {"latest", "stable", "lts"}:
            raise ValueError("sandbox requires a pinned image or snapshot")
        endpoint = self.endpoint.strip()
        if not endpoint or "://" in endpoint or "/" in endpoint:
            raise ValueError("sandbox.endpoint must be a host:port value without a scheme or path")
        if not self.cpu.strip() or not self.memory.strip():
            raise ValueError("sandbox CPU and memory limits must not be empty")
        return self


class AtlasConfig(BaseModel):
    """Top-level experiment configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: ProviderConfig = ProviderConfig()
    context: ContextConfig = ContextConfig()
    scheduler: SchedulerConfig = SchedulerConfig()
    placement: PlacementConfig = PlacementConfig()
    tools: ToolsConfig = ToolsConfig()
    trajectory: TrajectoryConfig = TrajectoryConfig()
    sandbox: SandboxConfig = SandboxConfig()
    pricing: Pricing | None = None


def load_config(path: str | Path) -> AtlasConfig:
    """Load and validate an experiment configuration from YAML."""

    text = Path(path).read_text(encoding="utf-8")
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ValueError(f"configuration root must be a mapping: {path}")
    return AtlasConfig.model_validate(data)
