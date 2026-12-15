"""Offline cross-process scheduling and authenticated integration actions."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import command_client
import db_reader
import ha_client
import main
import pytest
from starlette.testclient import TestClient

from mate_mcp.fingerprint import fingerprint
from mate_mcp.tools import mate_update_schedules as plans
from mate_mcp.results import ToolError
from test_pr01_targeting import native
from test_pr01_transport import _handshake, _post, _result
from test_pr09_commands import cars


@pytest.fixture
def call(cars, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Lisbon")
    with TestClient(cars.app, base_url="http://mate.test") as client:
        headers = _handshake(client, cars.secret)

        def invoke(tool="update_schedules", **args):
            if tool != "set_wallbox_current":
                args.setdefault("vehicle_id", cars.a)
            result = _result(_post(client, headers, "tools/call", id=2, params={
                "name": "mate_" + tool, "arguments": args}))
            assert "SYNTHETIC" not in json.dumps(result)
            return result["structuredContent"]
        yield invoke


PLAN = dict(chargeEnable=1, chargesoc=80, starttime="23:00", endtime="06:00",
            cycles="1,1,1,1,1,0,0", circulation=1, recharge=0)


@pytest.fixture
def charge(cars):
    snapshot = PLAN.copy()

    def read(vin):
        assert vin == "SYNTHETIC_B"
        return dict(snapshot)

    def write(vin, **fields):
        assert vin == "SYNTHETIC_B"
        snapshot.update(chargeEnable=int(fields["enabled"]), chargesoc=fields["soc_limit"],
                        starttime=fields["start_time"], endtime=fields["end_time"], cycles=fields["cycles"],
                        circulation=fields["circulation"], recharge=fields["recharge"])
        cars.api.invoke(vin)

    cars.api.get_charge_schedule = read
    cars.api.set_charge_schedule = write
    return snapshot


def test_charge_limit_roundtrip(call, cars, charge):
    result = call(action="charge_limit", percent=90, vehicle_id=cars.b)
    assert result.get("verified"), result
    assert charge == {**PLAN, "chargesoc": 90}
    assert cars.api.vins == ["SYNTHETIC_B"]


def test_stale_charge_plan(call, cars, charge):
    args = dict(action="charge_schedule", enabled=True, percent=75, start_time="22:00", end_time="05:30",
                days=[1, 3], vehicle_id=cars.b)
    stale = call(**args, fingerprint="0"*64)
    assert stale["code"] == "conflict" and stale["current"] == PLAN and not cars.api.vins
    saved = call(**args, fingerprint=stale["fingerprint"])
    assert saved["verified"] and charge["cycles"] == "0,1,0,1,0,0,0"
    assert charge["starttime"] == "22:00" and charge["endtime"] == "05:30"


def test_unavailable_schedule(call, cars):
    cars.api.get_charge_schedule = lambda vin: None
    assert call(action="charge_limit", percent=70)["code"] == "not_ready"
    assert not cars.api.vins


def test_ready_rule_confirmation(call, cars):
    with db_reader.vehicle_scope(2):
        before = db_reader.get_ready_automation_config()
    args = dict(before, enabled=True, windows_pct=20, vehicle_id=cars.b, fingerprint=fingerprint(before))
    assert call(action="ready_automation", **args)["code"] == "invalid_argument"
    pending = call(action="ready_automation_windows", **args)
    assert pending["outcome"] == "confirmation_required" and pending["preview"]["windows_pct"] == 20
    assert not db_reader.get_setting("ready_automation_synthetic_b")
    saved = call(action="ready_automation_windows", confirmation_token=pending["confirmation_token"], **args)
    assert saved.get("outcome") == "done", saved
    assert json.loads(db_reader.get_setting("ready_automation_synthetic_b"))["windows_pct"] == 20
    assert not db_reader.get_setting("ready_automation_synthetic_a")
    assert not cars.api.vins


def test_navigation_pin_and_receipt(call, cars):
    sent = []
    def send(vin, **kw):
        sent.append((vin, kw, cars.api.operation_password))
        cars.api.invoke(vin)

    cars.api.send_destination = send
    result = call("send_destination", name="Station", address="Test", lat=42, lon=-8, vehicle_id=cars.b)
    assert result.get("outcome") == "accepted_unconfirmed", result
    assert sent[0][0] == "SYNTHETIC_B" and sent[0][2] == "2222"


def test_prepare_steps_once(call, cars, monkeypatch):
    monkeypatch.setattr(command_client, "prepare_off_steps", lambda: [
        (name, command_client.find_car) for name in ("first", "second", "third")])
    result = call("prepare_car", action="off")
    assert [s["outcome"] for s in result["steps"]] == ["accepted_unconfirmed", "confirmed", "refused"]
    assert len(cars.api.vins) == 3 and result["outcome"] == "unknown"


def test_wallbox_limits_and_mapping(call, monkeypatch):
    entity = "number.test_current"
    monkeypatch.setattr(ha_client, "get_mapping", lambda: {"max_current": entity})
    monkeypatch.setattr(ha_client, "_creds", lambda: ("https://fixture.invalid", "synthetic"))
    state = {"entity_id": entity, "attributes": {"min": 6, "max": 16, "step": 2, "unit_of_measurement": "A"}}
    monkeypatch.setattr(ha_client, "get_state", lambda key: state)
    sent = []
    monkeypatch.setattr(ha_client, "call_service", lambda *args, **kw: sent.append((args, kw)) or True)
    for amps in (4, 9, 18):
        assert call("set_wallbox_current", amps=amps)["code"] == "invalid_argument"
    assert not sent
    assert call("set_wallbox_current", amps=12)["outcome"] == "done"
    assert sent == [(("number", "set_value", {"entity_id": entity, "value": 12}),
                     {"expected_base": "https://fixture.invalid"})]


@pytest.mark.parametrize("stamp", ["2027-03-28 01:30:00", "2027-10-31 01:30:00"])
def test_ambiguous_and_missing_appointment_time(stamp, monkeypatch):
    monkeypatch.setattr(command_client, "_next_climate_start", lambda *_: stamp)
    with pytest.raises(ToolError, match="invalid_argument"):
        plans.appointment("climate_schedule", dict(set_id=None, enabled=True, preset="cool", temperature=20,
                          start_time="01:30", days=[]), [], "Europe/Lisbon")


def test_preserve_other_entries(call, cars):
    keep = dict(set_id="keep", days=[1], start_time="2030-01-01 10:00:00", update_time="1800000000000")
    entries = [keep, dict(keep, set_id="change")]
    cars.api.get_climate_schedule = lambda vin: entries.copy()

    def save(vin, controls):
        entries[:] = controls
        cars.api.invoke(vin)

    cars.api.set_climate_schedule = save
    result = call(action="climate_schedule", set_id="change", enabled=True, temperature=21, preset="vent",
                  start_time="20:00", days=[0, 3], fingerprint=fingerprint(entries))
    assert result.get("verified"), result
    assert entries[0] == keep and entries[1]["days"] == [0, 3]
    assert result["timezone"] == "Europe/Lisbon"


def test_prepare_add_delete_and_private_conflict(call, cars):
    entries = []
    cars.api.get_prepare_car_schedule = lambda vin: entries.copy()

    def save(vin, cmd_id, cmd_content, action_label):
        assert cmd_id == "361"
        entries[:] = json.loads(cmd_content)["controls"]
        cars.api.invoke(vin)

    cars.api._remote_control_raw = save
    added = call(action="prepare_car_schedule_add", set_id=None, enabled=True, start_time="11:00",
                 days=[1, 2], bundle={"mirror": True}, fingerprint=fingerprint([]))
    assert added.get("verified"), added
    key = entries[0]["set_id"]
    entries[0]["desc"] = "private label"
    stale = call(action="prepare_car_schedule_delete", set_id=key, fingerprint=added["fingerprint"])
    assert stale["code"] == "conflict" and "private label" not in json.dumps(stale)
    result = call(action="prepare_car_schedule_delete", set_id=key, fingerprint=stale["fingerprint"])
    assert result["verified"] and not entries


def test_prepare_now_once(call, cars):
    sent = []
    def prepare(vin, params):
        sent.append(params)
        cars.api.invoke(vin)

    cars.api.prepare_car = prepare
    result = call("prepare_car", action="now", bundle={"steering": True, "ac_preset": "cool"})
    assert result.get("outcome") == "accepted_unconfirmed", result
    assert sent[0]["air_condition"]["temperature"] == "18" and len(sent) == 1


def test_changed_wallbox_mapping_cannot_redirect(call, monkeypatch):
    mapping = {"max_current": "number.first"}
    monkeypatch.setattr(ha_client, "get_mapping", lambda: mapping)
    monkeypatch.setattr(ha_client, "_creds", lambda: ("https://fixture.invalid", "synthetic"))

    def read(key):
        mapping["max_current"] = "number.second"
        return {"entity_id": key, "attributes": {"min": 6, "max": 16, "step": 1, "unit_of_measurement": "A"}}

    monkeypatch.setattr(ha_client, "get_state", read)
    monkeypatch.setattr(ha_client, "call_service", lambda *args: pytest.fail("changed destination"))
    assert call("set_wallbox_current", amps=10)["code"] == "conflict"


def test_browser_serializes_mqtt_before_api_lock(native, tmp_path, monkeypatch):
    # The browser holds the real schedule lock. A separate interpreter runs the real MQTT handler.
    root = Path(__file__).resolve().parents[2]
    script = """
