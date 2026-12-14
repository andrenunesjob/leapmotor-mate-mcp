"""Drive a second catalog adapter through the normal SDK handlers."""
import sys
from itertools import count
from dataclasses import replace
from types import SimpleNamespace

import pytest
from mcp import types

from mate_mcp import server
from mate_mcp.catalog import CATALOG
from mate_mcp.tokens import create_token
from test_pr01_socket import loopback
from test_pr01_transport import _handshake, _post, _result, transport


def install(monkeypatch, name, **handlers):
    tool = replace(CATALOG[name], implemented=True)
    definition = types.Tool(
        name=name,
        inputSchema={"type": "object"},
        outputSchema={"type": "object", "properties": {"outcome": {"const": "done"}},
                      "required": ["outcome"], "additionalProperties": False},
    )
    module = SimpleNamespace(DEFINITION=definition, **handlers)
    monkeypatch.setitem(sys.modules, "mate_mcp.tools." + name, module)
    monkeypatch.setattr(server, "CATALOG", {**server.CATALOG, name: tool})
    return module


@pytest.fixture
def second(monkeypatch):
    calls = []

    def invoke(app, scope, principal, arguments):
        calls.append((scope["mate_mcp.exchange"].key, arguments))
        if arguments.get("bad_output"):
            return {"outcome": "done", "extra": "never return"}, None
        if arguments["view"] == "picture":
            return {"outcome": "done"}, types.ImageContent(type="image", data="AA==", mimeType="image/png")
        return {"outcome": "done"}, "Fixture read"

    install(monkeypatch, "mate_get_vehicle", invoke=invoke,
            available=lambda config, principal: not config.control_enabled)
    return calls


_ids = count(10)


_ids = count(100)


def call(client, headers, name, **arguments):
    return _result(_post(client, headers, "tools/call", id=next(_ids),
                         params={"name": name, "arguments": arguments}))


def names(client, headers):
    return [t["name"] for t in _result(_post(client, headers, "tools/list", id=next(_ids)))["tools"]]


def test_catalog_dispatch_over_socket(second, loopback):
    client, config, store, _, secret, *_ = loopback
    headers = _handshake(client, secret)
    name = "mate_get_vehicle"
    assert name in names(client, headers)
    assert call(client, headers, name, view="info")["content"] == [{"type": "text", "text": "Fixture read"}]
    assert call(client, headers, name, view="picture")["content"][0]["type"] == "image"
    bad = call(client, headers, name, view="info", bad_output=True)
    assert bad["structuredContent"] == {"code": "integration_unavailable"}
    assert "never return" not in str(bad)
    assert len(second) == 3 and len({key for key, _ in second}) == 3
    for args in ({}, {"view": "other"}, {"view": "info", "action": "info"}, {"view": ["info"]}):
        assert call(client, headers, name, **args)["structuredContent"] == {"code": "invalid_argument"}
    _, other = create_token(store, "fixture-edit", {"edit"})
    denied = _handshake(client, other)
    assert name not in names(client, denied)
    assert call(client, denied, name, view="info")["structuredContent"] == {"code": "forbidden"}
    config.write_text('enabled=true\nallowed_hosts=["127.0.0.1"]\n[confirm]\n"get_vehicle.info"=true\n')
    assert call(client, headers, name, view="info")["structuredContent"] == {"code": "forbidden"}
    config.write_text('enabled=true\nallowed_hosts=["127.0.0.1"]\ncontrol_enabled=true\n')
    assert name not in names(client, headers)
    assert call(client, headers, name, view="info")["structuredContent"] == {"code": "not_found"}
    assert len(second) == 3


@pytest.fixture
def mixed(monkeypatch):
    calls = []

    async def invoke_async(app, context, principal, arguments):
        calls.append((context.request_id, arguments["action"]))
        return server.result({"outcome": "done"})

    install(monkeypatch, "mate_update_settings", invoke_async=invoke_async)
    return calls


