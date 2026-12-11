import base64
import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet


@pytest.fixture
def native(tmp_path, monkeypatch):
    import api_v2_bridge
    import db_reader
    from leapmotor_cloud.transport import TransportError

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
                           rejection=False, after_list=lambda: None,
                           schedule_status=200, schedule_code=0, schedule={"controls": []})

    def send(_, request, *, client_cert):
        fake.calls.append(request.url.split("?", 1)[0].rsplit("/", 1)[-1])
        if fake.outage:
            raise TransportError("private transport failure")
        if "vehicle/list" in request.url:
            fake.after_list()
            if fake.rejection:
                return SimpleNamespace(status=401, body=b"")
            payload = {"bindcars": [{"vin": v} for v in fake.vins], "sharedcars": []}
        else:
            data = request.body.decode()
            fake.calls[-1] = data
            return SimpleNamespace(status=fake.schedule_status, body=json.dumps(
                {"data": fake.schedule, "code": fake.schedule_code}).encode())
        return SimpleNamespace(status=200, body=json.dumps({"data": payload, "code": 0}).encode())

    monkeypatch.setattr(api_v2_bridge.UrllibTransport, "send", send)
    monkeypatch.setattr(api_v2_bridge, "certificate_usable", lambda *_: True)
    return SimpleNamespace(path=path, setting=setting, proof=proof, cloud=fake)


def test_verified_listing_scopes_rows_and_survives_an_ordinary_outage(tmp_path, native):
    from mate_mcp.results import ToolError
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
    native.cloud.calls.clear()
    with pytest.raises(ToolError, match="integration_unavailable") as failure:
        vehicles.read_climate_schedule(car_b["vehicle_id"])
    assert failure.value.details == {"code": "integration_unavailable"}
    assert native.cloud.calls == ["list"]
    second, source = Vehicles(Store(tmp_path / "mcp")).list()
    assert source == "cache" and second == first
    scoped = vehicles.with_local(car_b["vehicle_id"], lambda _: db_reader.get_setting(db_reader.ACTIVE_VEHICLE_SETTING))
    assert scoped == "SYNTHETIC_B" and db_reader.get_setting(db_reader.ACTIVE_VEHICLE_SETTING) == "SYNTHETIC_A"
    native.proof(expiry=time.time() - 10)
    assert vehicles.list() == (first, "cache")
    native.proof(expiry=0)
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
    native.cloud.outage = True
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    native.cloud.outage = False
    new, _ = vehicles.list()
    assert {c["vehicle_id"] for c in new}.isdisjoint({c["vehicle_id"] for c in old})
    before = native.path.read_bytes()
    native.cloud.rejection = True
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    assert native.path.read_bytes() == before
    native.cloud.rejection = False
    native.cloud.outage = True
    native.cloud.calls.clear()
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    assert native.cloud.calls == []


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


def test_membership_only_refresh_never_enters_a_vin_read(tmp_path, native, monkeypatch):
    import command_client
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    session = command_client._session
    monkeypatch.setattr(session, "read_verified_vin", lambda *a, **k: pytest.fail("listing entered VIN read"))

    def assert_lock_held():
        assert session._lock.locked()

    native.cloud.after_list = assert_lock_held
    listed, source = Vehicles(Store(tmp_path / "mcp")).list()
    assert len(listed) == 2 and source == "cloud"
    assert native.cloud.calls == ["list"]


@pytest.mark.parametrize("target", [None, "SYNTHETIC_A", "v_" + "0" * 32, "other-account"])
def test_resolver_rejects_bad_target_before_adapter(tmp_path, native, target):
    from mate_mcp.results import ToolError
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    vehicles = Vehicles(Store(tmp_path / "mcp"))
    listed, _ = vehicles.list()
    native.cloud.vins = ["SYNTHETIC_A"]
    native.setting("leapmotor_user", "fixture-b")
    native.proof(user="fixture-b")
    assert len(vehicles.list()[0]) == 1
    if target == "other-account":
        target = next(row["vehicle_id"] for row in listed if row["model"] == "C10")
    native.cloud.calls.clear()
    expected = "not_found" if isinstance(target, str) and target.startswith("v_") else "invalid_argument"
    with pytest.raises(ToolError, match=expected):
        vehicles.with_local(target, lambda _: pytest.fail("invalid target reached adapter"))
    assert native.cloud.calls == []


@pytest.mark.parametrize("status,code,payload,expected", [
    (200, 0, {"controls": []}, None),
    (503, 0, {}, "integration_unavailable"),
    (200, 0, {"controls": "malformed"}, "integration_unavailable"),
    (200, 40, {}, "integration_unavailable"),
    (401, 0, {}, "not_ready"),
])
def test_strict_schedule_result_never_disturbs_browser_session(tmp_path, native, monkeypatch,
                                                               status, code, payload, expected):
    import command_client
    from mate_mcp.results import ToolError
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    vehicles = Vehicles(Store(tmp_path / "mcp"))
    listed, _ = vehicles.list()
    car_b = next(row["vehicle_id"] for row in listed if row["model"] == "T03")
    session = command_client._session
    browser_calls = []

    def browser_schedule(vin):
        browser_calls.append(vin)
        return []

    def connected():
        assert session._api is browser_api

    browser_api = SimpleNamespace(get_climate_schedule=browser_schedule)
    monkeypatch.setattr(session, "_api", browser_api)
    monkeypatch.setattr(session, "_connect", connected)
    monkeypatch.setattr(session, "_vehicles", [SimpleNamespace(vin=vin) for vin in native.cloud.vins])
    assert command_client.get_climate_schedule() == []

    native.cloud.calls.clear()
    native.cloud.schedule_status, native.cloud.schedule_code, native.cloud.schedule = status, code, payload
    if expected:
        with pytest.raises(ToolError, match=expected):
            vehicles.read_climate_schedule(car_b)
    else:
        assert vehicles.read_climate_schedule(car_b) == []
    assert native.cloud.calls == ["list", "vin=SYNTHETIC_B&cmdId=171"]
    assert command_client.get_climate_schedule() == []
    assert browser_calls == ["SYNTHETIC_A", "SYNTHETIC_A"]


def test_cached_membership_rows_and_date_share_one_snapshot(tmp_path, native, monkeypatch):
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    store = Store(tmp_path / "mcp")
    vehicles = Vehicles(store)
    listed, _ = vehicles.list()
    native.proof(expiry=time.time() - 10)
    connect = store.connect
    stamp = "2000-01-01T00:00:00+00:00"
    changed = False

    def refresh_at_read(sql):
        nonlocal changed
        if not changed and sql.lstrip().startswith("SELECT") and "vehicle_membership" in sql:
            with connect() as writer:
                writer.execute("UPDATE membership_refresh SET verified_at=?", (stamp,))
                writer.execute("DELETE FROM vehicle_membership WHERE vin='SYNTHETIC_B'")
            changed = True

    @contextmanager
    def interleaved_connection():
        with connect() as db:
            db.set_trace_callback(refresh_at_read)
            yield db

    monkeypatch.setattr(store, "connect", interleaved_connection)
    published, source = vehicles.list()
    assert changed and source == "cache"
    car_a = next(car for car in listed if car["model"] == "C10")
    assert published == [{**car_a, "membership_verified_at": stamp}]
