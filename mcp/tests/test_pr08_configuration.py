"""Authenticated settings and pricing on disposable native databases."""
import json
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from fakes.providers import HomeAssistant
from mate_mcp.entry import ForkApp
from mate_mcp.tokens import create_token
from mate_mcp.vehicles import Vehicles
from test_pr01_targeting import native
from test_pr01_transport import _handshake, _post, _result


SECRET = "synthetic-write-only-value"
POLICY = 'enabled=true\nallowed_hosts=["mate.test"]\n'


@pytest.fixture
def config(native, tmp_path, monkeypatch, caplog):
    import crypto
    import db
    import db_reader as mate
    import ha_client

    for key in ("SUPERVISOR_TOKEN", "HASSIO_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(ha_client, "is_configured", HomeAssistant(configured=False).is_configured)
    monkeypatch.setattr(crypto, "_fernet", None)
    path = tmp_path / "cars.db"
    database = db.Database(str(path))
    conn = database._conn
    with sqlite3.connect(native.path) as source:
        conn.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", source.execute("SELECT * FROM settings"))
        conn.executemany("INSERT INTO vehicles(id,vin,car_type) VALUES (?,?,?)", source.execute("SELECT * FROM vehicles"))
    conn.commit()
    monkeypatch.setattr(mate, "DB_PATH", str(path))
    monkeypatch.setenv("DB_PATH", str(path))
    app = ForkApp(Starlette(), tmp_path / "policy")
    app.loader.path.parent.mkdir()
    app.loader.path.write_text(POLICY + "control_enabled=true\n")
    native.seed(app.store)
    ids = {car["model"]: car["vehicle_id"] for car in Vehicles(app.store).list()[0]}
    with TestClient(app, base_url="http://mate.test") as client:
        sessions = {}

        def call(tool, action, *, scopes="edit", car=None, **args):
            if scopes not in sessions:
                sessions[scopes] = _handshake(client, create_token(app.store, "tester", set(scopes.split()))[1])
            args.update(action=action, target="vehicle" if car else "instance")
            if car:
                args["vehicle_id"] = ids[car]
            result = _result(_post(client, sessions[scopes], "tools/call",
                                   params={"name": "mate_update_" + tool, "arguments": args}))
            assert SECRET not in json.dumps(result)
            assert "SYNTHETIC_" not in json.dumps(result)
            return result["structuredContent"]

        yield SimpleNamespace(call=call, conn=conn, ids=ids, app=app, mate=mate)
    assert not native.cloud.calls
    assert SECRET not in caplog.text
    assert SECRET.encode() not in app.store.path.read_bytes()
    conn.close()


def test_cards_and_live_poll_settings(config):
    call = config.call
    cases = [
        ("language", {"language": "pt-PT"}, "language", "pt-PT"),
        ("currency", {"currency": "USD"}, "currency", "USD"),
        ("units", {"unit_system": "imperial_uk"}, "unit_system", "imperial_uk"),
        ("timezone", {"timezone": "Europe/Lisbon"}, "timezone", "Europe/Lisbon"),
        ("poll_cadence", {"poll_parked": 45, "poll_driving": 20}, "poll_parked", "45"),
        ("trip_defaults", {"drive_mode": "eco", "one_pedal": False}, "default_one_pedal", "0"),
        ("outside_temp", {"enabled": False}, "outside_temp_enabled", "0"),
        ("elevation", {"enabled": True}, "elevation_enabled", "1"),
        ("charge_detect", {"charge_detect_min_a": 1.2}, "charge_detect_min_a", "1.2"),
        ("retention", {"positions_retention_days": 60}, "positions_retention_days", "60"),
        ("advanced", {"charge_dc_min_kw": 13}, "charge_dc_min_kw", "13"),
        ("advanced", {"reset": True}, "charge_dc_min_kw", "11.0"),
        ("map_display", {"map_trips_shown": 3, "map_station_top_n": 5}, "map_trips_shown", "3"),
    ]
    for action, args, key, expected in cases:
        assert call("settings", action, **args)["outcome"] == "done"
        assert config.mate.get_setting(key) == expected
    assert call("settings", "language", language="de", scopes="read") == {"code": "forbidden"}
    assert call("settings", "poll_cadence", poll_parked=2, poll_driving=10) == {"code": "invalid_argument"}
    assert config.mate.get_setting("poll_parked") == "45"
    args = {"enabled": True, "from_month": ""}
    preview = call("settings", "cloud_import", **args)
    assert preview["outcome"] == "confirmation_required"
    assert config.mate.get_setting("api_v2_import_cloud_trips") != "1"
    assert call("settings", "cloud_import", **args, confirmation_token=preview["confirmation_token"])["outcome"] == "done"
    assert config.mate.get_setting("api_v2_import_cloud_trips") == "1"
    with config.app.store.connect() as db:
        rows = db.execute("SELECT event FROM audit WHERE operation='update_settings.cloud_import' ORDER BY id")
        assert [r[0] for r in rows] == ["request", "token_use", "operation"]


def test_secrets_and_provider_failures(config):
    cases = [
        ("abrp", {"enabled": True, "car": "T03", "token": SECRET}, "abrp_token_synthetic_b"),
        ("ntfy", {"enabled": False, "topic": "fixture", "groups": ["doors"], "token": SECRET}, "ntfy_token"),
        ("mqtt", {"enabled": False, "password": SECRET, "tls": True}, "mqtt_pass"),
        ("geocoder", {"provider": "geoapify", "key": SECRET}, "geocoder_key"),
        ("charger_locator", {"enabled": False, "ocm_key": SECRET, "tomtom_key": SECRET}, "tomtom_key"),
    ]
    config.app.loader.path.write_text(POLICY + '[confirm]\n"update_settings.mqtt"=true\n')
    for key, args, setting in cases:
        response = config.call("settings", key, **args)
        if key == "mqtt":
            assert response["preview"]["password"] == "value hidden"
            response = config.call("settings", key, **args, confirmation_token=response["confirmation_token"])
        assert response["configured"]
        assert config.mate.get_secret(setting) == SECRET
        assert SECRET not in config.mate.get_setting(setting)
    assert not config.mate.get_setting("abrp_token_synthetic_a")
    assert config.call("wallbox", "test_connection") == {"code": "integration_unavailable"}
    assert config.call("settings", "mqtt_test") == {"code": "integration_unavailable"}


@pytest.mark.parametrize(("tool", "key", "args", "host"), [
    ("settings", "integration_destination", {"mqtt_broker": "broker.test", "mqtt_port": 1883}, "broker.test"),
    ("settings", "integration_destination", {"ntfy_server": "https://notify.test"}, "notify.test"),
    ("wallbox", "set_connection", {"ha_url": "https://ha.test", "ha_token": SECRET}, "ha.test"),
])
def test_destination_requires_admin_control_and_same_effect(config, tool, key, args, host):
    call = config.call
    assert call(tool, key, **args) == {"code": "forbidden"}
    config.app.loader.path.write_text(POLICY)
    assert call(tool, key, scopes="admin", **args) == {"code": "forbidden"}
    config.app.loader.path.write_text(POLICY + "control_enabled=true\n")
    prompt = call(tool, key, scopes="admin", **args)
    assert prompt["preview"]["host"] == host
    assert prompt["preview"]["credential"]
    assert not config.mate.get_setting(next(iter(args)))
    changed = {**args, next(iter(args)): "different.test" if "mqtt_broker" in args else "https://different.test"}
    conflict = call(tool, key, scopes="admin", confirmation_token=prompt["confirmation_token"], **changed)
    assert conflict["code"] == "conflict"
    assert not config.mate.get_setting(next(iter(args)))
    token = call(tool, key, scopes="admin", **args)["confirmation_token"]
    assert call(tool, key, scopes="admin", confirmation_token=token, **args)["outcome"] == "done"
    assert config.mate.get_setting(next(iter(args))) == next(iter(args.values()))


def test_edit_cannot_smuggle_destinations(config):
    for tool, key, args in [
        ("settings", "mqtt", {"enabled": True, "mqtt_broker": "other.test"}),
        ("settings", "ntfy", {"enabled": True, "ntfy_server": "https://other.test", "topic": "t", "groups": []}),
        ("wallbox", "set_enabled", {"enabled": True, "ha_url": "http://other.test"}),
    ]:
        assert config.call(tool, key, **args) == {"code": "invalid_argument"}


def test_profile_rates_and_mapping(config):
    call, mate = config.call, config.mate
    mate.set_setting("ha_url", "https://saved.test")
    mate.set_secret("ha_token", SECRET)
    assert call("wallbox", "set_enabled", enabled=True)["outcome"] == "done"
    assert call("wallbox", "set_keywords", keywords="meter")["outcome"] == "done"
    profile = call("wallbox", "save_profile", name="Test")["profile_id"]
    assert call("prices", "set_flat", rates={"HOME": 0.21, "AC": 0})["outcome"] == "done"
    assert mate.get_setting("wallbox_active_profile") == profile
    assert call("wallbox", "set_entities", entities={"power": "sensor.power"})["outcome"] == "done"
    assert not mate.get_setting("wallbox_active_profile")
    assert call("prices", "set_flat", rates={"HOME": 0.42})["outcome"] == "done"
    assert call("wallbox", "load_profile", profile_id=profile) == {"code": "forbidden"}
    args = {"profile_id": profile, "scopes": "admin"}
    prompt = call("wallbox", "load_profile", **args)
    assert prompt["preview"]["host"] == "saved.test"
    assert prompt["preview"]["credential"] == "profile HA token"
    assert call("wallbox", "load_profile", **args, confirmation_token=prompt["confirmation_token"])["outcome"] == "done"
    assert mate.get_charge_prices()["price_home_kwh"] == 0.21
    assert mate.get_secret("ha_token") == SECRET
    token = call("wallbox", "delete_profile", profile_id=profile)["confirmation_token"]
    assert call("wallbox", "delete_profile", profile_id=profile, confirmation_token=token)["outcome"] == "done"
    assert mate.get_setting("wallbox_profiles") == "[]"
    assert not mate.get_setting("wallbox_active_profile")


def test_capacity_and_places_ignore_picker(config):
    assert config.call("settings", "capacity", car="T03", battery_capacity_kwh=42, battery_nominal_kwh=44)["outcome"] == "done"
    rows = config.conn.execute("SELECT id, capacity_kwh, capacity_nominal_kwh FROM vehicles ORDER BY id").fetchall()
    assert tuple(rows[1]) == (2, 42, 44) and rows[0][1] != 42
    assert config.mate.get_setting("active_vehicle_vin") == "SYNTHETIC_A"
    place = dict(name="Test", latitude=38, longitude=-9, enabled=True, radius_m=100, rate=0.1, charge_type="HOME")
    assert config.call("prices", "save_charging_place", car="T03", **place) == {"code": "forbidden"}
    assert config.call("prices", "save_charging_place", car="T03", scopes="edit location", **place)["outcome"] == "done"
    row = config.conn.execute("SELECT id,vehicle_id FROM charging_places").fetchone()
    assert row[1] == 2
    assert config.call("prices", "save_charging_place", car="C10", scopes="edit location", id=row[0], **place) == {"code": "not_found"}


def test_rate_and_mode_changes_leave_saved_costs_frozen(config):
    conn, call = config.conn, config.call
    conn.executescript("""
        INSERT INTO charges(id,vehicle_id,started_at,ended_at,cost,cost_manual,location_type)
        VALUES (1,1,'2026-01-01','2026-01-02',4,0,'HOME'),(2,1,'2026-01-02','2026-01-03',9,1,'AC');
    """)
    assert call("prices", "set_flat", rates={"HOME": 0.4})["outcome"] == "done"
    assert call("prices", "set_mode", modes={"HOME": "tou"})["outcome"] == "done"
    assert call("prices", "set_mode", modes={"AC": "dynamic"}) == {"code": "invalid_argument"}
    bands = [{"start": "00:00", "end": "24:00", "prices": {"HOME": 0.10}, "days": [0, 3]}]
    assert call("prices", "set_tou_bands", bands=bands, method="split")["outcome"] == "done"
    for action in ("set_custom_kwh_sensor", "set_dynamic_sensor"):
        assert call("prices", action, charge_type="HOME", entity="sensor.kwh")["outcome"] == "done"
    assert config.mate.get_cost_config()["bands"][0]["prices"]["HOME"] == 0.1
    assert [r[0] for r in conn.execute("SELECT cost FROM charges ORDER BY id")] == [4, 9]


@pytest.mark.parametrize("auto", [True, False])
def test_native_merged_pricing_matches_all_changed_rows(config, auto):
    mate, conn = config.mate, config.conn
    action = "set_auto_home" if auto else "set_home_default"
    setting = "wallbox_auto_home" if auto else "home_charges_default"
    mate.set_setting("price_home_kwh", "0.25")
    conn.executescript("""
        INSERT INTO charges(id,vehicle_id,started_at,ended_at,energy_added_kwh,ac_energy_kwh,location_type,cost,merged_into_id)
        VALUES (11,1,'2026-01-01','2026-01-02',5,6,'AC',8,NULL),
               (12,1,'2026-01-02','2026-01-03',8,10,NULL,NULL,11),
               (13,3,'2026-01-03','2026-01-04',7,9,NULL,NULL,NULL);
    """)
    if not auto:
        conn.execute("UPDATE charges SET location_type='HOME' WHERE id=12")
        conn.commit()
    mate.set_setting(setting, "1")
    assert (mate.auto_confirm_home_charges() if auto else mate.price_default_home_charges()) == 1
    expected = [r[0] for r in conn.execute("SELECT cost FROM charges ORDER BY id")]
    assert expected == [1.5, 2.5, None]
    mate.set_setting(setting, "0")
    conn.execute("UPDATE charges SET location_type='AC',cost=8 WHERE id=11")
    conn.execute("UPDATE charges SET location_type=?,cost=NULL WHERE id=12", (None if auto else "HOME",))
    conn.commit()
    mate.set_setting("active_vehicle_vin", "SYNTHETIC_B")
    result = config.call("prices", action, enabled=True)
    assert result["priced"] == 1 and result["total"] == 4
    assert result["changed"] == [
        {"vehicle_id": config.ids["C10"], "charge_id": 11, "old_cost": 8, "new_cost": 1.5},
        {"vehicle_id": config.ids["C10"], "charge_id": 12, "old_cost": None, "new_cost": 2.5},
    ]
    assert [r[0] for r in conn.execute("SELECT cost FROM charges ORDER BY id")] == expected
    assert mate.get_setting("active_vehicle_vin") == "SYNTHETIC_B"


def test_confirmation_filtering_and_partial_edits(config):
    call = config.call
    config.app.loader.path.write_text(POLICY + """[confirm]
"update_wallbox.set_entities"=true
"update_wallbox.set_keywords"=true
"update_wallbox.save_profile"=true
"update_prices.set_dynamic_sensor"=true
""")
    for tool, key, args in [
        ("wallbox", "set_entities", {"entities": {"power": "sensor.my_house"}}),
        ("wallbox", "set_keywords", {"keywords": "my_house"}),
        ("wallbox", "save_profile", {"name": "my_house"}),
        ("prices", "set_dynamic_sensor", {"entity": "sensor.my_house", "charge_type": "HOME"}),
    ]:
        for scopes in ("edit", "edit record_text", "edit location"):
            prompt = call(tool, key, scopes=scopes, **args)
            assert prompt["outcome"] == "confirmation_required"
            assert "my_house" not in json.dumps(prompt)
    assert call("settings", "mqtt", enabled=True, password=SECRET, discovery=True)["outcome"] == "done"
    assert call("settings", "mqtt", enabled=False)["outcome"] == "done"
    assert config.mate.get_secret("mqtt_pass") == SECRET
    assert config.mate.get_setting("mqtt_discovery") == "1"
    assert call("settings", "map_display", map_station_top_n=12)["outcome"] == "done"
    assert call("settings", "map_display", map_trips_shown=54)["outcome"] == "done"
    assert config.mate.get_setting("map_station_top_n") == "12"
    assert call("settings", "cloud_import", enabled=True, from_month="2001-01") == {"code": "invalid_argument"}


def test_pending_destination_cannot_use_replaced_credentials(config):
    call, mate = config.call, config.mate
    mate.set_secret("ha_token", SECRET)
    args = {"scopes": "admin", "ha_url": "https://new.test"}
    token = call("wallbox", "set_connection", **args)["confirmation_token"]
    mate.set_secret("ha_token", "credential-changed")
    result = call("wallbox", "set_connection", confirmation_token=token, **args)
    assert result["code"] == "conflict"
    assert "credential-changed" not in str(result)
    assert not mate.get_setting("ha_url")
    assert call("wallbox", "set_connection", scopes="admin", ha_url="https://user:pass@bad.test") == {"code": "invalid_argument"}


def test_foreign_merged_piece_blocks_the_entire_sweep(config):
    config.conn.executescript("""
        INSERT INTO charges(id,vehicle_id,started_at,ended_at,energy_added_kwh,ac_energy_kwh,merged_into_id)
        VALUES (11,1,'2026-01-01','2026-01-02',5,6,NULL),
               (12,3,'2026-01-02','2026-01-03',8,10,11);
    """)
    assert config.call("prices", "set_auto_home", enabled=True) == {"code": "conflict"}
    assert config.mate.get_setting("wallbox_auto_home") != "1"
    assert config.conn.execute("SELECT COUNT(*) FROM charges WHERE location_type IS NOT NULL").fetchone()[0] == 0


def test_probe_actions_require_saved_credentials(config):
    assert config.call("settings", "ntfy_test") == {"code": "integration_unavailable"}
    assert config.call("settings", "charger_locator_test") == {"code": "integration_unavailable"}
    assert config.call("settings", "mqtt_test", mqtt_broker="other.test") == {"code": "invalid_argument"}


def test_integral_json_numbers_round_trip_to_native_readers(config):
    call = config.call
    assert call("settings", "poll_cadence", poll_parked=45.0, poll_driving=20.0)["outcome"] == "done"
    assert int(config.mate.get_setting("poll_parked")) == 45
    assert int(config.mate.get_setting("poll_driving")) == 20
    assert call("settings", "retention", positions_retention_days=45.0)["outcome"] == "done"
    assert int(config.mate.get_setting("positions_retention_days")) == 45


def test_recreated_vehicle_invalidates_pending_configuration(config):
    config.app.loader.path.write_text(POLICY + '[confirm]\n"update_settings.capacity"=true\n')
    change = {"car": "T03", "battery_capacity_kwh": 42, "battery_nominal_kwh": 44}
    token = config.call("settings", "capacity", **change)["confirmation_token"]
    config.conn.execute("UPDATE vehicles SET id=9 WHERE id=2")
    config.conn.commit()
    result = config.call("settings", "capacity", confirmation_token=token, **change)
    assert result["code"] == "conflict"
    assert config.conn.execute("SELECT capacity_kwh FROM vehicles WHERE id=9").fetchone()[0] != 42


def test_every_action_checks_scope_and_target(config):
    from mate_mcp.catalog import OPERATIONS

    vehicle_actions = {"save_charging_place", "capacity", "abrp"}
    admin_actions = {"integration_destination", "set_connection", "load_profile"}
    operations = [op for op in OPERATIONS.values() if op.tool.owner == "08"]
    assert len(operations) == 39
    for op in operations:
        name = op.tool.name.removeprefix("mate_update_")
        scope = "admin" if op.action in admin_actions else "edit"
        assert config.call(name, op.action, scopes="read") == {"code": "forbidden"}
        wrong_car = None if op.action in vehicle_actions else "T03"
        assert config.call(name, op.action, scopes=scope, car=wrong_car) == {"code": "invalid_argument"}
    with config.app.store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 0


def test_settings_discovery_does_not_install_demo_providers(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    paths = os.pathsep.join(str(root / p) for p in ("tests", "web", "poller", "mcp/src"))
    env = {"MATE_DEMO": "1", "DB_PATH": str(tmp_path / "demo.db"), "PYTHONPATH": paths}
    subprocess.run([sys.executable, "-c", """
import no_internet
import mate_api
import sys
import ha_client
before = ha_client.get_live
from mate_mcp.tools import mate_update_settings
assert "main" not in sys.modules
assert ha_client.get_live is before
"""], cwd=tmp_path, env=env, check=True)
