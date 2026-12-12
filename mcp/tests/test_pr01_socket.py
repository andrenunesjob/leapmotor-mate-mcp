import json
from itertools import count
import socket
import time
from secrets import token_urlsafe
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
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(entry, "time", SimpleNamespace(monotonic=lambda: clock.now))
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
            yield client, config, store, token_id, secret, reached, release, entered, clock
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

    client, _, store, token_id, secret, reached, release, entered, _ = loopback
    headers = _handshake(client, secret)
    with client.stream("GET", "/mcp", headers=headers) as get:
        assert get.status_code == 200
        observed = len(entered)
        params = {"name": "mate_list_vehicles", "arguments": {}}
        assert _post(client, headers, "tools/call", id="not a canonical ID", params=params).status_code == 400
        assert len(entered) == observed and not reached.is_set()
        replies = []
        thread = Thread(target=lambda: replies.append(_post(client, headers, "tools/call", id=41,
                        params={"name": "mate_list_vehicles"})), daemon=True)
        thread.start()
        try:
            assert reached.wait(5)
            assert _post(client, headers, "tools/list", id="41").status_code == 409
            independent = _post(client, headers, "tools/list", id=42)
            frames = [json.loads(line[6:]) for line in independent.text.splitlines() if line.startswith("data: ")]
            assert [frame["id"] for frame in frames] == [42]
            assert frames[0]["result"]["tools"][0]["name"] == "mate_list_vehicles"
            events = get.iter_lines()
            assert _next_event(events)["method"] == "notifications/tools/list_changed"
            release.set()
            thread.join(5)
            assert not thread.is_alive() and len(replies) == 1
            frames = [json.loads(line[6:]) for line in replies[0].text.splitlines() if line.startswith("data: ")]
            assert [frame["id"] for frame in frames] == [41]
            assert frames[0]["result"]["structuredContent"]["vehicles"] == []
            revoke_token(store, token_id)
            assert not [line for line in events if line]
        finally:
            release.set()
            thread.join(5)


def test_unknown_and_expired_bearers_stop_at_the_request_gate(loopback, monkeypatch):
    from mate_mcp import audit, auth, tokens

    client, _, store, _, _, reached, release, entered, _ = loopback
    clock = SimpleNamespace(now=1_800_000_000)
    fake_time = SimpleNamespace(time=lambda: clock.now)
    monkeypatch.setattr(tokens, "time", fake_time)
    monkeypatch.setattr(audit, "time", fake_time)
    expiry = clock.now + 1
    _, secret = tokens.create_token(store, "expiring-fixture", {"read"}, expires_at=expiry)
    headers = _handshake(client, secret)
    call = {"name": "mate_list_vehicles", "arguments": {}}

    release.set()
    allowed = _result(_post(client, headers, "tools/call", id=60, params=call))
    assert not allowed.get("isError", False) and allowed["structuredContent"]["vehicles"] == []
    assert "60" in entered and reached.is_set()
    before = len(entered)
    reached.clear()

    lookups = []
    authenticate_digest = auth.authenticate_digest

    def lookup(store, digest):
        lookups.append(digest)
        return authenticate_digest(store, digest)

    monkeypatch.setattr(auth, "authenticate_digest", lookup)

    def unauthorized_audits():
        with store.connect() as db:
            return [tuple(row) for row in db.execute(
                "SELECT at, source_ip, summary, agent, target, operation, mate_log_id "
                "FROM audit WHERE outcome='unauthorized' ORDER BY id"
            )]

    assert unauthorized_audits() == []
    unknown = token_urlsafe(32)
    expected_audits = []
    for request_id, (bearer, now) in enumerate(((unknown, clock.now), (secret, expiry)), start=61):
        clock.now = now
        denied = _post(client, {**headers, "Authorization": f"Bearer {bearer}"},
                       "tools/call", id=request_id, params=call)
        assert denied.status_code == 401 and denied.headers["WWW-Authenticate"] == "Bearer"
        assert denied.content == b""
        assert len(entered) == before and not reached.is_set()
        expected_audits.append((now, "127.0.0.1", "bearer authentication failed", None, None, None, None))
        assert unauthorized_audits() == expected_audits
    assert lookups == [tokens.token_digest(unknown), tokens.token_digest(secret)]


def _initialize_elicitation(client, secret):
    from mcp.types import LATEST_PROTOCOL_VERSION

    headers = {"Authorization": f"Bearer {secret}", "Accept": "application/json, text/event-stream"}
    response = _post(client, headers, "initialize", params={"protocolVersion": LATEST_PROTOCOL_VERSION,
                    "capabilities": {"elicitation": {"form": {}}}, "clientInfo": {"name": "fixture", "version": "1"}})
    return headers, response


