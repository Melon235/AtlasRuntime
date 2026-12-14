"""Remote plan and explicit public egress contracts. All network hops are in memory."""

from __future__ import annotations

import ssl

import httpx
import pytest
from anycode.types import AgentInfo, ExecutionContext, TextBlock, ToolUseContext

from atlasos.planning import PlanningRun
from atlasos.planning.ir import PlanError
from atlasos.planning.remote import run_remote_plan
from atlasos.remote_mcp import RemoteCheckError
from atlasos.tools import mcp_http
from atlasos.tools.mcp_governance import MCPConnection
from atlasos.tools.remote_scope import read_tools
from tests.helpers.support_graph_coding_tools import ScriptedWorker, call, node
from tests.integration.test_graph_json_reply import _host, _proposal
from tests.unit.test_remote_mcp import HOST, IP, READ, TOKEN_ENV, WRITE, profile
from tests.unit.test_remote_mcp import wire as wire

PUBLIC = "1.1.1.1"
READER = "research_worker:compute"


def managed(**changes):
    return profile(
        **{
            "egress": "managed_proxy",
            "url": f"https://{HOST}/mcp",
            "auth_token_env": None,
            "private_ips": [],
            "tools": [READ],
            **changes,
        }
    )


@pytest.mark.parametrize(
    "change",
    [
        {"url": f"https://{HOST}:8443/mcp"},
        {"url": f"https://{PUBLIC}/mcp", "allowed_hosts": [PUBLIC]},
        {"url": "https://[2606:4700:4700::1111]/mcp", "allowed_hosts": ["2606:4700:4700::1111"]},
        {"ca_file": "/custom.pem"},
        {"private_ips": [IP]},
        {"allowed_hosts": [HOST, "other.test"]},
        {"tools": [READ, WRITE]},
        {"auth_token_env": TOKEN_ENV},
    ],
)
def test_managed_public_policy(change):
    assert profile().egress == "direct"
    with pytest.raises(ValueError):
        managed(**change)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not-a-url",
        "socks5://gateway.test",
        "http://user@gateway.test",
        "https://gateway.test/path",
        "http://gateway.test?key=test",
        "http://gateway.test:0",
    ],
)
def test_managed_requires_explicit_anonymous_proxy(raw, monkeypatch):
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", raw)
    with pytest.raises(ValueError, match="managed"):
        mcp_http._managed_proxy()


@pytest.mark.parametrize("egress", ["direct", "managed_proxy"])
async def test_egress_uses_one_target_and_stripsambient_headers(monkeypatch, egress):
    proxy = "http://gateway.test:3128"
    monkeypatch.setenv("HTTPS_PROXY", proxy)
    monkeypatch.setenv("NO_PROXY", "*")
    seen = []
    configured = []

    def handler(request):
        assert request.headers["host"] == HOST
        assert request.extensions["sni_hostname"] == HOST
        for header in ("Authorization", "Proxy-Authorization", "Cookie"):
            assert header not in request.headers
        seen.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://other.test/mcp"})

    def create(**kwargs):
        configured.append(kwargs)
        return httpx.MockTransport(handler)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", create)
    server = managed(egress=egress)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    async with mcp_http.PinnedHTTPS(server, PUBLIC, context, None) as transport:
        request = httpx.Request(
            "POST",
            server.url,
            headers={
                "Authorization": "ignored",
                "Proxy-Authorization": "ignored",
                "Cookie": "ignored",
            },
        )
        with pytest.raises(ValueError, match="redirect"):
            await transport.handle_async_request(request)
        with pytest.raises(ValueError, match="endpoint"):
            await transport.handle_async_request(httpx.Request("POST", "https://other.test/mcp"))
    assert seen == [HOST if egress == "managed_proxy" else PUBLIC]
    assert configured == [
        dict(
            verify=context,
            trust_env=False,
            retries=0,
            proxy=httpx.URL(proxy) if egress == "managed_proxy" else None,
        )
    ]


def test_worker_id_requires_explicit_identity():
    with pytest.raises(ValueError):
        MCPConnection(
            profile(),
            run_id="r",
            agent_id=None,
            worker_id="compute",
            emit=lambda _: None,
            permit=lambda: True,
        )


