"""Call the same authenticated tools used by the SDK, with synthetic native receipts."""
import json

import db_reader
import main
import ui_command_access
import pytest
from starlette.testclient import TestClient

from mate_mcp.catalog import CATALOG
from mate_mcp.tokens import create_token, revoke_token
from mate_mcp.tools import mate_send_command
from test_pr01_targeting import native
from test_pr01_transport import _handshake, _post, _result
from test_pr09_commands import cars


@pytest.fixture
def call(cars):
    with TestClient(cars.app, base_url="http://mate.test") as client:
        headers = _handshake(client, cars.secret)

        def invoke(action, tool="send_command", car=cars.a, **fields):
            args = {"vehicle_id": car, "action": action, **fields}
            result = _result(_post(client, headers, "tools/call", id=2, params={
                "name": "mate_" + tool, "arguments": args}))
            assert "SYNTHETIC" not in json.dumps(result)
            return result["structuredContent"]

        yield invoke


def test_native_command_target_and_cooldown(cars, call):
    result = call("find_car", car=cars.b)
    assert result["outcome"] == "accepted_unconfirmed"
    assert cars.pins == ["2222"] and cars.api.vins == ["SYNTHETIC_B"]
    assert call("lock")["reason"] == "cooldown"


def test_confirmation_windows(cars, call, monkeypatch):
    sends = []
    def windows(vin, value):
        sends.append((vin, value))
        cars.api.invoke(vin)
    monkeypatch.setattr(cars.api, "windows", windows, raising=False)
    first = call("windows_open", "set_comfort", percent=20)
    assert first["outcome"] == "confirmation_required" and not sends
    changed = call("windows_open", "set_comfort", percent=50, confirmation_token=first["confirmation_token"])
    assert changed["code"] == "conflict" and not sends
    result = call("windows_open", "set_comfort", percent=50, confirmation_token=changed["confirmation_token"])
    assert result["outcome"] == "accepted_unconfirmed"
    assert sends == [("SYNTHETIC_A", "5")]
    assert call("windows_close", "set_comfort")["outcome"] == "confirmed"
    assert sends[-1][1] == "0"


@pytest.mark.parametrize("action", sorted(mate_send_command.UNAVAILABLE_ACTIONS))
def test_unavailable(cars, call, action):
    assert call(action)["code"] == "unsupported_capability"
    assert not cars.api.vins


@pytest.mark.parametrize("action", CATALOG["mate_send_command"].actions)
def test_named_action_never_toggles(cars, call, action, monkeypatch):
    monkeypatch.setattr(main, "command_supported", lambda vehicle, key: True)
    monkeypatch.setattr(db_reader, "get_latest_status", lambda: {"climate_on": 1, "climate_mode": 0})
    monkeypatch.setitem(main._COMMANDS, action, main._COMMANDS["find_car"])
    result = call(action)
    if action in ("unlock", "open_trunk", "unlock_charger"):
        assert not cars.api.vins and result["preview"]["command"] == action
        result = call(action, confirmation_token=result["confirmation_token"])
    assert result["outcome"] == "accepted_unconfirmed"
    assert cars.api.vins == ["SYNTHETIC_A"]


@pytest.mark.parametrize("action,tool,fields", [
    ("windows_open", "set_comfort", {"percent": 41}),
    ("seat", "set_comfort", {"function": "heat", "side": "rear", "level": 1}),
    ("seat", "set_comfort", {"function": "vent", "side": "driver", "level": 4}),
    ("fan", "set_climate", {"level": 8}),
    ("temperature", "set_climate", {"celsius": 17}),
    ("recirculation", "set_climate", {"state": "toggle"}),
])
def test_bad_slider_inputs(cars, call, action, tool, fields):
    assert call(action, tool, **fields)["code"] == "invalid_argument"
    assert not cars.api.vins


def test_recirc_requires_observation(cars, call, monkeypatch):
    assert call("recirculation", "set_climate", state="on")["code"] == "not_ready"
    monkeypatch.setattr(db_reader, "get_latest_status", lambda: {"recirculation": 1})
    assert call("recirculation", "set_climate", state="on")["outcome"] == "confirmed"
    assert not cars.api.vins


