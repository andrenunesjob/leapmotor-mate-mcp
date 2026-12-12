import ast
import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_catalog_matches_the_spec_in_both_directions():
    from mate_mcp.catalog import CATALOG, OPERATIONS

    spec = (Path(__file__).resolve().parents[2] / "docs/mcp/DEVELOPMENT-SPEC.md").read_text()
    expected = {}
    scopes = {}
    for name, scope, actions, owner in re.findall(
        r"^\| `(?P<name>mate_\w+)` \| (.+?) \| (.+?) \| (\d\d) \|$",
        spec, re.M,
    ):
        actions = re.sub(r"\([^)]*\)", "", actions.split(";", 1)[0])
        base, _, overrides = scope.partition(", ")
        default = base.strip("`")
        override_scope, _, action_names = overrides.partition(" for ")
        scoped_actions = re.findall(r"`(\w+)`", action_names)
        operation_actions = tuple(re.findall(r"`(\w+)`", actions))
        expected[name] = (default, operation_actions, owner)
        for action in operation_actions or (None,):
            key = name.removeprefix("mate_") + (f".{action}" if action else "")
            scopes[key] = (name, action, override_scope.strip("`") if action in scoped_actions else default)
    assert len(expected) == 35
    assert {tool.name: (tool.scope, tool.actions, tool.owner) for tool in CATALOG.values()} == expected
    from mate_mcp.server import MateServer

    enabled = [t.name for t in CATALOG.values() if t.implemented]
    assert "mate_list_vehicles" in enabled
    assert list(MateServer(None, None).adapters) == enabled
    assert {key: (op.tool.name, op.action, op.scope) for key, op in OPERATIONS.items()} == scopes
    required = re.search(r"^\| Required \| (.*) \|$", spec, re.M)[1]
    named, exemptions = required.split("and every `mate_admin` action except ")
    expected_confirmed = set(re.findall(r"`([\w.]+)`", named))
    expected_confirmed.update(f"admin.{action}" for action in expected["mate_admin"][1]
                              if action not in re.findall(r"`(\w+)`", exemptions))
    assert {key for key, op in OPERATIONS.items() if op.confirmation} == expected_confirmed

    destructive = {
        "update_trips", "update_charges", "update_fuel", "update_maintenance", "update_prices",
        "update_wallbox", "update_settings", "update_schedules", "admin",
    }
    calls_provider = {
        "list_vehicles", "get_vehicle", "get_statistics", "get_report", "get_schedules", "get_navigation",
        "get_wallbox", "update_trips", "update_charges", "update_prices", "update_wallbox", "update_settings",
        "refresh_vehicle", "send_command", "set_climate", "set_comfort", "update_schedules", "prepare_car",
        "send_destination", "set_wallbox_current", "admin",
    }
    for name in expected:
        tool = CATALOG[name]
        assert tool.read_only == name.startswith(("mate_get_", "mate_list_")), name
        assert tool.destructive == (name.removeprefix("mate_") in destructive), name
        assert tool.open_world == (name.removeprefix("mate_") in calls_provider), name


@pytest.mark.parametrize("receipt,expected", [
    ("confirmed", "confirmed"), ("accepted", "accepted_unconfirmed"),
    ("accepted_untracked", "accepted_unconfirmed"), ("unconfirmed", "accepted_unconfirmed"),
    ("rejected", "refused"), ("unknown", "unknown"), ("future", "unknown"), (None, "unknown"),
])
def test_receipt_projection_never_returns_the_provider_payload(receipt, expected):
    from mate_mcp.results import receipt_result

    source = None if receipt is None else SimpleNamespace(outcome=receipt, api_code=40, raw="private")
    assert receipt_result(source) == {"outcome": expected, **({"code": 40} if receipt == "rejected" else {})}


def test_result_error_and_demo_contract():
    from mate_mcp.results import Error, Outcome, ToolError, demo_success, not_sent

    assert {member.value for member in Error} == {
        "invalid_argument", "forbidden", "not_found", "not_ready", "unsupported_capability",
        "integration_unavailable", "conflict", "rate_limited",
    }
    assert {member.value for member in Outcome} == {
        "done", "confirmed", "accepted_unconfirmed", "refused", "not_sent", "unknown",
        "confirmation_required", "cancelled",
    }
    assert ToolError(Error.FORBIDDEN).details == {"code": "forbidden"}
    assert not_sent("cooldown", retry_in=2) == {"outcome": "not_sent", "reason": "cooldown", "retry_in": 2}
    assert demo_success() == {"outcome": "done", "demo": True}
    assert demo_success(command=True) == {"outcome": "confirmed", "demo": True}


