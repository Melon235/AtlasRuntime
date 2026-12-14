"""Immutable Host-only MCP declarations. Safe to import without the optional MCP SDK."""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from anycode.types import MCPServerConfig, MCPTrustPolicy
from pydantic import BaseModel, ConfigDict, Field, model_validator

_NAME = r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$"
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PRIVATE = tuple(
    ipaddress.ip_network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


class RemoteCheckError(ValueError):
    """Only a local stage identifier can appear in diagnostics."""

    def __init__(self, stage: str):
        super().__init__(f"remote MCP validation or discovery failed ({stage})")


class RemoteTool(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, hide_input_in_errors=True, revalidate_instances="always"
    )
    name: str = Field(pattern=_NAME, max_length=64)
    decision: Literal["DENY", "ALLOW", "REQUIRE_HUMAN"] = "DENY"
    side_effecting: bool = Field(default=True, strict=True)
    description: str = Field(default="", max_length=512)
    schema_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def check_effect(self):
        if self.side_effecting and self.decision == "ALLOW":
            raise ValueError("remote writes require human review")
        return self


class RemoteMCPServer(BaseModel):
    """One exact HTTPS endpoint, authorized independently from the tool grants."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, hide_input_in_errors=True, revalidate_instances="always"
    )
    name: str = Field(pattern=_NAME, max_length=32)
    transport: Literal["streamable-http"] = "streamable-http"
    url: str = Field(max_length=2048, repr=False)
    allowed_hosts: tuple[str, ...] = Field(min_length=1, max_length=32)
    private_ips: tuple[str, ...] = Field(default=(), max_length=32)
    egress: Literal["direct", "managed_proxy"] = "direct"
    auth_token_env: str | None = Field(
        default=None, pattern=r"^ATLASOS_MCP_[A-Z0-9_]+$", max_length=128, repr=False
    )
    ca_file: Path | None = Field(default=None, repr=False)
    allowed_agents: tuple[str, ...] = Field(default=("main",), min_length=1, max_length=64)
    timeout: float = Field(default=15.0, gt=0, le=120, strict=True)
    tools: tuple[RemoteTool, ...] = Field(default=(), max_length=64)

    def check_address(self, value: str) -> str:
        ip = ipaddress.ip_address(value)
        if isinstance(ip, ipaddress.IPv6Address) and (
            ip.ipv4_mapped or ip.scope_id or ip.sixtofour or ip.teredo
        ):
            raise ValueError("unsupported remote MCP address")
        if any(ip in subnet for subnet in _PRIVATE):
            if str(ip) not in self.private_ips:
                raise ValueError("private MCP address needs an exact Host grant")
        elif (
            not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_unspecified
        ):
            raise ValueError("remote MCP address not allowed")
        return str(ip)

    @model_validator(mode="after")
    def check_endpoint(self):
        if (
            not self.url.isascii()
            or not self.url.isprintable()
            or any(c in self.url for c in (" ", "\\", "?", "#", "%", "@"))
        ):
            raise ValueError("expected a plain HTTPS endpoint without credentials or query")
        uri = urlsplit(self.url)
        host = uri.hostname or ""
        if (
            uri.scheme != "https"
            or not host
            or uri.port == 0
            or uri.netloc.endswith(":")
            or host == "localhost"
            or host.endswith(".localhost")
            or host not in self.allowed_hosts
            or any(p in (".", "..") for p in uri.path.split("/"))
        ):
            raise ValueError("remote MCP requires an explicitly allowed HTTPS host")
        for address in self.private_ips:
            ip = ipaddress.ip_address(address)
            if str(ip) != address or not any(ip in subnet for subnet in _PRIVATE):
                raise ValueError("expected canonical private IP addresses")
        for allowed in self.allowed_hosts:
            try:
                ipaddress.ip_address(allowed)
            except ValueError:
                if (
                    len(allowed) > 253
                    or not all(_LABEL.fullmatch(s) for s in allowed.split("."))
                    or allowed.split(".")[-1].isdigit()
                ):
                    raise ValueError("invalid MCP host allowlist") from None
            else:
                self.check_address(allowed)
        if self.ca_file is not None and not self.ca_file.is_absolute():
            raise ValueError("remote MCP CA file must be an absolute path")
        # Public, anonymous queries only. A trusted egress gateway owns final DNS.
        if self.egress == "managed_proxy" and (
            self.auth_token_env
            or self.private_ips
            or self.ca_file
            or uri.port not in (None, 443)
            or len(self.allowed_hosts) != 1
            or "." not in host
            or host[-1].isdigit()
            or any(
                t.decision == "REQUIRE_HUMAN" or (t.decision == "ALLOW" and t.side_effecting)
                for t in self.tools
            )
        ):
            raise ValueError("managed egress requires a single public, anonymous read-only service")
        names = {t.name.replace("-", "_").replace(".", "_") for t in self.tools}
        if any(
            not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}", a) for a in self.allowed_agents
        ):
            raise ValueError("invalid MCP agent identity")
        if len(names) != len(self.tools):
            raise ValueError("duplicate or ambiguous MCP tool grants")
        return self

    def check_progressive(self) -> None:
        if any(tool.decision == "REQUIRE_HUMAN" for tool in self.tools):
            raise ValueError("use the approval-enabled Workbench for reviewed remote tools")

    def client_config(self) -> MCPServerConfig:
        return MCPServerConfig(
            name=self.name,
            transport=self.transport,
            url=self.url,
            auth_token_env=self.auth_token_env,
            timeout=self.timeout,
            trust=MCPTrustPolicy(allow_stdio=False, allowed_hosts=self.allowed_hosts),
        )


def read_remote_server(path: Path) -> RemoteMCPServer:
    """Loaded by the Host CLI only. Never echo a malformed file or credentials."""
    try:
        with path.open("rb") as f:
            raw = f.read(65537)
        if len(raw) <= 65536:
            return RemoteMCPServer.model_validate_json(raw)
    except (OSError, ValueError):
        pass
    raise ValueError("invalid remote MCP declaration; check HTTPS, grants and environment names")