def test_operation_scope_and_switch_checked_on_call(mixed, transport):
    client, config, _, _, _, store = transport
    enabled = 'enabled=true\nallowed_hosts=["mate.test"]\n'
    config.write_text(enabled)
    name = "mate_update_settings"
    edit = _handshake(client, create_token(store, "edit-fixture", {"edit"})[1])
    admin = _handshake(client, create_token(store, "admin-fixture", {"admin"})[1])
    assert name in names(client, edit) and name not in names(client, admin)
    assert call(client, edit, name, action="language")["structuredContent"] == {"outcome": "done"}
    for token in (edit, admin):
        assert call(client, token, name, action="integration_destination")["structuredContent"] == {"code": "forbidden"}
    config.write_text(enabled + 'control_enabled=true\n')
    assert name in names(client, admin)
    assert call(client, admin, name, action="integration_destination")["structuredContent"] == {"outcome": "done"}
    assert call(client, admin, name, action="language")["structuredContent"] == {"code": "forbidden"}
    assert [action for _, action in mixed] == ["language", "integration_destination"]


def test_registration_rejects_bad_modules(monkeypatch):
    name = "mate_get_vehicle"
    module = install(monkeypatch, name)
    with pytest.raises(ValueError, match=name):
        server.MateServer(None, None)
    module.invoke = lambda *args: None
    module.DEFINITION.name = "mate_list_vehicles"
    with pytest.raises(ValueError, match=name):
        server.MateServer(None, None)


def test_sensitive_results_need_a_safe_summary():
    from mate_mcp.results import ToolError

    for key in ("next_cursor", "confirmation_token"):
        with pytest.raises(ToolError, match="integration_unavailable"):
            server.result({key: "synthetic"}, text="", error=True)
        assert "synthetic" not in server.result({key: "synthetic"}, text="Next page").content[0].text


def test_audit_and_auth_borrow_transaction(tmp_path):
    import sqlite3
    from mate_mcp.audit import audit_operation
    from mate_mcp.results import Outcome
    from mate_mcp.store import Store
    from mate_mcp.tokens import authenticate_digest, token_digest

    store = Store(tmp_path)
    _, secret = create_token(store, "fixture", {"read"})
    digest = token_digest(secret)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        principal = authenticate_digest(store, digest, db=db)
        audit_operation(store, principal, "list_vehicles", Outcome.DONE, db=db)
        db.execute("UPDATE tokens SET revoked_at=1")
        assert authenticate_digest(store, digest, db=db) is None
        with pytest.raises(ValueError):
            audit_operation(store, principal, "list_vehicles", Outcome.DONE, db=db, event="unsupported")
        if "event" not in {row[1] for row in db.execute("PRAGMA table_info(audit)")}:
            with pytest.raises(sqlite3.OperationalError):
                audit_operation(store, principal, "list_vehicles", Outcome.DONE, db=db, event="request")
        assert db.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 1
        db.rollback()
    assert authenticate_digest(store, digest) is not None
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM audit").fetchone()


@pytest.fixture
def lifecycle(monkeypatch):
    events = []

    async def invoke_async(app, context, principal, arguments):
        exchange = context.request.scope["mate_mcp.exchange"]
        events.append("entered")
        exchange.after_response = lambda: events.append("delivered")
        if arguments.get("fail"):
            return server.result({"code": "conflict"}, error=True)
        return server.result({"outcome": "done"})

    module = install(monkeypatch, "mate_send_command", invoke_async=invoke_async)
    module.UNAVAILABLE_ACTIONS = {"sentry_off"}
    return events


def test_known_unavailable_actions_and_successful_delivery(lifecycle, transport):
    client, config, _, secret, _, store = transport
    config.write_text('enabled=true\ncontrol_enabled=true\nallowed_hosts=["mate.test"]\n')
    name = "mate_send_command"
    read = _handshake(client, secret)
    control = _handshake(client, create_token(store, "fixture", {"control"})[1])
    assert call(client, read, name, action="sentry_off")["structuredContent"] == {"code": "forbidden"}
    assert call(client, control, name, action="sentry_off")["structuredContent"] == {"code": "unsupported_capability"}
    assert call(client, control, name, action="unknown")["structuredContent"] == {"code": "invalid_argument"}
    assert lifecycle == []
    assert call(client, control, name, action="lock", fail=True)["isError"]
    assert lifecycle == ["entered"]
    assert call(client, control, name, action="lock")["structuredContent"] == {"outcome": "done"}
    assert lifecycle == ["entered", "entered", "delivered"]
