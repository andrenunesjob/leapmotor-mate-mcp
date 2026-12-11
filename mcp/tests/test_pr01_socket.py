import json
import socket
from threading import Event, Thread
from types import SimpleNamespace

import anyio
import httpx
import pytest
import uvicorn
from starlette.applications import Starlette

from test_pr01_transport import _handshake, _post, _result


@pytest.fixture
def loopback(tmp_path, monkeypatch):
    from mate_mcp import entry
    from mate_mcp.entry import ForkApp
    from mate_mcp.store import Store
    from mate_mcp.tokens import create_token

    monkeypatch.setenv("MATE_DEMO", "1")
    monkeypatch.setattr(entry, "time", SimpleNamespace(monotonic=lambda: 10.0))
    config = tmp_path / "config.toml"
    config.write_text('enabled=true\nallowed_hosts=["127.0.0.1"]\n')
    store = Store(tmp_path)
    token_id, secret = create_token(store, "socket-test", {"read"})
    reached, release = Event(), Event()

    def list_vehicles():
        reached.set()
        anyio.from_thread.run(app.server.request_context.session.send_tool_list_changed)
        assert release.wait(5)
        return [], "demo"

    app = ForkApp(Starlette(), tmp_path, list_vehicles=list_vehicles)
    entered = []
    original = app.manager.handle_request

    async def ingress(scope, receive, send):
        exchange = scope.get("mate_mcp.exchange")
        entered.append(exchange.key if exchange else scope["method"])
        await original(scope, receive, send)

    app.manager.handle_request = ingress
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    ready = Event()

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            ready.set()

    server = Server(uvicorn.Config(app, lifespan="on", proxy_headers=False, timeout_graceful_shutdown=2,
                                   log_level="warning"))
    thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        assert ready.wait(5) and server.started
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False) as client:
            yield client, config, store, token_id, secret, reached, release, entered, app, server
    finally:
        release.set()
        server.should_exit = True
        thread.join(10)
        sock.close()
        assert not thread.is_alive() and app.graceful


def _next_event(stream):
    return json.loads(next(line[6:] for line in stream if line.startswith("data: ")))


def test_get_keeps_its_normal_event_and_independent_posts_continue(loopback):
    from mate_mcp.tokens import revoke_token

    client, _, store, token_id, secret, reached, release, entered, _, _ = loopback
    headers = _handshake(client, secret)
    with client.stream("GET", "/mcp", headers=headers) as get:
        assert get.status_code == 200
        observed = len(entered)
        assert _post(client, headers, "tools/list", id="not a canonical ID").status_code == 400
        assert len(entered) == observed and not reached.is_set()
        replies = []
        thread = Thread(target=lambda: replies.append(_post(client, headers, "tools/call", id=41,
                        params={"name": "mate_list_vehicles"})), daemon=True)
        thread.start()
        try:
            assert reached.wait(5)
            assert _post(client, headers, "tools/list", id="41").status_code == 409
            assert _result(_post(client, headers, "tools/list", id=42))["tools"][0]["name"] == "mate_list_vehicles"
            events = get.iter_lines()
            assert _next_event(events)["method"] == "notifications/tools/list_changed"
            release.set()
            thread.join(5)
            assert _result(replies[0])["structuredContent"]["vehicles"] == []
            revoke_token(store, token_id)
            assert not [line for line in events if line]
        finally:
            release.set()
            thread.join(5)


def test_demo_probe_elicitation_uses_a_reserved_slot_at_quota(loopback):
    from mcp.types import LATEST_PROTOCOL_VERSION

    client, config, _, _, secret, reached, _, entered, _, _ = loopback
    config.write_text('enabled=true\nprobe=true\nallowed_hosts=["127.0.0.1"]\n[limits]\nrequests_per_minute=5\n')
    headers = {"Authorization": f"Bearer {secret}", "Accept": "application/json, text/event-stream"}
    response = _post(client, headers, "initialize", params={"protocolVersion": LATEST_PROTOCOL_VERSION,
                    "capabilities": {"elicitation": {"form": {}}}, "clientInfo": {"name": "fixture", "version": "1"}})
    assert _result(response)["protocolVersion"] == LATEST_PROTOCOL_VERSION
    headers.update({"MCP-Protocol-Version": LATEST_PROTOCOL_VERSION, "MCP-Session-Id": response.headers["mcp-session-id"]})
    assert _post(client, headers, "notifications/initialized", id=None).status_code == 202
    assert len(_result(_post(client, headers, "tools/list"))["tools"]) == 35
    payload = {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "probe_confirm"}}
    with client.stream("POST", "/mcp", headers=headers, json=payload) as stream:
        lines = stream.iter_lines()
        event = _next_event(lines)
        assert event["method"] == "elicitation/create" and event["params"]["mode"] == "form"
        count = len(entered)
        over = _post(client, headers, "tools/call", id=10, params={"name": "probe_dummy_01"})
        assert over.json()["result"]["structuredContent"]["code"] == "rate_limited"
        answer = {"jsonrpc": "2.0", "id": event["id"], "result": {"action": "accept", "content": {}}}
        wrong_version = {**headers, "MCP-Protocol-Version": "2025-03-26"}
        assert client.post("/mcp", json=answer, headers=wrong_version).status_code == 400
        assert len(entered) == count
        assert client.post("/mcp", json=answer, headers=headers).status_code == 202
        assert _next_event(lines)["result"]["structuredContent"] == {"outcome": "done"}
        assert client.post("/mcp", json=answer, headers=headers).status_code == 400
    assert not reached.is_set()


def test_probe_output_formats_and_reload(loopback, caplog):
    client, config, _, _, secret, reached, _, _, _, _ = loopback
    config.write_text('enabled=true\nprobe=true\nallowed_hosts=["127.0.0.1"]\n')
    headers = _handshake(client, secret)

    def call(name, arguments=None):
        return _result(_post(client, headers, "tools/call", params={"name": name, "arguments": arguments or {}}))

    assert call("probe_dummy_01")["structuredContent"] == {"text": "probe"}
    assert call("probe_size", {"size": 17})["structuredContent"] == {"text": "x" * 17}
    synthetic = "disposable-probe-fixture"
    projected = call("probe_secret", {"secret": synthetic})
    assert projected["structuredContent"] == {"length": len(synthetic)}
    assert synthetic not in json.dumps(projected) and synthetic not in caplog.text
    exported = call("probe_export")
    assert exported["content"][0]["resource"]["mimeType"] == "text/csv"
    assert exported["content"][0]["resource"]["text"] == "model,value\nsynthetic,1\n"
    config.write_text('enabled=true\nprobe=false\nallowed_hosts=["127.0.0.1"]\n')
    assert [tool["name"] for tool in _result(_post(client, headers, "tools/list"))["tools"]] == ["mate_list_vehicles"]
    assert call("probe_size", {"size": 17})["structuredContent"] == {"code": "not_found"}
    assert not reached.is_set()
