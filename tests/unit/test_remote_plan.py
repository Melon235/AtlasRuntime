"""Remote plan and explicit public egress contracts. All network hops are in memory."""

from __future__ import annotations

import ssl

import httpx
import pytest
from anycode.types import AgentInfo, ExecutionContext, TextBlock, ToolUseBlock, ToolUseContext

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


def contracted(tmp_path, *, auto=False):
    from atlasos.planning.ir import ContextContract
    from atlasos.planning.read_contract import ReadContract, ReadRule

    request, explorer = _host(tmp_path)
    rule = ReadRule(
        node="compute",
        profile="research_worker",
        tool="mcp_docs_lookup",
        arguments_json='{"q":"exact query"}',
        slot="private_slot",
        fields=(("url", "contentUrl"),),
        url_field="url",
        hosts=("docs.example.test",),
        url_line_label="ContentUrl",
        required_fields=("url",),
    )
    policy = ReadContract((rule,), "final", "research_worker", unwrap_single=True)
    run = PlanningRun(request, explorer=explorer, limit_tokens=100_000, read_contract=policy)
    raw = _proposal(
        (), whole=True, as_json=True, contract=ContextContract(required_fields=("url",))
    )
    return {
        "run": run,
        "run_dir": tmp_path / "run",
        "model": "offline",
        "candidate": None if auto else raw,
        "servers": {"compute": profile(tools=[READ], allowed_agents=[READER])},
    }, raw


@pytest.mark.parametrize("change", ["valid", "port", "rename", "no_contract", "extra_edge"])
async def test_automatic_mcp_proposal_is_scoped(wire, tmp_path, change):
    import json

    from jsonschema import Draft202012Validator

    from atlasos.planning.planner import PlannerConfig

    kwargs, raw = contracted(tmp_path, auto=True)
    data = raw.model_dump(mode="json", exclude_unset=True, exclude_none=True)
    data["context_bindings"][0]["required"] = True
    if change == "port":
        data["context_bindings"][0]["output_port"] = "result"
    if change == "rename":
        data["nodes"][0]["node_id"] = "renamed"
    if change == "no_contract":
        data["context_bindings"][0].pop("contract")
    if change == "extra_edge":
        data["execution_edges"].append({"source_node": "final", "target_node": "compute"})

    class Capture(ScriptedWorker):
        async def chat(self, messages, options, *, response_format=None):
            assert response_format is not None
            self.schema = response_format["json_schema"]["schema"]
            return await super().chat(messages, options)

    adapter = Capture([TextBlock(text=json.dumps(data))], [])
    proposal = await kwargs["run"].propose(
        adapter=adapter, config=PlannerConfig(model="offline", max_tokens=4096)
    )
    assert len(adapter.observed) == 1
    prompt = str(adapter.observed[0][0])
    assert "Workers have no callable tools" not in prompt
    assert "mcp_docs_lookup" in prompt
    Draft202012Validator.check_schema(adapter.schema)
    valid = change == "valid"
    assert Draft202012Validator(adapter.schema).is_valid(data) is valid
    assert proposal.success is valid
    assert not wire.calls
    if valid:
        wire.reply = "ContentUrl: https://docs.example.test/article"
        output = TextBlock(text='{"url":"https://docs.example.test/article"}')
        readers = {
            "compute": ScriptedWorker([call("mcp_docs_lookup", q="exact query"), output], []),
            "final": ScriptedWorker([output], []),
        }
        graph = await run_remote_plan(**kwargs, adapter_factory=readers.__getitem__)
        assert graph.execution.status == "succeeded"
        assert graph.execution.final_output == output.text
        assert len(wire.calls) == 1
        first, second = readers["compute"].observed
        assert "exact query" in (first[1].system_prompt or "")
        assert not second[1].tools
        assert "exact query" not in (readers["final"].observed[0][1].system_prompt or "")


@pytest.mark.parametrize(
    "case,dispatches",
    [
        ("skip", 0),
        ("args", 0),
        ("duplicate", 1),
        ("invented", 1),
        ("bad_final", 1),
        ("dropped", 1),
        ("label", 1),
        ("success", 1),
    ],
)
async def test_attested_delivery_before_publication(wire, tmp_path, case, dispatches):
    kwargs, _ = contracted(tmp_path)
    wire.reply = '[{"contentUrl":"https://docs.example.test/item?version=1"}]'
    if case == "label":
        wire.reply = "Snippet: https://docs.example.test/guess\nContentUrl: https://docs.example.test/item?version=1"
    good = TextBlock(text='{"url":"https://docs.example.test/item?version=1"}')
    guessed = TextBlock(text='{"url":"https://docs.example.test/guess"}')
    query = "wrong" if case == "args" else "exact query"
    action = call("mcp_docs_lookup", q=query)
    script: list[TextBlock | ToolUseBlock] = [] if case == "skip" else [action]
    if case == "duplicate":
        script.append(action)
    script.append(guessed if case in ("invented", "label") else good)
    final = guessed if case in ("invented", "label", "bad_final") else good
    if case == "dropped":
        final = TextBlock(text="{}")
    readers = {"compute": ScriptedWorker(script, []), "final": ScriptedWorker([final], [])}
    graph = await run_remote_plan(**kwargs, adapter_factory=readers.__getitem__)
    assert len(wire.calls) == dispatches
    result = graph.execution
    if case == "success":
        assert result.status == "succeeded"
        assert result.final_output == good.text
    else:
        assert result.status != "succeeded"
        assert not result.final_output
        if case in ("bad_final", "dropped"):
            assert result.nodes["final"].delivery_issue == "mcp_merge_mismatch"
        else:
            assert not readers["final"].observed
            assert result.nodes["final"].reason_code == "BLOCKED_DEPENDENCY"
            assert not result.nodes["compute"].published_ports
            assert guessed.text != result.nodes["compute"].output


async def test_sdk_ping_uses_protocol_and_stops_on_scope_exit(wire, tmp_path):
    import asyncio

    from atlasos.tools.remote_scope import read_scope

    async with read_scope(
        profile(tools=[READ]),
        run_id="test",
        agent_id="main",
        node_id="main",
        run_dir=tmp_path,
        scopes=("general",),
        permit=lambda: True,
        keepalive_interval=0.025,
    ) as scope:
        await asyncio.wait_for(wire.ping_pair.wait(), 2)
        assert not wire.calls
        assert [e["kind"] for e in scope.events] == ["mcp_ready"]
    count = len(wire.methods)
    await asyncio.sleep(0.06)
    assert len(wire.methods) == count
    assert scope.events[-1]["kind"] == "mcp_closed"
