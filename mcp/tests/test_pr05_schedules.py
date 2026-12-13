import json

from starlette.applications import Starlette
from starlette.testclient import TestClient

from mate_mcp.entry import ForkApp
from mate_mcp.fingerprint import fingerprint
from mate_mcp.tokens import create_token
from mate_mcp.vehicles import Vehicles
from test_pr01_targeting import native
from test_pr01_transport import _handshake, _post, _result


def test_stored_schedules(native, tmp_path):
    app = ForkApp(Starlette(), tmp_path / "policy")
    app.loader.path.parent.mkdir()
    app.loader.path.write_text('enabled=true\nallowed_hosts=["mate.test"]\n')
    native.seed(app.store)
    vehicles = Vehicles(app.store)
    ids = {car["model"]: car["vehicle_id"] for car in vehicles.list()[0]}
    for key, value in {"charge_limit_percent": "91", "charge_sched_enabled": "1",
                       "charge_sched_end": "11:30", "charge_limit_percent_synthetic_b": "80",
                       "charge_sched_enabled_synthetic_b": "0", "charge_sched_start_synthetic_b": "23:00",
                       "ready_automation_synthetic_b": '{"enabled":true,"secret":"omit-me"}'}.items():
        native.setting(key, value)
    with TestClient(app, base_url="http://mate.test") as client:
        session = _handshake(client, create_token(app.store, "tester", {"read"})[1])

        def call(view, car="T03", **extra):
            result = _result(_post(client, session, "tools/call", params={
                "name": "mate_get_schedules", "arguments": {"vehicle_id": ids[car], "view": view, **extra}}))
            assert "SYNTHETIC" not in json.dumps(result) and "omit-me" not in json.dumps(result)
            return result["structuredContent"]

        for key in ("mqtt_broker", "mqtt_pass", "ntfy_topic", "ha_token", "abrp_token_synthetic_b", "abrp_token"):
            native.setting(key, "private-value")

        def settings(target, view="all", **extra):
            result = _result(_post(client, session, "tools/call", params={
                "name": "mate_get_settings", "arguments": {"target": target, "view": view, **extra}}))
            assert "private-value" not in json.dumps(result)
            return result["structuredContent"]

        for key in ("geocoder_provider", "geocoder_key", "tomtom_key", "ocm_key", "ntfy_token", "default_drive_mode"):
            native.setting(key, "private-value")
        native.setting("default_one_pedal", "0")
        native.setting("charge_detect_min_a", "3.5")
        native.setting("vampire_min_hours", "NaN")
        full = settings("instance")["data"]
        assert full["mqtt"]["settings_present"] and full["mqtt"]["password_stored"]
        assert full["trip_defaults"] == {"drive_mode": None, "one_pedal": False}
        assert full["advanced"]["charge_detect_min_a"] == 3.5
        assert full["advanced"]["vampire_min_hours"] is None
        assert full["map"]["station_min_sessions"] == 1 and full["elevation_enabled"]
        integrations = settings("instance", "integrations")["data"]
        assert "map" not in integrations and integrations["ntfy"]["token_stored"]
        assert integrations["geocoder"] == {"provider": None, "key_stored": True}
        assert integrations["charger_locator"]["tomtom_key_stored"]
        assert settings("instance", vehicle_id=ids["T03"])["code"] == "invalid_argument"
        assert settings("vehicle")["code"] == "invalid_argument"
        for model in ids:
            assert settings("vehicle", vehicle_id=ids[model])["data"]["abrp"]["token_stored"] == (model == "T03")
        for view in ("charge_schedule", "charge_plan"):
            assert call(view, "C10")["code"] == "not_ready"
            partial = call(view)
            assert not partial["complete"] and "fingerprint" not in partial and partial["observed_at"] is None
        assert call("charge_schedule")["data"] == {"enabled": False, "start": "23:00", "end": None}
        assert call("charge_plan")["data"] == {"target_percent": 80}
        for vin in ("SYNTHETIC_B", "SYNTHETIC_A"):
            native.setting("active_vehicle_vin", vin)
            assert call("charge_plan", "C10")["code"] == "not_ready"
            assert call("charge_plan", "T03")["data"] == {"target_percent": 80}
        ready = call("ready_automation")
        assert ready["data"]["enabled"] and ready["fingerprint"] == fingerprint(ready["data"])
        assert not call("ready_automation", "C10")["data"]["enabled"]
        for view in ("prepare_car", "climate_schedule"):
            assert call(view)["code"] == "unsupported_capability"
        assert call("charge_plan", refresh=True)["code"] == "invalid_argument"
        native.cloud.vins = ["SYNTHETIC_A"]
        native.seed(app.store)
        assert call("charge_plan")["code"] == "not_found"
        assert not native.cloud.calls
