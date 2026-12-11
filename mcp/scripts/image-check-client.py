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


def rpc(headers, method, params=None, *, id=1):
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
        assert reply.status == 200
        answer = next(events(reply))["result"]
        assert not answer.get("isError", False), answer
        value = answer["structuredContent"]
        assert value["source"] == "cloud" and not value["demo"] and len(value["vehicles"]) == 2, value
    assert memberships() == ["membership"]

    no_auth = {k: v for k, v in headers.items() if k != "Authorization"}
    cases = [({**headers, "Authorization": f"Bearer {token_urlsafe(32)}"}, 401),
             ({**headers, "Host": "other.invalid"}, 403),
             ({**headers, "Origin": "http://other.invalid"}, 403),
             (no_auth, 401)]
    for request_id, (denied_headers, status) in enumerate(cases, start=3):
        with rpc(denied_headers, "tools/call", call, id=request_id) as reply:
            assert reply.status == status, (reply.status, status)
        assert memberships() == ["membership"]
    print("offline MCP provider policy: one allowed membership read, zero additional denied calls")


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
    bearer = bearer_dir / secret_file
    if S_IMODE(bearer.stat().st_mode) != 0o600:
        raise RuntimeError("expected a private fixture bearer (mode 0600)")
    secret = bearer.read_text().strip()
    headers = {"Authorization": f"Bearer {secret}", "Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}
    with response("/mcp") as missing:
        assert missing.status == 401
    if mode == "revoked":
        with rpc(headers, "tools/call", {"name": "mate_list_vehicles"}) as reply:
            assert reply.status == 401
        return
    with rpc(headers, "initialize", {"protocolVersion": LATEST_PROTOCOL_VERSION, "capabilities": {},
                                      "clientInfo": {"name": "fixture", "version": "1"}}) as initialized:
        assert initialized.status == 200
        assert next(events(initialized))["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION
        headers["MCP-Session-Id"] = initialized.headers["MCP-Session-Id"]
        headers["MCP-Protocol-Version"] = LATEST_PROTOCOL_VERSION
    with rpc(headers, "notifications/initialized", id=None) as initialized:
        assert initialized.status == 202
    if mode == "provider-policy":
        provider_policy(headers, data)
        return
    if mode == "stream":
        with response("/mcp", headers=headers) as get:
            assert get.status == 200
            (data / "get-open").touch()
            assert not list(events(get))
            (data / "get-closed").touch()
        return
    with rpc(headers, "tools/list") as discovery:
        assert [x["name"] for x in next(events(discovery))["result"]["tools"]] == ["mate_list_vehicles"]
    with rpc(headers, "tools/call", {"name": "mate_list_vehicles"}) as listing:
        answer = next(events(listing))["result"]
        if mode == "demo":
            value = answer["structuredContent"]
            assert value["demo"] and value["vehicles"], value
            opaque_ids = sorted(row["vehicle_id"] for row in value["vehicles"])
            path = data / "test-opaque-ids"
            if path.exists():
                assert json.loads(path.read_text()) == opaque_ids
            else:
                path.write_text(json.dumps(opaque_ids))
        else:
            assert answer["isError"] and answer["structuredContent"] == {"code": "not_ready"}


if __name__ == "__main__":
    probe(sys.argv[1])