async def test_worker_id_run_and_agent_are_independent(wire):
    events = []
    conn = MCPConnection(
        profile(tools=[READ], allowed_agents=[READER, "research_worker:other"]),
        run_id="r",
        agent_id=READER,
        worker_id="compute",
        emit=events.append,
        permit=lambda: True,
    )
    await conn.connect()
    try:
        (definition,) = conn.definitions
        data = definition.input_model.model_validate({"q": "x"})

        async def read(agent=READER, worker="compute", run="r"):
            ctx = ToolUseContext(
                agent=AgentInfo(name=agent, role="worker", model="offline"),
                execution_context=ExecutionContext(
                    principal="user:test", attributes={"run_id": run, "worker_id": worker}
                ),
            )
            return await definition.execute(data, ctx)

        assert (await read(worker=READER)).is_error
        assert (await read(agent="research_worker:other")).is_error
        assert (await read(run="different")).is_error
        assert not wire.calls
        assert not (await read()).is_error
        assert len(wire.calls) == 1
        assert [e["node_id"] for e in events if e["kind"] == "mcp_dispatch"] == ["compute"]
    finally:
        await conn.close()


def test_worker_grants_preserve_native_tool_names():
    declared = profile(name="docs-a", tools=[{**READ, "name": "search.page"}])
    assert read_tools(declared, "main") == ("mcp_docs_a_search_page",)
    with pytest.raises(ValueError):
        read_tools(declared, READER)
    with pytest.raises(ValueError):
        read_tools(profile(), "main")
    with pytest.raises(ValueError):
        read_tools(profile(tools=[{**READ, "decision": "DENY"}]), "main")


def execution(tmp_path):
    request, explorer = _host(tmp_path)
    run = PlanningRun(request, explorer=explorer, limit_tokens=100_000, json_reply_hint=True)
    return {
        "run": run,
        "run_dir": tmp_path / "run",
        "model": "offline",
        "candidate": _proposal((), whole=True, as_json=True),
        "servers": {"compute": profile(tools=[READ], allowed_agents=[READER])},
    }


@pytest.mark.parametrize(
    "case", ["final", "unknown", "mismatch", "workspace", "write", "unavailable"]
)
async def test_plan_rejects_invalid_scope_before_invocation(wire, tmp_path, case):
    kwargs = execution(tmp_path)
    if case in ("unknown", "final"):
        actor = "research_worker:" + case
        kwargs["servers"][case] = profile(tools=[READ], allowed_agents=[actor])
    if case == "mismatch":
        kwargs["servers"]["compute"] = profile(tools=[READ])
    if case == "write":
        kwargs["servers"]["compute"] = profile(tools=[WRITE], allowed_agents=[READER])
    if case == "workspace":
        kwargs["candidate"] = kwargs["candidate"].model_copy(
            update={"nodes": (node("compute", reads=("input",)), node("final"))}
        )
    if case == "unavailable":
        kwargs["servers"]["compute"] = profile(
            tools=[{**READ, "name": "missing"}], allowed_agents=[READER]
        )
    with pytest.raises((ValueError, PlanError, RemoteCheckError)):
        await run_remote_plan(**kwargs, adapter_factory=lambda _: pytest.fail("agent started"))
    if case != "unavailable":
        assert not wire.methods
    assert not wire.calls


@pytest.mark.parametrize("case", ["success", "unavailable_tool", "bad_json"])
async def test_plan_uses_authorized_tool_and_delivery_gate(wire, tmp_path, case):
    tool = "mcp_docs_other" if case == "unavailable_tool" else "mcp_docs_lookup"
    output = '{"answer":"fixture answer"}' if case != "bad_json" else "incomplete"
    workers = {
        "compute": ScriptedWorker([call(tool, q="test"), TextBlock(text=output)], []),
        "final": ScriptedWorker([TextBlock(text="done")], []),
    }
    graph = await run_remote_plan(**execution(tmp_path), adapter_factory=workers.__getitem__)
    assert [t.name for t in workers["compute"].observed[0][1].tools or []] == ["mcp_docs_lookup"]
    assert [e["kind"] for e in graph.events["compute"]][-1] == "mcp_closed"
    assert not graph.events["final"]
    expected = (
        [] if case == "unavailable_tool" else [{"name": "lookup", "arguments": {"q": "test"}}]
    )
    assert wire.calls == expected
    if case == "success":
        assert graph.execution.status == "succeeded"
        assert graph.execution.final_output == "done"
        assert not workers["final"].observed[0][1].tools
        assert "fixture answer" in str(workers["final"].observed[0][0])
    else:
        assert graph.execution.nodes["compute"].reason_code == (
            "MCP_TOOL_FAILED" if case == "unavailable_tool" else "CONTEXT_INVALID"
        )
        assert graph.execution.nodes["final"].reason_code == "BLOCKED_DEPENDENCY"
        assert not workers["final"].observed
