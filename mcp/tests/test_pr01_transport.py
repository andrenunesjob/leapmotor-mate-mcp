import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient


@pytest.fixture
def transport(tmp_path, monkeypatch):
    from mate_mcp import entry
    from mate_mcp.entry import ForkApp
    from mate_mcp.store import Store
    from mate_mcp.tokens import create_token

    monkeypatch.delenv("MATE_DEMO", raising=False)
    monkeypatch.setattr(entry, "time", SimpleNamespace(monotonic=lambda: 10.0))
    store = Store(tmp_path)
    token_id, secret = create_token(store, "synthetic", {"read"})
    calls = []

    def list_vehicles():
        calls.append("list")
        return ([{"vehicle_id": "v_" + "1" * 32, "model": "C10",
                  "membership_verified_at": datetime.now(timezone.utc).isoformat()}], "demo")

    async def browser(_):
        return PlainTextResponse("browser")

    web = Starlette(routes=[Route("/{path:path}", browser, methods=["GET", "POST"])])
    app = ForkApp(web, tmp_path, list_vehicles=list_vehicles)
    with TestClient(app, base_url="http://mate.test") as client:
        yield client, tmp_path / "config.toml", token_id, secret, calls, store


def test_lifespan_does_not_repeat_a_failed_predrain(tmp_path, monkeypatch, caplog):
    from mate_mcp import entry

    monkeypatch.setattr(entry, "STREAM_DRAIN_SECONDS", 0.01)
    app = entry.ForkApp(Starlette(), tmp_path)

    async def shutdown():
        async with app.lifespan.router.lifespan_context(app.lifespan):
            app._drained.clear()
            await app.drain()  # The same pre-lifespan drain that the fork server invokes.
            assert not app.graceful

    with caplog.at_level("INFO", logger=entry.log.name):
        asyncio.run(shutdown())
    assert caplog.messages.count("MCP request cleanup timed out") == 1
    assert caplog.messages.count("MCP SDK cleanup completed") == 1
    assert not app.graceful


def _post(client, headers, method, *, id=1, params=None):
    value = {"jsonrpc": "2.0", "method": method}
    if id is not None:
        value["id"] = id
    if params is not None:
        value["params"] = params
    return client.post("/mcp", headers=headers, json=value)


def _result(response):
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    message = json.loads(next(line[6:] for line in response.text.splitlines() if line.startswith("data: ")))
    return message["result"]


def _handshake(client, secret):
    from mcp.types import LATEST_PROTOCOL_VERSION

    headers = {"Authorization": f"Bearer {secret}", "Accept": "application/json, text/event-stream"}
    response = _post(client, headers, "initialize", params={"protocolVersion": LATEST_PROTOCOL_VERSION,
                    "capabilities": {}, "clientInfo": {"name": "fixture", "version": "1"}})
    version = _result(response)["protocolVersion"]
    assert version == LATEST_PROTOCOL_VERSION
    headers.update({"MCP-Session-Id": response.headers["mcp-session-id"], "MCP-Protocol-Version": version})
    assert _post(client, headers, "notifications/initialized", id=None).status_code == 202
    return headers


