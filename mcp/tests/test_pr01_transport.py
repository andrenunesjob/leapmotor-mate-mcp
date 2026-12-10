import json
from datetime import datetime, timezone

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient


@pytest.fixture
def transport(tmp_path, monkeypatch):
    from mate_mcp.entry import ForkApp
    from mate_mcp.store import Store
    from mate_mcp.tokens import create_token

    monkeypatch.delenv("MATE_DEMO", raising=False)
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
    client, config, _, secret, calls, _ = transport
    assert client.post("/mcp").status_code == 404
    assert client.post("/mcp/?q=1").text == "browser"
    assert client.get("/healthz").text == "browser"
    config.write_text('enabled=true\nallowed_hosts=["mate.test"]\n')
    assert client.post("/mcp", headers={"Authorization": f"Bearer {secret}", "Origin": "https://else.test"}).status_code == 403
    headers = _handshake(client, secret)
    assert [t["name"] for t in _result(_post(client, headers, "tools/list"))["tools"]] == ["mate_list_vehicles"]
    reply = _result(_post(client, headers, "tools/call", params={"name": "mate_list_vehicles", "arguments": {}}))
    assert not reply.get("isError", False) and reply["structuredContent"]["vehicles"][0]["model"] == "C10"
    assert calls == ["list"]
    config.unlink()
    assert _post(client, headers, "tools/list").status_code == 404


def test_transport_rechecks_token_scope_input_and_policy_before_adapter(transport):
    from mate_mcp.tokens import create_token, revoke_token

    client, config, token_id, secret, calls, store = transport
    config.write_text('enabled=true\nallowed_hosts=["mate.test"]\n')
    assert client.post("/mcp").status_code == 401
    headers = _handshake(client, secret)
    response = _post(client, headers, "tools/call", params={"name": "mate_list_vehicles", "arguments": {"unexpected": True}})
    assert _result(response)["structuredContent"] == {"code": "invalid_argument"}
    response = _post(client, headers, "tools/call", params={"name": "mate_get_vehicle"})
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