def test_fingerprint_canonical_serialization():
    from mate_mcp.fingerprint import fingerprint

    payload = {"é": {"z": False, "a": [1, 2]}, "b": None}
    expected = hashlib.sha256('{"b":null,"é":{"a":[1,2],"z":false}}'.encode()).hexdigest()
    assert fingerprint(payload) == expected == fingerprint({"b": None, "é": {"a": [1, 2], "z": False}})
    assert expected != fingerprint({**payload, "b": 0})
    with pytest.raises(ValueError):
        fingerprint(float("nan"))


def test_every_native_registry_entry_has_exactly_one_disposition():
    from mate_mcp.catalog import CATALOG

    repo = Path(__file__).resolve().parents[2]
    native = ast.parse((repo / "web/main.py").read_text())
    dispatch = next(ast.literal_eval(ast.Tuple(elts=node.value.keys)) for node in native.body
                    if isinstance(node, ast.Assign) and any(isinstance(n, ast.Name) and n.id == "_COMMANDS"
                                                           for n in node.targets))
    standard = set(CATALOG["mate_send_command"].actions)
    typed = {"open_windows", "close_windows", "recirc_toggle", "seat_heat_driver_on",
             "seat_heat_driver_off", "seat_vent_driver_on", "seat_vent_driver_off"}
    unavailable = {"battery_preheat_off", "sentry_on", "sentry_off"}
    assert set(dispatch) == standard | typed | unavailable
    assert len(dispatch) == len(standard) + len(typed) + len(unavailable)
    inventory = (repo / "mcp/INVENTORY.md").read_text()
    assert all(f"`{key}`" in inventory for key in unavailable | typed)


@pytest.mark.parametrize("body,expected", [
    (b'{"code":0,"data":{"eventId":"synthetic"}}', "accepted_unconfirmed"),
    (b'{"code":0}', "accepted_unconfirmed"),
    (b'{"code":40}', "refused"),
    (b'{}', "unknown"),
])
def test_native_receipt_projection(body, expected):
    import mate_api  # noqa: F401
    from api_v2_bridge import _answer
    from leapmotor_cloud.b10_commands import interpret
    from leapmotor_cloud.transport import Response
    from mate_mcp.results import receipt_result

    receipt = interpret(Response(status=200, body=body))
    assert isinstance(_answer(receipt), str)
    assert receipt_result(receipt)["outcome"] == expected


@pytest.mark.parametrize("car_said,expected", [(1, "confirmed"), (0, "accepted_unconfirmed")])
def test_native_bridge_readback_projects_the_car_word(car_said, expected):
    import threading

    import mate_api  # noqa: F401
    from api_v2_bridge import NewAPIClient
    from leapmotor_cloud.b10_commands import CommandReceipt
    from mate_mcp.results import receipt_result

    requests = []

    def reply(*args, **kwargs):
        requests.append((args, kwargs))
        return {"data": car_said}, None

    fake = SimpleNamespace(_mutex=threading.Lock(), login=lambda: None, _wire=reply)
    receipt = NewAPIClient._the_cars_word(fake, {"appRegion": "synthetic"},
                                         CommandReceipt("accepted", "fixture", timeout_seconds=1), "fixture")
    assert len(requests) == 1
    assert receipt_result(receipt) == {"outcome": expected}


def test_native_command_client_uses_one_attempt_for_ambiguous_receipts(monkeypatch):
    import command_client
    from fakes.providers import CloudReceipts
    from mate_mcp.results import receipt_result

    api = CloudReceipts(None, RuntimeError("synthetic ambiguous delivery"), "rejected")
    session = command_client.LeapmotorSession()
    session._api = api
    monkeypatch.setattr(session, "_connect", lambda: None)
    monkeypatch.setattr(session, "_target", lambda: SimpleNamespace(vin="FIXTURE_ONLY"))
    monkeypatch.setattr(session, "_use_pin_of", lambda _: True)
    assert session._execute_inner(lambda provider, vin: provider.invoke(vin))[0] is False
    assert receipt_result(api.last_new_command_receipt) == {"outcome": "unknown"}
    assert session._execute_inner(lambda provider, vin: provider.invoke(vin))[0] is False
    assert receipt_result(api.last_new_command_receipt) == {"outcome": "unknown"}
    assert session._execute_inner(lambda provider, vin: provider.invoke(vin))[0] is False
    assert receipt_result(api.last_new_command_receipt) == {"outcome": "refused", "code": 40}
    assert api.vins == ["FIXTURE_ONLY"] * 3