def test_t03_switch_and_hidden_capability(cars, call, monkeypatch):
    monkeypatch.setattr(db_reader, "last_climate_mode", lambda: 3)
    monkeypatch.setitem(main._COMMANDS, "quick_heat", main._COMMANDS["find_car"])
    assert call("ac_on", car=cars.b)["outcome"] == "accepted_unconfirmed"
    assert call("steering_heat_on", car=cars.b)["code"] == "unsupported_capability"


def test_no_pin(cars, call, monkeypatch):
    monkeypatch.setattr(db_reader, "get_operate_pin", lambda vin: None)
    assert call("lock")["reason"] == "no_pin"
    assert not cars.api.vins


@pytest.mark.parametrize("tool,action,fields,key,value", [
    ("set_climate", "temperature", {"celsius": 22}, "temperature", "22"),
    ("set_climate", "fan", {"level": 3}, "windlevel", "3"),
    ("set_climate", "recirculation", {"state": "on"}, "circle", "in"),
    ("set_comfort", "seat", {"side": "passenger", "level": 2, "function": "vent"}, "position", "copilot"),
    ("set_comfort", "seat", {"side": "driver", "level": 0, "function": "heat"}, "level", "0"),
])
def test_slider_payloads(cars, call, tool, action, fields, key, value, monkeypatch, native):
    if action == "seat":
        assert call(action, tool, **fields)["code"] == "unsupported_capability"
        snapshot_key = ui_command_access.snapshot_key("SYNTHETIC_A")
        snapshot = json.loads(db_reader.get_setting(snapshot_key))
        snapshot["vehicle"]["rudder"] = "left"
        native.setting(snapshot_key, json.dumps(snapshot))

    payloads = []

    def remote(vin, action, cmd_content):
        payloads.append(json.loads(cmd_content))
        cars.api.invoke(vin)

    monkeypatch.setattr(cars.api, "_remote_control", remote, raising=False)
    monkeypatch.setattr(db_reader, "get_latest_status", lambda: {"recirculation": 0, "is_driving": 1})
    monkeypatch.setattr(main, "reserve_command", lambda: pytest.fail("slider used cooldown"))
    result = call(action, tool, **fields)
    assert result.get("outcome") == "accepted_unconfirmed", result
    assert payloads[0][key] == value


def test_demo_updates_only_demo(cars, call, monkeypatch):
    import demo
    from mate_mcp.vehicles import Vehicles

    monkeypatch.setattr(demo, "is_demo", lambda: True)
    monkeypatch.setenv("MATE_DEMO", "1")
    rows, _ = Vehicles(cars.app.store).list()
    overlays = []
    monkeypatch.setattr(db_reader, "write_optimistic_status", overlays.append)
    result = call("lock", car=rows[1]["vehicle_id"])
    assert result["demo"] and result["outcome"] == "confirmed"
    assert overlays == [{"is_locked": 1}] and not cars.api.vins


@pytest.mark.parametrize("mode", ["disabled", "revoked", "read"])
def test_authority_precedes_execution(cars, mode):
    with TestClient(cars.app, base_url="http://mate.test") as client:
        secret = cars.secret
        if mode == "read":
            _, secret = create_token(cars.app.store, "viewer", {"read"})
        headers = _handshake(client, secret)
        if mode == "disabled":
            cars.app.loader.path.write_text('enabled=true\ncontrol_enabled=false\nallowed_hosts=["mate.test"]\n')
        if mode == "revoked":
            revoke_token(cars.app.store, cars.token_id)
        response = _post(client, headers, "tools/call", id=3, params={
            "name": "mate_send_command", "arguments": {"action": "lock", "vehicle_id": cars.a}})
        if response.status_code == 200:
            assert _result(response)["structuredContent"]["code"] == "forbidden"
        else:
            assert response.status_code in (401, 403)
        assert not cars.api.vins


def test_provider_refusal_disables_future_requests(cars, call):
    cars.api.outcomes.clear()
    cars.api.outcomes.append("rejected")
    assert call("lock")["outcome"] == "refused"
    assert call("lock")["code"] == "unsupported_capability"
    assert cars.api.vins == ["SYNTHETIC_A"]
