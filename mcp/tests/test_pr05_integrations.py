import json
import sqlite3
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from fakes.providers import Geography, HomeAssistant
from mate_mcp.entry import ForkApp
from mate_mcp.tokens import create_token
from mate_mcp.vehicles import Vehicles
from test_pr01_targeting import native
from test_pr01_transport import _handshake, _post, _result


@pytest.fixture
def wire(native, tmp_path, monkeypatch):
    import db
    import db_reader

    for key in ("SUPERVISOR_TOKEN", "HASSIO_TOKEN", "MATE_AUTH_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / "cars.db"
    database = db.Database(str(path))
    conn = database._conn
    with sqlite3.connect(native.path) as source:
        conn.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", source.execute("SELECT * FROM settings"))
        conn.executemany("INSERT INTO vehicles(id,vin,car_type) VALUES (?,?,?)", source.execute("SELECT * FROM vehicles"))
    conn.executescript("""
        INSERT OR REPLACE INTO settings VALUES ('wallbox_enabled','1'),('timezone','UTC'),
          ('wallbox_entities','{"power":"sensor.wallbox_power","energy":"sensor.wallbox_energy"}'),
          ('wallbox_profiles','[{"id":"ab120000","name":"Secret Place","ha_url":"private-value","ha_token":"private-value"}]');
        INSERT INTO charges(id,vehicle_id,started_at,ended_at,energy_added_kwh,ac_energy_kwh,location_type)
        VALUES (11,1,'2025-01-02T00:00:00+00:00','2025-01-02T01:00:00+00:00',9,10,'HOME'),
               (22,2,'2025-01-02T00:00:00+00:00','2025-01-02T01:00:00+00:00',8,10,'HOME'),
               (33,3,'2025-01-02T00:00:00+00:00','2025-01-02T01:00:00+00:00',90,100,'HOME');
        INSERT INTO positions(vehicle_id,recorded_at,charging,charge_current_a,charge_voltage_v)
          SELECT vehicle_id,started_at,1,-10,400 FROM charges;
    """)
    now = datetime.now(timezone.utc).isoformat()
    conn.executemany("INSERT INTO positions(vehicle_id,recorded_at,frame_ts,latitude,longitude,plug_connected) "
                     "VALUES (?,?,?,?,?,?)", [(i, now, int(time.time()*1000), 35+i, -9, i-1) for i in (1, 2)])
    conn.commit()
    monkeypatch.setattr(db_reader, "DB_PATH", str(path))
    monkeypatch.setenv("DB_PATH", str(path))
    app = ForkApp(Starlette(), tmp_path / "policy")
    app.loader.path.parent.mkdir()
    app.loader.path.write_text('enabled=true\nallowed_hosts=["mate.test"]\n')
    native.seed(app.store)
    ids = {car["model"]: car["vehicle_id"] for car in Vehicles(app.store).list()[0]}
    with TestClient(app, base_url="http://mate.test") as client:
        sessions = {}

        def call(view, car=None, *, location=False, **args):
            if location not in sessions:
                scopes = {"read", "location"} if location else {"read"}
                sessions[location] = _handshake(client, create_token(app.store, "tester", scopes)[1])
            name = "navigation" if view in ("geocode", "reverse_geocode", "current_address", "nearby_chargers") else "wallbox"
            arguments = {"view": view, "target": "vehicle" if car else "instance", **args}
            if car:
                arguments["vehicle_id"] = ids[car]
            result = _result(_post(client, sessions[location], "tools/call",
                                   params={"name": "mate_get_" + name, "arguments": arguments}))
            for secret in ("private-value", "SYNTHETIC", "HISTORICAL", "Secret Place"):
                assert secret not in json.dumps(result)
            return result["structuredContent"]

        yield SimpleNamespace(call=call, conn=conn, native=native, db=database, app=app, ids=ids)
    assert not native.cloud.calls
    conn.close()


def test_navigation_scope_position_and_picker(wire, monkeypatch):
    import geocode
    import main

    geo = Geography(addresses={("A", "B"): {"lat": 37, "lon": -9, "label": "A", "key": "private-value"}},
                    places={(37, -9): {"display_name": "Second", "raw": "private-value"},
                            (36, -9): {"display_name": "First"}})
    monkeypatch.setattr(geocode, "geocode", geo.geocode)
    monkeypatch.setattr(geocode, "reverse_place", geo.reverse_place)
    monkeypatch.setattr(geocode, "reverse_geocode", lambda lat, lon, *a: geo.reverse_place(lat, lon)["display_name"])
    call = wire.call
    before = list(wire.conn.iterdump())
    assert call("geocode", address="A")["code"] == "forbidden"
    assert call("current_address", "T03")["code"] == "forbidden"
    assert call("reverse_geocode", "T03", location=True, lat=3)["code"] == "invalid_argument"
    assert not geo.lookups
    assert call("geocode", address="A", city="B", location=True)["data"]["lat"] == 37
    assert geo.lookups == [("geocode", "A", "B")]
    assert call("reverse_geocode", "T03", location=True)["data"]["display_name"] == "Second"
    assert call("current_address", "T03", location=True)["data"]["display_name"] == "Second"
    assert geo.lookups[-1] == ("reverse_place", 37, -9)
    assert call("geocode", address="unknown", location=True)["code"] == "not_found"
    assert list(wire.conn.iterdump()) == before
    with TestClient(main.app, base_url="http://localhost") as browser:
        assert browser.get("/api/nav/current-address").text == "First"
        wire.db.set_setting("active_vehicle_vin", "SYNTHETIC_B")
        assert browser.get("/api/nav/current-address").text == "Second"
        assert call("current_address", "C10", location=True)["data"]["display_name"] == "First"
    wire.conn.execute("UPDATE positions SET frame_ts=1000 WHERE vehicle_id=2")
    wire.conn.execute("DELETE FROM positions WHERE vehicle_id=1")
    wire.conn.commit()
    count = len(geo.lookups)
    for car in ("C10", "T03"):
        assert call("current_address", car, location=True)["code"] == "not_ready"
    assert len(geo.lookups) == count


def test_charger_coverage_and_bounds(wire, monkeypatch):
    import charger_locator as locator

    geo = Geography()
    monkeypatch.setattr(locator, "_query", geo.find_nearby)
    monkeypatch.setattr(locator, "_ocm_key", lambda: "private-value")
    monkeypatch.setattr(locator, "_ocm_stations", lambda *args: None)
    monkeypatch.setattr(locator, "_tomtom_stations", lambda *args: [])
    monkeypatch.setattr(locator, "_pun_stations", lambda *args, **kwargs: [])
    call = wire.call
    assert call("nearby_chargers", "T03")["code"] == "forbidden"
    assert call("nearby_chargers", "T03", location=True, radius_m=11)["code"] == "invalid_argument"
    assert not geo.lookups
    empty = call("nearby_chargers", "T03", location=True)["data"]
    assert empty["stations"] == [] and empty["widened"]
    assert geo.lookups == [("find_nearby", 37, -9, radius, 1000, "") for radius in (2000, 2500, 5000, 10000)]
    assert empty["attempts"][0] == {"radius_m": 2000, "answered": 1, "attempted": 2}
    assert call("nearby_chargers", "T03", location=True, operator="none")["data"]["widened"] is False
    geo.stations = [{"lat": 37.0001, "lon": -9, "tags": {"name": "Near", "key": "private-value"}}]
    assert call("nearby_chargers", "T03", location=True)["data"]["stations"][0]["name"] == "Near"
    monkeypatch.setattr(locator, "_query", lambda *args: None)
    assert call("nearby_chargers", "T03", location=True)["code"] == "integration_unavailable"


def test_meter_and_vehicle_are_separate(wire, monkeypatch):
    import ha_client as ha

    provider = HomeAssistant(states={"sensor.wallbox_power": 7200, "sensor.wallbox_energy": 999})
    monkeypatch.setattr(ha, "is_configured", provider.is_configured)

    def request(path):
        assert path == "/api/states"
        return 200, [dict(entity_id=eid, state=str(provider.get_state(eid)),
                          attributes={"unit_of_measurement": "W" if "power" in eid else "kWh",
                                      "friendly_name": "private-value"}) for eid in provider.states]

    monkeypatch.setattr(ha, "_request", request)
    call = wire.call
    before = list(wire.conn.iterdump())
    assert call("profiles")["data"]["profiles"] == [{"active": False, "id": "ab120000", "enabled": False}]
    assert call("status")["data"]["enabled"]
    assert call("compare")["code"] == "invalid_argument"
    assert call("live", "T03")["code"] == "invalid_argument"
    assert not provider.lookups
    live = call("live")["data"]
    assert live["shared_meter"]["power_kw"] == 7.2 and "car" not in live
    assert live["shared_meter"]["meter_energy_kwh"] == 999
    for car, expected in (("T03", True), ("C10", False)):
        data = call("compare", car)["data"]
        assert data["car"]["plugged"] is expected
        assert data["car"]["session_energy_kwh"] is None
        assert data["shared_meter"] == live["shared_meter"]
    assert "candidate_counts" in call("entities")["data"]
    assert "sensor.wallbox_power" in call("entities", location=True)["data"]["candidates"]["power"]
    assert list(wire.conn.iterdump()) == before
    provider.states.clear()
    assert call("entities")["data"]["candidate_counts"]["power"] == 0
    assert call("live")["data"]["shared_meter"]["charging"] is None
    monkeypatch.setattr(ha, "_request", lambda path: (503, "private-value"))
    assert ha.list_entities() == []
    for view in ("entities", "live"):
        assert call(view)["code"] == "integration_unavailable"
    wire.db.set_setting("wallbox_enabled", "0")
    monkeypatch.setattr(ha, "_request", lambda path: pytest.fail("disabled wallbox"))
    assert call("live")["code"] == "integration_unavailable"


def test_history_uses_verified_membership_and_stored_samples(wire, monkeypatch):
    import ha_client as ha

    monkeypatch.setattr(ha, "_request", lambda *args: pytest.fail("history initiated a request"))
    call = wire.call
    first = call("sessions", limit=1, month="2025-01", day=2)["data"]
    assert first["totals"]["counted"] == 2 and first["totals"]["eff"] == 85
    assert first["sessions"][0]["charge_id"] == 22
    last = call("sessions", **first["next"])["data"]
    assert last["next"] is None and last["sessions"][0]["charge_id"] == 11
    assert call("sessions", month="2025-02", day=31)["code"] == "invalid_argument"
    assert call("compare", "T03", charge_id=11)["code"] == "not_found"
    import db_reader

    wire.conn.execute("INSERT INTO ha_samples(vehicle_id,recorded_at,kind,value) "
                      "SELECT vehicle_id,started_at,?,vehicle_id*3 FROM charges", (db_reader.WALLBOX_SAMPLE_KINDS["power"],))
    wire.conn.commit()
    stored = call("compare", "T03", charge_id=22)["data"]
    assert stored["car_power_kw"] == [4.0] and stored["eff"] == 80
    assert stored["meter_power_kw"] == [6]
    wire.conn.execute("UPDATE charges SET merged_into_id=22 WHERE id=11")
    wire.conn.commit()
    assert call("compare", "T03", charge_id=22)["code"] == "not_found"
    wire.conn.execute("UPDATE charges SET merged_into_id=NULL WHERE id=11")
    wire.conn.commit()
    wire.native.cloud.vins = ["SYNTHETIC_A"]
    wire.native.seed(wire.app.store)
    assert call("sessions")["data"]["totals"]["counted"] == 1
    assert call("compare", "T03")["code"] == "not_found"


def test_demo_sessions_and_entity_permissions(wire, monkeypatch):
    import ha_client as ha

    monkeypatch.setenv("MATE_DEMO", "1")
    monkeypatch.setattr(ha, "_request", lambda *args: pytest.fail("demo contacted HA"))
    assert wire.call("sessions")["data"]["totals"]["counted"] == 3
    assert "candidate_counts" in wire.call("entities")["data"]
    assert "candidates" in wire.call("entities", location=True)["data"]
    assert wire.call("live")["source"] == "demo"
    assert wire.call("geocode", location=True, address="A")["code"] == "integration_unavailable"


def test_read_never_creates_a_decryption_key(wire, tmp_path, monkeypatch):
    import ha_client as ha

    folder = tmp_path / "missing-key"
    folder.mkdir()
    monkeypatch.delenv("MATE_SECRET_KEY", raising=False)
    monkeypatch.setenv("DB_PATH", str(folder / "other.db"))
    monkeypatch.setattr(ha, "_request", lambda *args: pytest.fail("missing key"))
    for setting in ("ha_token", "geocoder_key", "ocm_key"):
        wire.db.set_setting(setting, "enc:v1:private-value")
    assert wire.call("live")["code"] == "integration_unavailable"
    assert wire.call("nearby_chargers", "C10", location=True)["code"] == "integration_unavailable"
    assert wire.call("geocode", address="A", location=True)["code"] == "integration_unavailable"
    assert not list(folder.iterdir())
