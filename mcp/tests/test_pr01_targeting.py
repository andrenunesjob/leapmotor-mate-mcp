import base64
import hashlib
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet


@pytest.fixture
def native(tmp_path, monkeypatch):
    import api_v2_bridge
    import db_reader

    path = tmp_path / "mate.db"
    monkeypatch.setattr(db_reader, "DB_PATH", str(path))
    monkeypatch.setenv("LEAPMOTOR_USER", "fixture-a")
    monkeypatch.delenv("MATE_SECRET_KEY", raising=False)
    monkeypatch.delenv("MATE_DEMO", raising=False)
    key = Fernet.generate_key()
    (tmp_path / "secret.key").write_bytes(key)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE vehicles (id INTEGER PRIMARY KEY, vin TEXT, car_type TEXT);
            INSERT INTO vehicles VALUES (1,'SYNTHETIC_A','C10'),(2,'SYNTHETIC_B','T03'),(3,'HISTORICAL','B10');
            INSERT INTO settings VALUES ('setup_complete','1'),('active_vehicle_vin','SYNTHETIC_A');
        """)

    def setting(key, value):
        with sqlite3.connect(path) as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))

    def proof(user="fixture-a", expiry=None, token="fixture.e30.fixture"):
        saved = dict(username_hash=hashlib.sha256(user.encode()).hexdigest(), user_id=user, token=token,
                     key=base64.b64encode(b"1" * 32).decode(), device_id="1" * 32, cert="fixture-cert",
                     private_key="fixture-key", expires_at=time.time() + 300 if expiry is None else expiry)
        setting("api_v2_shared_session", "enc:v1:" + Fernet(key).encrypt(json.dumps(saved).encode()).decode())

    proof()
    fake = SimpleNamespace(vins=["SYNTHETIC_A", "SYNTHETIC_B"], calls=[], outage=False,
                           rejection=False, after_list=lambda: None)

    def send(_, request, *, client_cert):
        fake.calls.append(request.url.split("?", 1)[0].rsplit("/", 1)[-1])
        if fake.outage:
            raise OSError("private transport failure")
        if "vehicle/list" in request.url:
            fake.after_list()
            if fake.rejection:
                return SimpleNamespace(status=401, body=b"")
            payload = {"bindcars": [{"vin": v} for v in fake.vins], "sharedcars": []}
        else:
            data = request.body.decode()
            fake.calls[-1] = data
            payload = {"controls": []}
        return SimpleNamespace(status=200, body=json.dumps({"data": payload, "code": 0}).encode())

    monkeypatch.setattr(api_v2_bridge.UrllibTransport, "send", send)
    monkeypatch.setattr(api_v2_bridge, "certificate_usable", lambda *_: True)
    return SimpleNamespace(path=path, setting=setting, proof=proof, cloud=fake)


def test_verified_listing_scopes_rows_and_survives_an_ordinary_outage(tmp_path, native):
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles
    import db_reader

    vehicles = Vehicles(Store(tmp_path / "mcp"))
    first, source = vehicles.list()
    assert source == "cloud" and len(first) == 2
    assert {car["model"] for car in first} == {"C10", "T03"}
    assert all(car["vehicle_id"].startswith("v_") for car in first)
    car_b = next(car for car in first if car["model"] == "T03")
    native.cloud.outage = True
    second, source = Vehicles(Store(tmp_path / "mcp")).list()
    assert source == "cache" and second == first
    scoped = vehicles.with_local(car_b["vehicle_id"], lambda _: db_reader.get_setting(db_reader.ACTIVE_VEHICLE_SETTING))
    assert scoped == "SYNTHETIC_B" and db_reader.get_setting(db_reader.ACTIVE_VEHICLE_SETTING) == "SYNTHETIC_A"
    native.proof(expiry=time.time() - 10)
    assert vehicles.list() == (first, "cache")
    native.proof(expiry=0)
    from mate_mcp.results import ToolError

    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()


def test_native_schedule_read_uses_only_the_verified_explicit_vin(tmp_path, native):
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles
    from mate_mcp.results import ToolError
    import db_reader

    vehicles = Vehicles(Store(tmp_path / "mcp"))
    listed, _ = vehicles.list()
    car_b = next(car for car in listed if car["model"] == "T03")["vehicle_id"]
    native.cloud.calls.clear()
    native.cloud.after_list = lambda: native.setting("active_vehicle_vin", "SYNTHETIC_B")
    assert vehicles.read_climate_schedule(car_b) == []
    assert native.cloud.calls == ["list", "vin=SYNTHETIC_B&cmdId=171"]
    assert db_reader.get_setting(db_reader.ACTIVE_VEHICLE_SETTING) == "SYNTHETIC_B"
    native.cloud.vins = ["SYNTHETIC_A"]
    native.cloud.calls.clear()
    with pytest.raises(ToolError, match="not_found"):
        vehicles.read_climate_schedule(car_b)
    assert native.cloud.calls == ["list"]
    with pytest.raises(ToolError, match="not_found"):
        vehicles.with_local(car_b, lambda _: pytest.fail("removed car reached adapter"))
    native.cloud.vins.clear()
    assert vehicles.list() == ([], "cloud")


def test_logout_overlap_and_rejection_fail_closed_without_native_writes(tmp_path, native):
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles
    from mate_mcp.results import ToolError

    vehicles = Vehicles(Store(tmp_path / "mcp"))
    old, _ = vehicles.list()
    native.setting("leapmotor_user", "")
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    native.setting("leapmotor_user", "fixture-b")
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    native.proof(user="fixture-b")
    new, _ = vehicles.list()
    assert {c["vehicle_id"] for c in new}.isdisjoint({c["vehicle_id"] for c in old})
    before = native.path.read_bytes()
    native.cloud.rejection = True
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    assert native.path.read_bytes() == before
    native.cloud.rejection = False
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()


def test_read_only_bridge_reads_both_membership_buckets(native):
    from mate_mcp.native_proof import ReadOnlyBridge, current_proof

    assert ReadOnlyBridge(current_proof(), current_proof, lambda: None).membership() == {"SYNTHETIC_A", "SYNTHETIC_B"}


def test_binding_is_rechecked_after_provider_returns(tmp_path, native):
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles
    from mate_mcp.results import ToolError

    vehicles = Vehicles(Store(tmp_path / "mcp"))
    native.cloud.after_list = lambda: native.proof(expiry=0)
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