@pytest.mark.parametrize("reason,reading", [("driving", {"gear": "D", "speed_kmh": 25}), ("cooldown", {})])
def test_native_browser_stops_before_dispatch_and_projects_not_sent(monkeypatch, reason, reading):
    import time
    import main
    from fastapi.testclient import TestClient
    from mate_mcp.results import not_sent

    calls = []
    monkeypatch.setenv("MATE_DEMO", "1")
    monkeypatch.setattr(main.db_reader, "get_vehicle", lambda: ({"vin": "FIXTURE_ONLY", "car_type": "B10"}, {}))
    monkeypatch.setitem(main._COMMANDS, "lock", lambda: calls.append("called"))
    monkeypatch.setattr(main.db_reader, "get_latest_status", lambda: reading)
    monkeypatch.setattr(main, "_last_command_at", time.time() if reason == "cooldown" else 0)
    with TestClient(main.app, base_url="http://localhost") as browser:
        response = browser.post("/api/command/lock", headers={"Accept": "application/json"})
    assert response.status_code == 200 and not calls
    native = response.json()
    assert native["ok"] is False
    if reason == "driving":
        assert native["blocked"] and "retry_in" not in native
        assert not_sent(reason) == {"outcome": "not_sent", "reason": "driving"}
    else:
        assert native["cooldown"] and native["retry_in"] > 0
        assert not_sent(reason, retry_in=native["retry_in"]) == {
            "outcome": "not_sent", "reason": "cooldown", "retry_in": native["retry_in"]}


def test_native_pin_gate_clears_the_previous_pin_and_does_not_dispatch(monkeypatch):
    import command_client
    import db_reader
    from fakes.providers import CloudReceipts
    from mate_mcp.results import not_sent

    api = CloudReceipts("confirmed")
    api.operation_password = "old-fixture-pin"
    session = command_client.LeapmotorSession()
    session._api = api
    monkeypatch.setattr(session, "_connect", lambda: None)
    monkeypatch.setattr(session, "_target", lambda: SimpleNamespace(vin="FIXTURE_ONLY", car_type="B10"))
    monkeypatch.setattr(db_reader, "get_operate_pin", lambda vin: "")
    ok, detail = session._execute_inner(lambda provider, vin: provider.invoke(vin))
    assert not ok and detail.startswith("No operation PIN for ")
    assert not api.operation_password and not api.vins
    assert not_sent("no_pin") == {"outcome": "not_sent", "reason": "no_pin"}


def test_native_provider_unavailable_operating_state_stops_before_wire(monkeypatch):
    from threading import Lock

    import command_client
    from api_v2_bridge import NewAPIClient
    from leapmotor_cloud.mate_compat import Vehicle
    from mate_mcp.results import not_sent

    vehicle = Vehicle.from_dict({"vin": "FIXTURE_ONLY", "carType": "B10", "rightList": [120], "abilities": [11]}, False)
    sent = []
    api = SimpleNamespace(_mutex=Lock(), get_vehicle_list=lambda: [vehicle],
                          _get_vehicle_raw_status=lambda _: {"data": {"signal": {"1319": 0, "1258": 0}}},
                          login=lambda: sent.append("login"), _wire=lambda *a, **k: sent.append("wire"))
    session = command_client.LeapmotorSession()
    session._api = api
    monkeypatch.setattr(session, "_connect", lambda: None)
    monkeypatch.setattr(session, "_target", lambda: vehicle)
    monkeypatch.setattr(session, "_use_pin_of", lambda _: True)
    ok, detail = session._execute_inner(lambda provider, vin: NewAPIClient._remote_control_raw(
        provider, vin=vin, cmd_id="120", cmd_content='{"value":"true"}', action_label="synthetic"))
    assert not ok and detail.startswith("Command not sent: ")
    assert not sent and api.last_new_command_receipt is None
    assert not_sent("contract") == {"outcome": "not_sent", "reason": "contract"}
