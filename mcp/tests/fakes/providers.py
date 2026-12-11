"""Scripted provider boundaries for synthetic Mate tests."""
import base64
import json
import os
import sys
import time
from collections import deque
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace


class CloudReceipts:
    def __init__(self, *outcomes):
        self.outcomes = deque(outcomes)
        self.vins = []
        self.last_new_command_receipt = None

    def invoke(self, vin):
        from leapmotor_cloud.b10_commands import CommandReceipt

        self.vins.append(vin)
        outcome = self.outcomes.popleft()
        if isinstance(outcome, Exception):
            raise outcome
        self.last_new_command_receipt = None if outcome is None else CommandReceipt(outcome, api_code=40)


class HomeAssistant:
    def __init__(self, *, states=None, live=None, mapping=None, configured=True):
        self.states = states or {}
        self.live = live or {}
        self.mapping = mapping or {}
        self.configured = configured
        self.lookups = []

    def is_configured(self):
        return self.configured

    def get_state(self, entity_id):
        self.lookups.append(entity_id)
        return deepcopy(self.states.get(entity_id))

    def get_live(self):
        return deepcopy(self.live)

    def get_mapping(self):
        return deepcopy(self.mapping)


class Geography:
    def __init__(self, *, addresses=None, places=None, stations=None):
        self.addresses = addresses or {}
        self.places = places or {}
        self.stations = stations or []
        self.lookups = []

    def geocode(self, address, city="", provider="", api_key=None):
        self.lookups.append(("geocode", address, city))
        return deepcopy(self.addresses.get((address, city)))

    def reverse_place(self, lat, lon, provider="", api_key=None):
        self.lookups.append(("reverse_place", lat, lon))
        return deepcopy(self.places.get((lat, lon)))

    def find_nearby(self, lat, lon, radius_m, limit=25, name_filter=""):
        self.lookups.append(("find_nearby", lat, lon, radius_m, limit, name_filter))
        return deepcopy(self.stations[:limit])


IMAGE_VINS = ("MCPFIXTURE0000001", "MCPFIXTURE0000002")


