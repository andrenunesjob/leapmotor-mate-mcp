"""Synthetic loopback client for the image check; never uses outside credentials."""
import json
import sys
from pathlib import Path
from secrets import token_urlsafe
from stat import S_IMODE
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


http = build_opener(ProxyHandler({}))
base = "http://127.0.0.1:4000"


def response(path, *, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = Request(base + path, data=data, headers=headers or {})
    try:
        return http.open(request, timeout=8)
    except HTTPError as error:
        return error


def rpc(headers, method, params=None, *, id):
    payload = {"jsonrpc": "2.0", "method": method}
    if id is not None:
        payload["id"] = id
    if params is not None:
        payload["params"] = params
    return response("/mcp", body=payload, headers=headers)


def events(reply):
    for line in reply:
        if line.startswith(b"data: "):
            yield json.loads(line[6:])


def expect_status(reply, method, status):
    if reply.status != status:
        raise RuntimeError(f"{method}: expected HTTP {status}, got {reply.status}")


def rpc_result(reply, method, *, id):
    expect_status(reply, method, 200)
    if reply.headers.get_content_type() != "text/event-stream":
        raise RuntimeError(f"{method}: expected text/event-stream")
    try:
        event = next(events(reply))
    except StopIteration:
        raise RuntimeError(f"{method}: no result event") from None
    except (ValueError, RecursionError):
        raise RuntimeError(f"{method}: invalid event JSON") from None
    if (not isinstance(event, dict) or event.get("jsonrpc") != "2.0"
            or type(event.get("id")) is not int or event["id"] != id
            or "error" in event or not isinstance(event.get("result"), dict)):
        raise RuntimeError(f"{method}: unexpected result event")
    return event["result"]


def provider_policy(headers, data):
    def memberships():
        path = data / "provider-events.jsonl"
        if not path.exists():
            return []
        return [event for role, event, _ in map(json.loads, path.read_text().splitlines())
                if role == "web" and event in {"membership", "unexpected_cloud"}]

    call = {"name": "mate_list_vehicles", "arguments": {}}
    assert memberships() == []
    with rpc(headers, "tools/call", call, id=2) as reply:
        answer = rpc_result(reply, "tools/call", id=2)
        assert not answer.get("isError", False), "tools/call: expected successful local read"
        value = answer.get("structuredContent")
        assert (isinstance(value, dict) and value.get("source") == "cache" and value.get("demo") is False
                and isinstance(value.get("vehicles"), list) and len(value["vehicles"]) == 2), (
            "tools/call: expected two vehicles from stored membership")
    assert memberships() == []

    no_auth = {k: v for k, v in headers.items() if k != "Authorization"}
    cases = [({**headers, "Authorization": f"Bearer {token_urlsafe(32)}"}, 401),
             ({**headers, "Host": "other.invalid"}, 403),
             ({**headers, "Origin": "http://other.invalid"}, 403),
             (no_auth, 401)]
    for request_id, (denied_headers, status) in enumerate(cases, start=3):
        with rpc(denied_headers, "tools/call", call, id=request_id) as reply:
            expect_status(reply, "denied tools/call", status)
        assert memberships() == []
    print("offline MCP provider policy: zero cloud requests on allowed and denied calls")


def demo_commands(headers, data):
    events_path = data / "provider-events.jsonl"
    before = events_path.read_bytes() if events_path.exists() else b""

    def call(number, name, **args):
        with rpc(headers, "tools/call", {"name": name, "arguments": args}, id=number) as reply:
            result = rpc_result(reply, "tools/call", id=number)
            assert not result.get("isError"), name
            return result["structuredContent"]

    car = call(2, "mate_list_vehicles")["vehicles"][0]["vehicle_id"]
    request = dict(vehicle_id=car, action="windows_open", percent=20)
    pending = call(3, "mate_set_comfort", **request)
    assert pending["outcome"] == "confirmation_required"
    opened = call(4, "mate_set_comfort", **request, confirmation_token=pending["confirmation_token"])
    closed = call(5, "mate_set_comfort", action="windows_close", vehicle_id=car)
    for number, result in enumerate((opened, closed), 6):
        assert result["vehicle_id"] == car and result["demo"] and result["outcome"] == "confirmed"
        item = call(number, "mate_get_command_status", vehicle_id=car, command_id=result["command_id"])["items"][0]
        assert item["command_id"] == result["command_id"] and item["outcome"] == "confirmed"
    assert (events_path.read_bytes() if events_path.exists() else b"") == before
    print("offline demo commands: first demo car, open confirmed after approval, close confirmed, "
          "two matching local receipts, zero provider calls")


def admin_restart(headers, data, mode):
    import sqlite3

    def call(number, action, **args):
        params = {"name": "mate_admin", "arguments": dict(action=action, **args)}
        with rpc(headers, "tools/call", params, id=number) as reply:
            result = rpc_result(reply, "tools/call", id=number)
            assert not result.get("isError"), action
            return result["structuredContent"]

    marker = data / "test-admin-operation"
    policy = data / "mcp" / "mcp.db"
    mate = data / "leapmotor_mate.db"
    if mode.startswith("admin-check-"):
        status = call(2, "operation_status", operation_id=marker.read_text())
        assert status["status"] == "complete"
        with sqlite3.connect(mate) as db:
            count = db.execute("SELECT count(*) FROM trips").fetchone()[0]
            assert (count > 0) == (mode == "admin-check-restore")
        with sqlite3.connect(policy) as db:
            assert db.execute("SELECT count(*) FROM pending_confirmations").fetchone()[0] == 0
            assert db.execute("SELECT count(*) FROM membership_refresh").fetchone()[0] == 0
            assert db.execute("SELECT count(*) FROM audit").fetchone()[0] > 0
        return

    action, args = "factory_reset", {}
    if mode == "admin-restore":
        action = "restore"
        args["name"] = call(2, "backup")["backup"]["name"]
        with sqlite3.connect(mate) as db:
            db.execute("DELETE FROM trips")
    assert call(3, "logout")["outcome"] == "confirmation_required"
    with sqlite3.connect(policy) as db:
        db.execute("INSERT INTO membership_refresh VALUES ('fixture','test')")
    pending = call(4, action, **args)
    assert pending["outcome"] == "confirmation_required"
    result = call(5, action, confirmation_token=pending["confirmation_token"], **args)
    assert result["outcome"] == "done" and result["restart"] and result["status"] == "pending"
    marker.write_text(result["operation_id"])
    print("offline admin:", action, "response received before restart")


def probe(mode, *, data=Path("/data"), bearer_dir=Path("/fixture/bearers")):
    if mode == "mount-check":
        # Exercise the mounted directory under the same identity as the image CMD.
        with NamedTemporaryFile(prefix=".mount-check-", dir=data) as writable:
            writable.write(b"fixture")
        if not bearer_dir.is_dir() or S_IMODE(bearer_dir.stat().st_mode) != 0o700:
            raise RuntimeError("expected a private fixture directory (mode 0700)")
        list(bearer_dir.iterdir())
        return
    if mode == "browser":
        with response("/healthz") as health, response("/") as page:
            assert health.status == page.status == 200
        return
    if mode == "disabled":
        with response("/mcp") as closed:
            assert closed.status == 404
        return
    from mcp.types import LATEST_PROTOCOL_VERSION

    secret_file = "revoked-bearer" if mode == "revoked" else "test-bearer"
    if mode == "commands":
        secret_file = "control-bearer"
    if mode.startswith("admin-"):
        secret_file = "admin-bearer"
    bearer = bearer_dir / secret_file
    if S_IMODE(bearer.stat().st_mode) != 0o600:
        raise RuntimeError("expected a private fixture bearer (mode 0600)")
    secret = bearer.read_text().strip()
    headers = {"Authorization": f"Bearer {secret}", "Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}
    with response("/mcp") as missing:
        expect_status(missing, "unauthenticated GET", 401)
    if mode == "revoked":
        with rpc(headers, "tools/call", {"name": "mate_list_vehicles"}, id=1) as reply:
            expect_status(reply, "revoked tools/call", 401)
        return
    with rpc(headers, "initialize", {"protocolVersion": LATEST_PROTOCOL_VERSION, "capabilities": {},
                                      "clientInfo": {"name": "fixture", "version": "1"}}, id=1) as initialized:
        result = rpc_result(initialized, "initialize", id=1)
        assert result.get("protocolVersion") == LATEST_PROTOCOL_VERSION, "initialize: unexpected protocol version"
        session_id = initialized.headers.get("MCP-Session-Id")
        assert session_id, "initialize: missing session header"
        headers["MCP-Session-Id"] = session_id
        headers["MCP-Protocol-Version"] = LATEST_PROTOCOL_VERSION
    with rpc(headers, "notifications/initialized", id=None) as initialized:
        expect_status(initialized, "notifications/initialized", 202)
    if mode.startswith("admin-"):
        admin_restart(headers, data, mode)
        return
    if mode == "commands":
        demo_commands(headers, data)
        return
    if mode == "provider-policy":
        provider_policy(headers, data)
        return
    if mode == "stream":
        with response("/mcp", headers=headers) as get:
            expect_status(get, "stream GET", 200)
            (data / "get-open").touch()
            assert not any(line.startswith(b"data: ") for line in get), "stream GET: unexpected data event"
            (data / "get-closed").touch()
        return
    # Reading an SSE result can finish before the server releases its request ID.
    with rpc(headers, "tools/list", id=2) as discovery:
        tools = rpc_result(discovery, "tools/list", id=2).get("tools")
        from mate_mcp.catalog import CATALOG

        expected = [t.name for t in CATALOG.values() if t.implemented and t.scope == "read"]
        assert [t["name"] for t in tools] == expected, "tools/list: unexpected tool catalog"
    with rpc(headers, "tools/call", {"name": "mate_list_vehicles"}, id=3) as listing:
        answer = rpc_result(listing, "tools/call", id=3)
        if mode == "demo":
            value = answer.get("structuredContent")
            assert (not answer.get("isError", False) and isinstance(value, dict) and value.get("demo") is True
                    and isinstance(value.get("vehicles"), list) and value["vehicles"]), (
                "tools/call: expected demo vehicles")
            opaque_ids = sorted(row["vehicle_id"] for row in value["vehicles"])
            path = data / "test-opaque-ids"
            if path.exists():
                assert json.loads(path.read_text()) == opaque_ids, "tools/call: demo vehicle IDs changed"
            else:
                path.write_text(json.dumps(opaque_ids))
            print("offline MCP demo: expected tool catalog and demo vehicles")
        else:
            assert answer.get("isError") is True and answer.get("structuredContent") == {"code": "not_ready"}, (
                "tools/call: expected not_ready before setup")
            print("offline MCP waiting-setup: expected tool catalog and not_ready result")


if __name__ == "__main__":
    probe(sys.argv[1])