def test_exact_route_and_policy_reload(transport):
    from jsonschema import Draft202012Validator, FormatChecker

    client, config, _, secret, calls, _ = transport
    assert client.post("/mcp").status_code == 404
    for path in ("/mcp/?q=1", "/mcp-side", "/%6dcp"):
        assert client.post(path).text == "browser"
    assert client.get("/healthz").text == "browser"
    for text in ('enabled=false\nallowed_hosts=["mate.test"]\n', 'enabled="bad-config-fixture"\n'):
        config.write_text(text)
        assert client.post("/mcp").status_code == 404
        assert client.get("/healthz").text == "browser"
    enabled = 'enabled=true\nallowed_hosts=["mate.test"]\n'
    config.write_text(enabled)
    headers = _handshake(client, secret)
    assert _post(client, {**headers, "Origin": "https://else.test"}, "tools/list").status_code == 403
    assert _post(client, {**headers, "Host": "else.test"}, "tools/list").status_code == 403
    tools = _result(_post(client, {**headers, "Origin": "https://mate.test"}, "tools/list"))["tools"]
    from mate_mcp.catalog import CATALOG

    assert [t["name"] for t in tools] == [t.name for t in CATALOG.values() if t.implemented and t.scope == "read"]
    tool = next(t for t in tools if t["name"] == "mate_list_vehicles")
    assert tool["annotations"] == {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
    assert tool["inputSchema"] == {"type": "object", "properties": {}, "additionalProperties": False}
    Draft202012Validator.check_schema(tool["outputSchema"])
    reply = _result(_post(client, headers, "tools/call", params={"name": "mate_list_vehicles", "arguments": {}}))
    assert not reply.get("isError", False) and reply["structuredContent"]["vehicles"][0]["model"] == "C10"
    Draft202012Validator(tool["outputSchema"], format_checker=FormatChecker()).validate(reply["structuredContent"])
    assert reply["content"] == [{"type": "text", "text": json.dumps(reply["structuredContent"])}]
    assert calls == ["list"]
    config.write_text('enabled=true\nallowed_hosts=["new.mate.test"]\n')
    assert _post(client, headers, "tools/list").status_code == 403
    assert _post(client, {**headers, "Host": "new.mate.test"}, "tools/list").status_code == 200
    config.write_text('enabled=true\nallowed_hosts=["new.mate.test"]\n[limits]\nrequests_per_minute=2\n')
    assert _post(client, {**headers, "Host": "new.mate.test"}, "tools/list").status_code == 429
    for text in ('enabled="bad-config-fixture"\n', 'enabled=false\nallowed_hosts=["mate.test"]\n',
                 enabled + 'route="cloudflare"\n[cloudflare]\nteam_domain="team.cloudflareaccess.com"\naudience="test"\n'):
        config.write_text(text)
        assert _post(client, headers, "tools/list").status_code == 404
        assert client.get("/healthz").text == "browser"
    config.unlink()
    assert _post(client, headers, "tools/list").status_code == 404


def test_transport_rechecks_token_scope_input_and_policy_before_adapter(transport):
    from mate_mcp.tokens import create_token, revoke_token

    client, config, token_id, secret, calls, store = transport
    config.write_text('enabled=true\nallowed_hosts=["mate.test"]\n')
    assert client.post("/mcp").status_code == 401
    headers = _handshake(client, secret)
    response = _post(client, headers, "tools/call", params={"name": "mate_list_vehicles", "arguments": {"unexpected": True}})
    assert _result(response)["isError"] is True
    assert _result(response)["structuredContent"] == {"code": "invalid_argument"}
    response = _post(client, headers, "tools/call", params={"name": "mate_unknown_tool"})
    assert _result(response)["structuredContent"] == {"code": "not_found"}
    _, another = create_token(store, "second", {"edit"})
    assert _post(client, {**headers, "Authorization": f"Bearer {another}"}, "tools/list").status_code == 404
    second = _handshake(client, another)
    response = _post(client, second, "tools/call", params={"name": "mate_list_vehicles"})
    assert _result(response)["structuredContent"] == {"code": "forbidden"}
    revoke_token(store, token_id)
    assert _post(client, headers, "tools/list").status_code == 401
    assert client.get("/mcp", headers=headers).status_code == 401
    assert client.delete("/mcp", headers=headers).status_code == 401
    assert calls == []
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM audit WHERE outcome='unauthorized'").fetchone()[0] == 4


def test_tokens_sharing_one_direct_peer_have_independent_budgets(transport):
    from mate_mcp.tokens import create_token

    client, config, _, secret, calls, store = transport
    config.write_text('enabled=true\nallowed_hosts=["mate.test"]\n[limits]\nrequests_per_minute=3\n')
    _, other = create_token(store, "second", {"read"})
    first, second = _handshake(client, secret), _handshake(client, other)
    request = {"name": "mate_list_vehicles"}
    assert _result(_post(client, first, "tools/call", params=request))["structuredContent"]["vehicles"]
    capped = _post(client, first, "tools/call", params=request).json()["result"]
    assert capped["isError"] and capped["structuredContent"]["code"] == "rate_limited"
    assert 1 <= capped["structuredContent"]["retry_in"] <= 60
    assert calls == ["list"]
    assert _result(_post(client, second, "tools/call", params=request))["structuredContent"]["vehicles"]
    assert calls == ["list", "list"]


def test_hooks_run_in_order_use_the_direct_peer_policy_and_short_circuit(tmp_path):
    from mate_mcp.entry import ForkApp
    from mate_mcp.store import Store
    from mate_mcp.tokens import create_token

    calls = []

    def hook(name):
        def verify(config, headers, source):
            calls.append((name, config.route, source))
            return headers.get("X-Fixture-Deny") != name
        return verify

    config = tmp_path / "config.toml"
    enabled = 'enabled=true\nallowed_hosts=["mate.test"]\n'
    config.write_text(enabled)
    _, secret = create_token(Store(tmp_path), "synthetic", {"read"})
    app = ForkApp(Starlette(), tmp_path, auth_hooks=(hook("first"), hook("middle"), hook("last")),
                  list_vehicles=lambda: pytest.fail("hook-denied call reached adapter"))
    with TestClient(app, base_url="http://mate.test", client=("127.0.0.1", 39400)) as client:
        assert client.get("/mcp", headers={"Host": "other.test"}).status_code == 403
        assert calls == []
        headers = _handshake(client, secret)
        calls.clear()
        request = {"name": "mate_list_vehicles"}
        denial = {**headers, "X-Forwarded-For": "192.0.2.7", "X-Fixture-Deny": "middle"}
        assert _post(client, denial, "tools/call", params=request).status_code == 403
        assert calls == [("first", "tailscale", "127.0.0.1"), ("middle", "tailscale", "127.0.0.1")]
        calls.clear()
        config.write_text(enabled + 'trusted_proxies=["127.0.0.1"]\n')
        assert _post(client, denial, "tools/call", params=request).status_code == 403
        assert calls == [("first", "tailscale", "192.0.2.7"), ("middle", "tailscale", "192.0.2.7")]


def test_large_bodies_only_reach_charge_import_for_editors(transport):
    from mate_mcp.tokens import create_token

    client, config, _, reader, calls, store = transport
    config.write_text('enabled=true\nallowed_hosts=["mate.test"]\n')
    editor = _handshake(client, create_token(store, "importer", {"edit"})[1])
    headers = _handshake(client, reader)
    args = {"action": "import_csv", "dry_run": True, "csv": "a" * 1_000_000}
    params = {"name": "mate_update_charges", "arguments": args}
    assert _post(client, headers, "tools/call", params=params).status_code == 413
    assert _post(client, editor, "tools/call", params={**params, "name": "mate_list_vehicles"}).status_code == 413
    assert _post(client, editor, "tools/call", params={**params, "arguments": {**args, "action": "delete"}}).status_code == 413
    assert _post(client, editor, "tools/call", params=params).status_code == 200
    args["csv"] = "é" * 500_000
    assert _post(client, editor, "tools/call", id=2, params=params).status_code == 200
    args["csv"] += "a"
    assert _post(client, editor, "tools/call", id=3, params=params).status_code == 413
    assert calls == []
