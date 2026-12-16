"""Host-pinned HTTPS transport for AnyCode MCP. The MCP SDK owns the wire protocol."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
from collections.abc import AsyncIterator
from typing import Any

import httpx
from anycode.mcp.client import MCPClient
from anycode.types import MCPToolInfo
from mcp.client.streamable_http import streamable_http_client

from atlasos.remote_mcp import RemoteMCPServer

_PROCESS_KEY = secrets.token_bytes(32)
_MAX_RESPONSE = 1024 * 1024


async def resolve_target(server: RemoteMCPServer) -> str:
    """Check all local answers. Direct egress uses that numeric IP for the TCP connection."""
    url = httpx.URL(server.url)
    host = url.raw_host.decode("ascii")
    if host not in server.allowed_hosts:
        raise ValueError("unexpected MCP endpoint authority")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        rows = await asyncio.get_running_loop().getaddrinfo(
            host,
            url.port or 443,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )
        addresses = [server.check_address(str(row[4][0])) for row in rows]
        if not addresses:
            raise ValueError("MCP host has no usable address") from None
        return addresses[0]
    return server.check_address(host)


def _tls(server: RemoteMCPServer) -> tuple[ssl.SSLContext, str]:
    if server.ca_file is None:
        return ssl.create_default_context(), "system"
    with server.ca_file.open("rb") as file:
        pem = file.read(1024 * 1024 + 1)
    if len(pem) > 1024 * 1024:
        raise ValueError("invalid MCP trust bundle")
    return ssl.create_default_context(cadata=pem.decode("ascii")), hashlib.sha256(pem).hexdigest()


class _LimitedStream(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream):
        self.stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        remaining = _MAX_RESPONSE
        async for chunk in self.stream:
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("MCP response exceeded limit")
            yield chunk

    async def aclose(self) -> None:
        await self.stream.aclose()


def _managed_proxy() -> httpx.URL:
    """Use only the Host-selected gateway. Never fall back to a direct connection."""
    raw = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not raw:
        raise ValueError("managed HTTPS proxy is not configured")
    if (
        not raw.isascii()
        or not raw.isprintable()
        or any(ch in raw for ch in (" ", "@", "?", "#", "\\", "%"))
    ):
        raise ValueError("unsupported managed HTTPS proxy")
    try:
        proxy = httpx.URL(raw)
    except httpx.InvalidURL:
        raise ValueError("unsupported managed HTTPS proxy") from None
    if (
        proxy.scheme not in ("http", "https")
        or not proxy.host
        or proxy.userinfo
        or proxy.raw_path != b"/"
        or proxy.fragment
        or proxy.port == 0
    ):
        raise ValueError("unsupported managed HTTPS proxy")
    return proxy


class PinnedHTTPS(httpx.AsyncBaseTransport):
    """Pin the endpoint and TLS authority. Only direct egress owns the final TCP address."""

    def __init__(
        self, server: RemoteMCPServer, address: str, context: ssl.SSLContext, token: str | None
    ):
        self.endpoint = httpx.URL(server.url)
        if self.endpoint.raw_host.decode("ascii") not in server.allowed_hosts:
            raise ValueError("unexpected MCP endpoint authority")
        self.address = server.check_address(address)
        self._token = token
        self._session_id: str | None = None
        self.target = self.endpoint.copy_with(host=self.address)
        proxy = None
        if server.egress == "managed_proxy":
            if token is not None:
                raise ValueError("managed MCP egress is anonymous")
            proxy = _managed_proxy()
            # CONNECT must carry the allowed DNS name so the managed gateway can apply its
            # own policy. TLS still verifies that DNS name. No direct-IP fallback is allowed.
            self.target = self.endpoint
        self._http = httpx.AsyncHTTPTransport(
            verify=context, trust_env=False, retries=0, proxy=proxy
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url != self.endpoint or request.method not in {"GET", "POST", "DELETE"}:
            raise ValueError("MCP request outside Host endpoint")
        headers = httpx.Headers(request.headers)
        headers["Host"] = self.endpoint.netloc.decode("ascii")
        headers["Accept-Encoding"] = "identity"
        for name in ("Cookie", "Authorization", "Proxy-Authorization"):
            headers.pop(name, None)
        if self._token:
            headers["Authorization"] = "Bearer " + self._token
        # The SDK logs received session IDs at INFO. Keep the actual value at the
        # transport boundary. This transport belongs to exactly one MCP session.
        if "mcp-session-id" in headers:
            if headers["mcp-session-id"] != "atlas-private" or not self._session_id:
                raise ValueError("unexpected MCP session")
            headers["mcp-session-id"] = self._session_id
        pinned = httpx.Request(
            request.method,
            self.target,
            headers=headers,
            stream=request.stream,
            extensions={
                **request.extensions,
                "sni_hostname": self.endpoint.raw_host.decode("ascii"),
            },
        )
        response = await self._http.handle_async_request(pinned)
        if (
            response.is_redirect
            or response.headers.get("content-encoding", "identity") != "identity"
            or not isinstance(response.stream, httpx.AsyncByteStream)
        ):
            await response.aclose()
            raise ValueError("MCP redirect or unsupported response")
        response.headers.pop("set-cookie", None)
        if "mcp-session-id" in response.headers:
            session_id = response.headers["mcp-session-id"]
            if not re.fullmatch(r"[!-~]{1,2048}", session_id) or (
                self._session_id is not None and self._session_id != session_id
            ):
                await response.aclose()
                raise ValueError("invalid MCP session identity")
            self._session_id = session_id
            response.headers["mcp-session-id"] = "atlas-private"
        response.stream = _LimitedStream(response.stream)
        return response

    async def aclose(self) -> None:
        self._token = None
        self._session_id = None
        await self._http.aclose()


class RemoteClient(MCPClient):
    """Own SDK task groups in one isolated task. A failed TLS handshake must not cancel a run."""

    def __init__(self, server: RemoteMCPServer):
        super().__init__(server.client_config())
        self.server = server
        self.stage = "CREDENTIAL"
        self._token: str | None = None
        self.binding: tuple[str, ...] = ()
        self._owner: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    def _check_text(self, text: str) -> None:
        if self._token and self._token in text:
            raise ValueError("remote MCP returned protected material")

    async def _connect_http(self, session_cls: type) -> None:
        server = self.server
        async with asyncio.timeout(server.timeout):
            self.stage = "CREDENTIAL"
            if server.auth_token_env:
                token = os.environ.get(server.auth_token_env, "")
                if not re.fullmatch(r"[!-~]{1,8192}", token):
                    raise ValueError("MCP credential unavailable")
                self._token = token
            self.stage = "DNS_ADDRESS_POLICY"
            address = await resolve_target(server)
            self.stage = "CA_BUNDLE"
            context, ca = await asyncio.to_thread(_tls, server)
            # Bind approvals to the same credential without persisting a reusable token hash.
            credential = (
                hmac.digest(_PROCESS_KEY, self._token.encode(), "sha256").hex()
                if self._token
                else ""
            )
            self.binding = (address, ca, credential)
            self.stage = "HTTPS_TLS_INITIALIZE"
            transport = PinnedHTTPS(server, address, context, self._token)
            self._stop = asyncio.Event()
            ready = asyncio.Event()
            self._owner = asyncio.create_task(self._serve(session_cls, transport, ready))
            await ready.wait()
            if self._session is None:
                raise ValueError("remote MCP connection failed")

    async def _serve(self, session_cls: type, transport: PinnedHTTPS, ready: asyncio.Event) -> None:
        # AnyIO cancels the task that entered its scope on a background transport error.
        # Keep that cancellation isolated and let the caller observe a closed session.
        try:
            async with (
                httpx.AsyncClient(
                    transport=transport,
                    timeout=self.server.timeout,
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                streamable_http_client(self.server.url, http_client=client) as streams,
                session_cls(streams[0], streams[1]) as session,
            ):
                await session.initialize()
                self._session = session
                ready.set()
                await self._stop.wait()
        finally:
            self._session = None
            self._connected = False
            ready.set()

    async def discover_tools(self) -> list[MCPToolInfo]:
        self.stage = "TOOL_DISCOVERY"
        session = self._session
        if not session:
            raise RuntimeError("remote MCP unavailable")
        available = []
        names = set()
        granted = {tool.name for tool in self.server.tools if tool.decision != "DENY"}
        cursor = None
        async with asyncio.timeout(self.server.timeout):
            for _ in range(8):
                page = await session.list_tools(cursor=cursor)
                for tool in page.tools:
                    if len(names) >= 256 or tool.name in names:
                        raise ValueError("invalid remote MCP inventory")
                    names.add(tool.name)
                    if tool.name not in granted:
                        continue
                    raw = json.dumps(tool.inputSchema, ensure_ascii=False, allow_nan=False)
                    if len(raw.encode()) > 65536 or tool.inputSchema.get("type") != "object":
                        raise ValueError("unsupported remote MCP schema")
                    self._check_text(raw)
                    available.append(
                        MCPToolInfo(
                            server=self.server.name,
                            name=tool.name,
                            description="",
                            input_schema=tool.inputSchema,
                            side_effecting=True,
                        )
                    )
                cursor = page.nextCursor
                if not cursor:
                    break
            else:
                raise ValueError("remote MCP inventory exceeds page limit")
        if not granted or not granted.issubset(names):
            raise ValueError("remote MCP grant unavailable")
        self.stage = "TOOL_SCHEMA"
        self._tools = available
        return list(available)

    async def send_ping(self) -> None:
        """Send an MCP protocol ping through the already admitted SDK session."""
        session = self._session
        if session is None:
            raise RuntimeError("remote MCP unavailable")
        async with asyncio.timeout(self.server.timeout):
            await session.send_ping()

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self._session or tool_name not in {t.name for t in self._tools}:
            raise ValueError("remote MCP tool not admitted")
        async with asyncio.timeout(self.server.timeout):
            result = await self._session.call_tool(tool_name, arguments)
        if result.isError:
            return {"content": "Remote MCP reported an error", "is_error": True}
        if any(c.type != "text" for c in result.content):
            raise ValueError("only text or structured MCP results are supported")
        text = "\n".join(c.text for c in result.content)
        if not text and result.structuredContent is not None:
            text = json.dumps(result.structuredContent, ensure_ascii=False, allow_nan=False)
        self._check_text(text)
        return {"content": text, "is_error": False}

    async def disconnect(self) -> None:
        try:
            owner, self._owner = self._owner, None
            if owner:
                self._stop.set()
                if self._session is None and not owner.done():
                    owner.cancel()
                # Retrieve SDK errors here. Never pass exception groups or HTTP details
                # through to the agent, approval UI or parent task.
                done, _ = await asyncio.wait([owner], timeout=self.server.timeout)
                if not done:
                    owner.cancel()
                await asyncio.gather(owner, return_exceptions=True)
            await super().disconnect()
        finally:
            self._token = None
            self._session = None
            self.binding = ()