def install_image_providers(role, data):
    """Called in test processes only, before their native launcher imports."""
    import mate_api  # noqa: F401 - installs the vendored runtime path
    from leapmotor_cloud.transport import UrllibTransport

    def record(event, vin=None):
        with (data / "provider-events.jsonl").open("a") as out:
            out.write(json.dumps([role, event, vin]) + "\n")

    def no_cloud(*args, **kwargs):
        record("unexpected_cloud")
        raise AssertionError("no cloud wire calls allowed in the image fixture")

    UrllibTransport.send = no_cloud
    if role == "web" and os.environ.get("MATE_TEST_MCP_MEMBERSHIP") == "1":
        import api_v2_bridge
        from mate_mcp import vehicles
        from mate_mcp.native_proof import Proof

        certs = ("synthetic-member-cert", "synthetic-member-key")
        expiry = time.time() + 600
        proof = Proof("synthetic-binding", "synthetic-generation", "synthetic-proof", expiry, {
            "token": "fixture.e30.fixture", "user_id": "synthetic", "device_id": "1" * 32,
            "key": base64.b64encode(b"1" * 32).decode(), "cert": certs[0], "private_key": certs[1],
            "expires_at": expiry,
        })
        vehicles.current_proof = lambda: proof
        certificate_usable = api_v2_bridge.certificate_usable
        api_v2_bridge.certificate_usable = lambda cert, key, **kwargs: (
            (cert, key) == certs or certificate_usable(cert, key, **kwargs))

        def membership_only(_transport, request, *, client_cert):
            expected_url = api_v2_bridge.GLOBAL_ORIGIN + "/app/app-global-service/v1/vehicle/list?"
            if request.method != "GET" or request.url != expected_url or client_cert != tuple(map(Path, certs)):
                no_cloud()
            record("membership")
            response = {"code": 0, "data": {"bindcars": [{"vin": vin} for vin in IMAGE_VINS], "sharedcars": []}}
            return SimpleNamespace(status=200, body=json.dumps(response).encode())

        UrllibTransport.send = membership_only
    if role in {"web", "poller"}:
        # The poller's wallbox and place lookups can also import from the web tree.
        web = str(Path(mate_api.__file__).resolve().parents[1] / "web")
        if web not in sys.path:
            sys.path.append(web)
        import charger_locator
        import geocode
        import ha_client
        import security

        geo = Geography(addresses={("Fixture", ""): {"lat": 45.0, "lon": 9.0, "label": "Fixture"}})

        def locate(*args, **kwargs):
            record("geocode")
            return geo.geocode(*args, **kwargs)

        def reverse(*args, **kwargs):
            record("reverse_geocode")
            return None

        def stations(*args, **kwargs):
            record("charger_locator")
            return geo.find_nearby(*args, **kwargs)

        def ha_request(path, method="GET", payload=None):
            record("home_assistant")
            return 200, ([] if path.rstrip("/") == "/states" else {"message": "Fixture API running"})

        geocode.geocode = locate
        geocode.reverse_geocode = geocode.reverse_place = reverse
        charger_locator.find_nearby = stations
        ha_client._request = ha_request
        if os.environ.get("MATE_TEST_HA_INGRESS") == "1":
            security.INGRESS_PROXY = "127.0.0.2"

    if role != "poller":
        return

    import client
    from db import Database

    class PollerAPI:
        operation_password = ""

        def find_vehicle(self, vin):
            assert vin in IMAGE_VINS
            record("find_vehicle", vin)

        def prepare_car(self, vin, *, params):
            assert vin in IMAGE_VINS and params
            record("prepare_car", vin)

    class PollerCloud:
        def __init__(self, *, username, **kwargs):
            assert username == "synthetic"
            self._vehicles = [SimpleNamespace(vin=vin, car_type="B10", year=2025, abilities=None)
                              for vin in IMAGE_VINS]
            self._vehicle = self._vehicles[0]
            self._api = PollerAPI()
            self._frames = dict.fromkeys(IMAGE_VINS, 0)

        def login(self):
            record("login")

        relogin = login

        def get_status(self, vehicle):
            vin = vehicle.vin
            self._frames[vin] += 1
            second = vin == IMAGE_VINS[1]
            record("status", vin)
            return client.VehicleData(
                vin=vin, timestamp_ms=int(time.time() * 1000), soc=71.0 if second else 60.0,
                range_km=250.0, odometer_km=3000.0 if second else 1000.0, speed_kmh=0.0,
                gear="P", vehicle_state="parked", charging_status=0, charge_power_kw=None,
                latitude=45.0, longitude=9.0, outside_temp=20.0, inside_temp=27.0,
                climate_target_temp=22.0, battery_min_temp=20.0, is_locked=True,
                climate_on=False, climate_cooling=False, climate_heating=False, climate_defrost=False,
                trunk_open=False, windows_open=False, sunshade_pct=None, any_door_open=False,
                plug_connected=second, remaining_charge_min=0, charge_voltage_v=None, charge_current_a=None,
                charge_limit_percent=80, raw_signals={}, ready=self._frames[vin] > 1 and (data / "ready-on").exists(),
            )

        def get_charge_schedule(self):
            record("charge_schedule", self._vehicle.vin)
            return None

        def get_energy_counters(self, vehicle=None):
            record("energy", (vehicle or self._vehicle).vin)
            return None

    client.LeapmotorMateClient = PollerCloud
    if os.environ.get("LEAPMOTOR_USER") == "synthetic":
        path = Path(os.environ["DB_PATH"]).resolve()
        if path.parent != data.resolve():
            raise RuntimeError("poller test database must be in the disposable data directory")
        database = Database(str(path))
        with database._conn:
            database.set_setting("poll_parked", "2")
            if (data / "broker-enabled").is_file():
                for key, value in {"mqtt_enabled": "1", "mqtt_broker": "127.0.0.1", "mqtt_port": "18883",
                                   "mqtt_prefix": "pr01", "mqtt_discovery": "0",
                                   f"ready_automation_{IMAGE_VINS[1].lower()}": '{"enabled":true,"ac_preset":"cool"}'}.items():
                    database.set_setting(key, value)
        database._conn.close()