import os
from pathlib import Path
from types import SimpleNamespace
import main
import process_lock

root = Path(os.environ["DB_PATH"]).parent
original = process_lock.schedule
def entering(vin):
    (root / "attempt").touch()
    return original(vin)
process_lock.schedule = entering
main.use_pin_of = lambda *a: None
api = SimpleNamespace(get_charge_schedule=lambda vin: {"chargeEnable": 1, "starttime": "22:00"},
                      set_charge_schedule=lambda vin, **kw: (root / "sent").touch())
main._handle_mqtt_command(SimpleNamespace(_api=api), SimpleNamespace(), SimpleNamespace(),
                          "SYNTHETIC_A", "charge_limit", "80")
"""
    env = dict(os.environ, DB_PATH=str(native.path), PYTHONPATH=os.pathsep.join(
        str(root / path) for path in ("poller", "web", "tests")))
    child = None

    def browser():
        nonlocal child
        child = subprocess.Popen([sys.executable, "-c", "import no_internet\n" + script], env=env, cwd=tmp_path)
        deadline = time.monotonic() + 10
        while not (tmp_path / "attempt").exists() and time.monotonic() < deadline and child.poll() is None:
            time.sleep(.025)
        assert (tmp_path / "attempt").exists()
        time.sleep(.1)
        assert not (tmp_path / "sent").exists()
        return True, ""

    try:
        assert main._schedule_write(browser)()[0]
        assert child.wait(timeout=10) == 0 and (tmp_path / "sent").exists()
    finally:
        if child and child.poll() is None:
            child.kill()
            child.wait()


def test_readback_failure_never_retries(call, cars, charge):
    cars.api.get_charge_schedule = lambda vin: None if cars.api.vins else PLAN.copy()
    result = call(action="charge_limit", percent=90, vehicle_id=cars.b)
    assert result.get("outcome") == "accepted_unconfirmed" and result["verified"] is False
    assert cars.api.vins == ["SYNTHETIC_B"]


def test_browser_climate_preserves_other_entries(cars, monkeypatch):
    entries = [{"set_id": "first"}, {"set_id": "second"}]
    monkeypatch.setattr(cars.session, "get_climate_schedule", lambda: entries)
    writes = []
    cars.api.set_climate_schedule = lambda vin, controls: writes.append(controls) or cars.api.invoke(vin)
    options = dict(preset="cool", start_hhmm="08:30", day_positions=[1])
    command_client.save_climate_schedule(enabled=True, **options)
    assert writes[0][0]["set_id"] == "first" and writes[0][1:] == entries[1:]
    command_client.save_climate_schedule(enabled=False, **options)
    assert writes[1] == entries[1:]
    monkeypatch.setattr(cars.session, "get_climate_schedule", lambda: None)
    assert not command_client.save_climate_schedule(enabled=False, **options)[0]
    assert len(writes) == 2


def test_ha_destination_pinned_before_http(monkeypatch):
    monkeypatch.setattr(ha_client, "_creds", lambda: ("https://changed.invalid", "synthetic"))
    monkeypatch.setattr(ha_client.urllib.request, "urlopen", lambda *a, **k: pytest.fail("unexpected request"))
    assert not ha_client.call_service("number", "set_value", {}, expected_base="https://fixture.invalid")
