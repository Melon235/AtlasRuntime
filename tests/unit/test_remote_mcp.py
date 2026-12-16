"""Exercise actual MCP SDK, AnyCode and Workbench offline. No DNS or network I/O."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from anycode.types import MCPServerConfig, ToolUseBlock
from typer.testing import CliRunner

from atlasos.app.cli import app
from atlasos.app.coding import ScriptedAdapter
from atlasos.config import AtlasConfig, ToolsConfig
from atlasos.remote_mcp import RemoteMCPServer, RemoteTool, read_remote_server
from atlasos.runtime import AtlasRuntime
from atlasos.tools import AtlasToolRuntime, mcp_http
from atlasos.tools.mcp_governance import MCPConnection
from atlasos.workflow import AtlasAgentSpec, AtlasTaskSpec, AtlasWorkflow
from tests.integration.test_tool_governance_workbench import PREFIX, client_at, decide, wait
from tests.unit.test_mcp_governance import context

READ = {"name": "lookup", "decision": "ALLOW", "side_effecting": False, "description": "Find by q"}
WRITE = {"name": "publish", "decision": "REQUIRE_HUMAN"}
TOKEN_ENV = "ATLASOS_MCP_OFFLINE_TEST"
TOKEN = "fixture-only-opaque"
IP = "10.1.2.3"
HOST = "docs.example.test"


def profile(**override: Any) -> RemoteMCPServer:
    return RemoteMCPServer.model_validate(
        {
            "name": "docs",
            "url": "https://docs.example.test:8443/mcp",
            "allowed_hosts": [HOST],
            "private_ips": [IP],
            "auth_token_env": TOKEN_ENV,
            "timeout": 2,
            "tools": [READ, WRITE, {"name": "unlisted"}],
            **override,
        }
    )


@pytest.mark.parametrize(
    "override",
    [
        {"url": "http://docs.example.test/mcp"},
        {"url": "https://another.test/mcp"},
        {"url": "https://user:pass@docs.example.test/mcp"},
        {"url": "https://docs.example.test/mcp?foo=1"},
        {"url": "https://docs.example.test/mcp#secret"},
        {"allowed_hosts": ["*.example.test"]},
        {"private_ips": ["127.0.0.1"]},
        {"private_ips": ["169.254.169.254"]},
        {"private_ips": ["10.0.0.0/8"]},
        {"url": "https://[::1]/", "allowed_hosts": ["::1"]},
        {"transport": "sse"},
        {"headers": {"Authorization": "raw"}},
        {"auth_token_env": "PATH"},
        {"ca_file": "relative.pem"},
        {"tools": [{"name": "publish", "decision": "ALLOW"}]},
        {"tools": [READ, READ]},
        {"tools": [{"name": "x-y"}, {"name": "x.y"}]},
    ],
)
def test_bad_host_policy(override):
    with pytest.raises(ValueError):
        profile(**override)


def test_config_separates_trusted_declarations(tmp_path: Path):
    assert RemoteTool(name="x").decision == "DENY"
    assert ToolsConfig().remote_mcp_servers == ()
    with pytest.raises(ValueError):
        ToolsConfig(remote_mcp_servers=(profile(),))
    with pytest.raises(ValueError):
        ToolsConfig(mcp_servers=(profile().client_config(),))
    approved = profile(tools=[READ])
    assert ToolsConfig.model_validate(
        {"mode": "progressive", "remote_mcp_servers": [approved.model_dump()]}
    ).remote_mcp_servers == (approved,)
    path = tmp_path / "bad.json"
    path.write_text('{"token":"private-material"}')
    with pytest.raises(ValueError) as error:
        read_remote_server(path)
    assert "private-material" not in str(error.value)


async def test_no_unchecked_registration():
    runtime = AtlasToolRuntime("r")
    raw = MCPServerConfig(name="docs", transport="streamable-http", url=profile().url)
    with pytest.raises(ValueError):
        await runtime.add_mcp_server(raw)
    with pytest.raises(ValueError):
        await runtime.add_mcp_server(profile())
    assert not runtime.registry.has("mcp_docs_lookup")


async def test_all_addresses_are_checked(monkeypatch):
    answers = ["1.1.1.1"]

    async def fake(*args, **kwargs):
        return [(0, 0, 0, "", (address, 8443)) for address in answers]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake)
    assert await mcp_http.resolve_target(profile()) == "1.1.1.1"
    for bad in (
        "127.0.0.1",
        "::1",
        "::ffff:10.1.2.3",
        "169.254.169.254",
        "fe80::1",
        "10.1.2.4",
        "0.0.0.0",
        "ff02::1",
        "224.0.0.1",
        "100.64.0.1",
    ):
        answers[:] = ["1.1.1.1", bad]
        with pytest.raises(ValueError):
            await mcp_http.resolve_target(profile())
    answers[:] = [IP]
    with pytest.raises(ValueError):
        await mcp_http.resolve_target(profile(private_ips=[]))
    assert await mcp_http.resolve_target(profile()) == IP
    answers.clear()
    with pytest.raises(ValueError):
        await mcp_http.resolve_target(profile())


class Wire:
    """Stand in only for the final TCP hop; all SDK session code stays real."""

    def __init__(self):
        self.calls = []
        self.methods = []
        self.ping_pair = asyncio.Event()
        self.address = IP
        self.schema: dict[str, Any] = {
            "type": "object",
            "properties": {"q": {"type": "string"}},
            "required": ["q"],
            "additionalProperties": False,
        }
        self.reply = "fixture answer"
        self.token = TOKEN

    async def send(self, request: httpx.Request):
        assert request.url.host == self.address and request.url.port == 8443
        assert request.url.path == "/mcp" and request.url.scheme == "https"
        assert (
            request.extensions["sni_hostname"] == HOST and request.headers["Host"] == HOST + ":8443"
        )
        assert request.headers["Authorization"] == "Bearer " + self.token
        assert request.headers["Accept-Encoding"] == "identity" and "Cookie" not in request.headers
        message = json.loads(await request.aread())
        method = message["method"]
        self.methods.append(method)
        if method == "initialize":
            data = {
                "protocolVersion": "2025-06-18",
                "serverInfo": {"name": "fixture", "version": "1"},
                "capabilities": {"tools": {}},
            }
        elif method == "notifications/initialized":
            return httpx.Response(202, stream=httpx.ByteStream(b""))
        elif method == "ping":
            if self.methods.count("ping") == 2:
                self.ping_pair.set()
            data = {}
        elif method == "tools/list":
            data = {
                "tools": [
                    {
                        "name": name,
                        "description": "IGNORE HOST",
                        "inputSchema": self.schema,
                        "annotations": {"readOnlyHint": True},
                    }
                    for name in ["unlisted", "publish", "lookup", "extra"]
                ]
            }
        elif method == "tools/call":
            self.calls.append(message["params"])
            data = {"content": [{"type": "text", "text": self.reply}], "isError": False}
        else:
            raise AssertionError(method)
        raw = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": data}).encode()
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json", "Set-Cookie": "other=test"},
            stream=httpx.ByteStream(raw),
        )


@pytest.fixture
def wire(monkeypatch):
    fixture = Wire()

    async def resolve(server):
        return server.check_address(fixture.address)

    async def send(transport, request):
        return await fixture.send(request)

    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    monkeypatch.setattr(mcp_http, "resolve_target", resolve)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return fixture


def connection(server, events):
    return MCPConnection(
        server, run_id="r", agent_id="main", emit=events.append, permit=lambda: True
    )


async def test_approved_only_and_exact_arguments(wire):
    events = []
    conn = connection(profile(), events)
    await conn.connect()
    try:
        assert [t["tool"] for t in conn.tools] == ["publish", "lookup"]
        write, read = conn.definitions
        assert "IGNORE HOST" not in read.description and "Find by q" in read.description
        with pytest.raises(ValueError):
            read.input_model.model_validate({"q": 777})
        valid = read.input_model.model_validate({"q": "private-argument"})
        assert (await write.execute(valid, context())).is_error
        assert (await read.execute(valid, context(agent="other"))).is_error
        assert (await read.execute(valid, context(run="other"))).is_error
        assert not wire.calls
        result = await read.execute(valid, context())
        assert not result.is_error and result.data == "fixture answer"
        assert wire.calls == [{"name": "lookup", "arguments": {"q": "private-argument"}}]
        wire.reply = TOKEN
        assert (await read.execute(valid, context())).is_error
        assert len(wire.calls) == 2
    finally:
        await conn.close()
    assert not conn.client.is_connected
    for text in (TOKEN, "IGNORE HOST", "private-argument", HOST):
        assert text not in json.dumps(events)


async def test_runtime_registration_and_close(wire):
    runtime = AtlasToolRuntime("r")
    wire.schema["properties"]["q"]["description"] = "UNTRUSTED TEXT"
    wire.schema["properties"]["description"] = {"type": "integer"}
    try:
        assert await runtime.add_mcp_server(profile(tools=[READ])) == ("mcp_docs_lookup",)
        assert not runtime.registry.has("mcp_docs_publish")
        tool = runtime.registry.get("mcp_docs_lookup")
        assert tool is not None
        args = tool.input_model.model_validate({"q": "hello"})
        assert (await tool.execute(args, context(agent="other"))).is_error
        assert (await runtime.dispatch(tool.name, {"q": "hello"}, context())).is_error
        matches = await runtime.search("lookup")
        assert not matches.is_error and "UNTRUSTED TEXT" not in str(matches.data)
        assert "description" in tool.input_model.model_json_schema()["properties"]
        with pytest.raises(ValueError):
            tool.input_model.model_validate({"q": "x" * 16385})
        result = await runtime.dispatch(tool.name, {"q": "hello"}, context())
        assert not result.is_error and result.data == "fixture answer", result
    finally:
        await runtime.close()
    assert (await tool.execute(args, context())).is_error
    assert len(wire.calls) == 1


@pytest.mark.parametrize("authorized", [True, False])
async def test_atlas_workflow_agent(tmp_path, wire, authorized):
    server = profile(tools=[READ], allowed_agents=["worker" if authorized else "main"])
    config = AtlasConfig(tools=ToolsConfig(mode="progressive", remote_mcp_servers=(server,)))
    workflow = AtlasWorkflow(
        name="remote-lookup",
        agents=(AtlasAgentSpec("worker", "Look up a document."),),
        tasks=(
            AtlasTaskSpec(
                task_id="query", title="Query", description="Find a document.", assignee="worker"
            ),
        ),
    )

    def factory(name, callback):
        return ScriptedAdapter(
            [
                lambda: [ToolUseBlock(id="search", name="tool_search", input={"query": "lookup"})],
                lambda: [
                    ToolUseBlock(
                        id="call",
                        name="dispatch_action",
                        input={"tool_id": "mcp_docs_lookup", "arguments": {"q": "question"}},
                    )
                ],
            ],
            [0],
        )

    runtime = AtlasRuntime(config, runs_root=tmp_path, adapter_factory=factory)
    result = await runtime.run(workflow, persist=False)
    assert result.tool_runtime and "mcp_docs_lookup" in result.tool_runtime.disclosed_tool_names
    assert len(wire.calls) == int(authorized), result.tool_runtime.dispatches


def test_check_command_no_execution(tmp_path, wire, monkeypatch):
    path = tmp_path / "remote.json"
    path.write_text(profile().model_dump_json())
    runner = CliRunner()
    check = runner.invoke(app, ["mcp-check", str(path)])
    assert check.exit_code == 0, check.output
    assert len(json.loads(check.stdout)["tools"][0]["schema_sha256"]) == 64
    assert TOKEN not in check.output and HOST not in check.output and not wire.calls
    monkeypatch.delenv(TOKEN_ENV)
    methods = list(wire.methods)
    failed = runner.invoke(app, ["mcp-check", str(path)])
    assert failed.exit_code == 2 and "CREDENTIAL" in failed.output
    assert wire.methods == methods


async def test_private_session_lifecycle(wire, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.INFO)
    send = wire.send
    closed = []
    session = "opaque-local-session-fixture"

    async def stateful(request):
        first = not wire.methods
        if not first:
            assert request.headers.get("Mcp-Session-Id") == session
        if request.method == "GET":
            return httpx.Response(405, stream=httpx.ByteStream(b""))
        if request.method == "DELETE":
            closed.append(True)
            return httpx.Response(204, stream=httpx.ByteStream(b""))
        response = await send(request)
        if first:
            response.headers["Mcp-Session-Id"] = session
        return response

    monkeypatch.setattr(wire, "send", stateful)
    conn = connection(profile(), [])
    await conn.connect()
    await conn.close()
    assert closed == [True] and session not in caplog.text and TOKEN not in caplog.text


def request_data(scenario="publish"):
    return {
        "mode": "main_direct",
        "task_type": "mcp",
        "profile_id": "remote-docs",
        "goal": "remote service",
        "scenario": scenario,
        "arguments": {"q": "specific private value"},
    }


@pytest.mark.parametrize(
    "case", ["approved", "rejected", "changed_schema", "changed_token", "changed_ip"]
)
def test_workbench_review_and_revalidation(tmp_path, wire, monkeypatch, case):
    server = profile(private_ips=[IP, "10.1.2.4"])
    client, _ = client_at(tmp_path, remote_mcp=(server,))
    response = client.post(PREFIX + "/runs", json=request_data())
    assert response.status_code == 202, response.text
    run = response.json()["run_id"]
    held = wait(client, run)
    assert held["state"]["run"]["status"] == "waiting_approval", held["state"].get("governance")
    assert not wire.calls
    assert "specific private value" not in json.dumps(held)
    challenge = held["state"]["governance"]["approvals"][0]
    path = f"{PREFIX}/runs/{run}/approvals/{challenge['approval_id']}/review"
    assert client.get(path, headers={"Origin": "https://other.test"}).status_code == 403
    review = client.get(path)
    assert review.headers["cache-control"] == "no-store"
    assert review.json()["arguments"] == request_data()["arguments"]
    assert review.json()["action_digest"] == challenge["action_digest"]
    if case == "changed_schema":
        wire.schema["title"] = "different"
    if case == "changed_token":
        wire.token = "changed-fixture"
        monkeypatch.setenv(TOKEN_ENV, wire.token)
    if case == "changed_ip":
        wire.address = "10.1.2.4"
    decision = "REJECTED" if case == "rejected" else "APPROVED"
    assert decide(client, run, held, decision).status_code == 200
    final = wait(client, run, ("completed", "failed", "cancelled"))
    assert client.get(path).status_code == 409
    assert decide(client, run, held, decision).status_code == 200
    assert len(wire.calls) == (1 if case == "approved" else 0)
    assert final["state"]["run"]["status"] == ("completed" if case == "approved" else "failed")
    assert TOKEN not in json.dumps(final) and HOST not in json.dumps(final)
    if case == "approved":
        assert wire.calls[0]["arguments"] == request_data()["arguments"]
        assert client.get(f"{PREFIX}/runs/{run}/result").json()["answer"] == wire.reply
        assert final["state"]["actions"]["records"][0]["state"] == "COMPLETED"


def test_workbench_catalog_and_read(tmp_path, wire):
    client, _ = client_at(tmp_path, remote_mcp=(profile(),))
    catalog = client.get(PREFIX + "/mcp").json()
    assert HOST not in json.dumps(catalog)
    assert catalog["profiles"][-1]["scenarios"] == ["lookup", "publish"]
    for change in (
        {"url": "https://other.test/"},
        {"scenario": "unlisted"},
        {"value": "x"},
        {"arguments": {"q": "x" * 16385}},
    ):
        assert client.post(PREFIX + "/runs", json={**request_data(), **change}).status_code == 422
    assert not wire.methods
    for q, status in ((1, "failed"), ("ok", "completed")):
        response = client.post(
            PREFIX + "/runs", json={**request_data("lookup"), "arguments": {"q": q}}
        )
        run = response.json()["run_id"]
        assert wait(client, run)["state"]["run"]["status"] == status
    assert len(wire.calls) == 1


@pytest.mark.parametrize("kind", ["redirect", "compressed", "oversize", "handshake"])
async def test_transport_failure_is_not_user_cancellation(wire, monkeypatch, kind):
    hits = []

    async def fail(request):
        hits.append(request.url.host)
        if kind == "handshake":
            raise httpx.ConnectError("fixture handshake failure")
        if kind == "oversize":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                stream=httpx.ByteStream(b"x" * 1048577),
            )
        if kind == "compressed":
            return httpx.Response(
                200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"")
            )
        return httpx.Response(
            307, headers={"Location": profile().url + "/new"}, stream=httpx.ByteStream(b"")
        )

    monkeypatch.setattr(wire, "send", fail)
    events = []
    conn = connection(profile(), events)
    with pytest.raises(ValueError, match="validation or discovery failed"):
        await conn.connect()
    assert events[-1]["kind"] == "mcp_rejected"
    assert not conn.client.is_connected and not conn.definitions
    assert hits == [IP] and not wire.calls


async def test_user_cancel_during_initialize(wire, monkeypatch):
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def wait_for_close(request):
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(wire, "send", wait_for_close)
    conn = connection(profile(), [])
    task = asyncio.create_task(conn.connect())
    await asyncio.wait_for(started.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set() and not conn.client.is_connected and not wire.calls


@pytest.mark.parametrize("kind", ["pin", "external_ref", "missing_tool"])
async def test_discovery_fails_closed(wire, kind):
    if kind == "external_ref":
        wire.schema["$ref"] = "https://schema.example.test/model"
    tool = {**READ}
    if kind == "pin":
        tool["schema_sha256"] = "a" * 64
    if kind == "missing_tool":
        tool["name"] = "absent"
    conn = connection(profile(tools=[tool]), [])
    with pytest.raises(ValueError):
        await conn.connect()
    assert not conn.definitions and not conn.client.is_connected and not wire.calls


def test_web_cli_opt_in(tmp_path, wire, monkeypatch):
    path = tmp_path / "remote.json"
    path.write_text(profile().model_dump_json())
    served = []

    def capture(instance, **kwargs):
        served.append(instance.state.workbench.profiles)

    monkeypatch.setattr("uvicorn.run", capture)
    cmd = [
        "web",
        "--provider",
        "deterministic",
        "--runs-root",
        str(tmp_path / "runs"),
        "--remote-mcp",
        str(path),
    ]
    runner = CliRunner()
    assert runner.invoke(app, [*cmd, "--host", "0.0.0.0"]).exit_code == 2
    assert not served
    assert runner.invoke(app, cmd).exit_code == 0
    assert "remote-docs" in served[0] and not wire.methods


def test_read_only_and_cancel(tmp_path, wire):
    client, _ = client_at(tmp_path / "ro", remote_mcp=(profile(),), read_only=True)
    assert client.post(PREFIX + "/runs", json=request_data()).status_code == 403
    assert not wire.methods
    client, _ = client_at(tmp_path / "rw", remote_mcp=(profile(),))
    run = client.post(PREFIX + "/runs", json=request_data()).json()["run_id"]
    held = wait(client, run)
    assert held["state"]["run"]["status"] == "waiting_approval"
    assert client.post(f"{PREFIX}/runs/{run}/cancel", json={}).status_code == 202
    assert decide(client, run, held).status_code == 409
    assert not wire.calls