def _open_probe(client, config, secret):
    from mcp.types import LATEST_PROTOCOL_VERSION

    config.write_text('enabled=true\nprobe=true\nallowed_hosts=["127.0.0.1"]\n[limits]\nrequests_per_minute=5\n')
    headers, response = _initialize_elicitation(client, secret)
    assert _result(response)["protocolVersion"] == LATEST_PROTOCOL_VERSION
    headers.update({"MCP-Protocol-Version": LATEST_PROTOCOL_VERSION, "MCP-Session-Id": response.headers["mcp-session-id"]})
    assert _post(client, headers, "notifications/initialized", id=None).status_code == 202
    return headers


def _elicitation_answer(event):
    return {"jsonrpc": "2.0", "id": event["id"], "result": {"action": "accept", "content": {}}}


_PROBE_CALL = {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "probe_confirm"}}


def test_demo_probe_elicitation_uses_a_reserved_slot_at_quota(loopback):
    client, config, _, _, secret, reached, _, entered, _ = loopback
    headers = _open_probe(client, config, secret)
    assert len(_result(_post(client, headers, "tools/list"))["tools"]) == 35
    with client.stream("POST", "/mcp", headers=headers, json=_PROBE_CALL) as stream:
        lines = stream.iter_lines()
        event = _next_event(lines)
        assert event["method"] == "elicitation/create" and event["params"]["mode"] == "form"
        count = len(entered)
        over = _post(client, headers, "tools/call", id=10, params={"name": "probe_dummy_01"})
        assert over.json()["result"]["structuredContent"]["code"] == "rate_limited"
        answer = _elicitation_answer(event)
        wrong_version = {**headers, "MCP-Protocol-Version": "2025-03-26"}
        assert client.post("/mcp", json=answer, headers=wrong_version).status_code == 400
        assert len(entered) == count
        assert client.post("/mcp", json=answer, headers=headers).status_code == 202
        assert _next_event(lines)["result"]["structuredContent"] == {"outcome": "done"}
        assert client.post("/mcp", json=answer, headers=headers).status_code == 400
    assert not reached.is_set()


def test_disconnecting_elicitation_releases_the_same_tokens_reserved_slot(loopback):
    client, config, _, _, secret, reached, _, entered, _ = loopback
    headers = _open_probe(client, config, secret)
    with client.stream("POST", "/mcp", headers=headers, json=_PROBE_CALL) as stream:
        lines = stream.iter_lines()
        event = _next_event(lines)
        assert event["method"] == "elicitation/create"
        assert _initialize_elicitation(client, secret)[1].status_code == 429

    deadline = time.monotonic() + 3
    while True:
        _, replacement = _initialize_elicitation(client, secret)
        if replacement.status_code != 429:
            assert replacement.status_code == 200
            break
        assert time.monotonic() < deadline, "disconnected stream did not release its reservation"
        time.sleep(0.02)
    count = len(entered)
    assert client.post("/mcp", json=_elicitation_answer(event), headers=headers).status_code == 404
    assert len(entered) == count and not reached.is_set()


def test_live_elicitation_reserves_and_charges_in_the_new_quota_window(loopback):
    client, config, _, _, secret, reached, _, entered, clock = loopback
    headers = _open_probe(client, config, secret)
    with client.stream("POST", "/mcp", headers=headers, json=_PROBE_CALL) as stream:
        lines = stream.iter_lines()
        event = _next_event(lines)
        assert event["method"] == "elicitation/create"
        clock.now = 61.0
        for request_id in range(20, 24):
            assert _result(_post(client, headers, "tools/list", id=request_id))["tools"]
        count = len(entered)
        blocked = _post(client, headers, "tools/list", id=24)
        assert blocked.status_code == 429 and blocked.headers["Retry-After"] == "59"
        assert len(entered) == count
        assert client.post("/mcp", json=_elicitation_answer(event), headers=headers).status_code == 202
        assert _next_event(lines)["result"]["structuredContent"] == {"outcome": "done"}
        assert _post(client, headers, "tools/list", id=25).status_code == 429
    clock.now = 120.0
    assert _result(_post(client, headers, "tools/list", id=26))["tools"]
    assert not reached.is_set()


def test_probe_output_formats_and_reload(loopback, caplog):
    client, config, _, _, secret, reached, _, _, _ = loopback
    config.write_text('enabled=true\nprobe=true\nallowed_hosts=["127.0.0.1"]\n')
    headers = _handshake(client, secret)

    ids = count(2)

    def call(name, arguments=None):
        return _result(_post(client, headers, "tools/call", id=next(ids), params={"name": name, "arguments": arguments or {}}))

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
    from mate_mcp.catalog import CATALOG

    tools = _result(_post(client, headers, "tools/list", id=next(ids)))["tools"]
    assert [t["name"] for t in tools] == [t.name for t in CATALOG.values() if t.implemented and t.scope == "read"]
    assert call("probe_size", {"size": 17})["structuredContent"] == {"code": "not_found"}
    assert not reached.is_set()
