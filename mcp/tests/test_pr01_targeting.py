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
    fake = SimpleNamespace(vins=["SYNTHETIC_A", "SYNTHETIC_B"], calls=[])

    def send(_, request, *, client_cert):
        fake.calls.append(request.method)
        pytest.fail("passive MCP read attempted cloud access")

    def seed(store):
        from datetime import datetime, timezone
        from mate_mcp.native_proof import current_proof
        from mate_mcp.membership import replace_members
        replace_members(store, current_proof().binding, fake.vins, datetime.now(timezone.utc).isoformat())

    monkeypatch.setattr(api_v2_bridge.UrllibTransport, "send", send)
    return SimpleNamespace(path=path, setting=setting, proof=proof, cloud=fake, seed=seed)


def test_cold_warm_expired_and_invalidated_proof(tmp_path, native):
    import db_reader
    from mate_mcp.results import ToolError
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    vehicles = Vehicles(Store(tmp_path / "mcp"))
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    native.seed(vehicles.store)
    first, source = vehicles.list()
    assert source == "cache" and {r["model"] for r in first} == {"C10", "T03"}
    car = next(r["vehicle_id"] for r in first if r["model"] == "T03")
    current = lambda: db_reader.get_setting(db_reader.ACTIVE_VEHICLE_SETTING)
    assert vehicles.with_local(car, lambda _: current()) == "SYNTHETIC_B"
    assert current() == "SYNTHETIC_A"
    native.proof(expiry=time.time() - 10)
    assert vehicles.list() == (first, "cache")
    native.proof(expiry=0)
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    assert not native.cloud.calls


def test_binding_rejection_logout_and_reset(tmp_path, native):
    from mate_mcp.results import ToolError
    from mate_mcp.native_proof import current_proof
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    vehicles = Vehicles(Store(tmp_path / "mcp"))
    native.seed(vehicles.store)
    car = vehicles.list()[0][0]["vehicle_id"]
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.with_local(car, lambda _: native.setting("leapmotor_user", ""))
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    native.setting("leapmotor_user", "fixture-b")
    native.proof(user="fixture-b")
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    native.seed(vehicles.store)
    assert car not in [r["vehicle_id"] for r in vehicles.list()[0]]
    proof = current_proof()
    with vehicles.store.connect() as db:
        db.execute("INSERT INTO rejected_proofs VALUES (?,?)", (proof.binding, proof.proof_id))
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    native.proof(user="fixture-b", token="other")
    native.setting("factory_reset_pending", "1")
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()


def test_native_successful_wire_only_and_removal(tmp_path, native, monkeypatch):
    import api_v2_bridge as bridge
    from mate_mcp.results import ToolError
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    monkeypatch.setenv("MATE_MCP_DIR", str(tmp_path / "mcp"))
    monkeypatch.setattr(bridge, "vehicle_list_observer", None)
    vehicles = Vehicles(Store(tmp_path / "mcp"))
    client = object.__new__(bridge.NewAPIClient)
    client.username = client.user_id = "fixture-a"
    client.language, client.device_id = "en-US", "1" * 32
    client.token, client._new_key = "synthetic", b"1" * 32
    client.account_cert_file = client.account_key_file = "fixture"
    client._audit = lambda *args: None
    calls = []

    def native_list(data, code=0):
        def send(request, **kwargs):
            calls.append(request.method)
            return SimpleNamespace(status=200, body=json.dumps({"code": code, "data": data}).encode())
        client._transport = SimpleNamespace(send=send)
        client._wire(bridge.GLOBAL_ORIGIN, "/app/app-global-service/v1/vehicle/list", {}, method="GET")

    full = {"bindcars": [{"vin": "SYNTHETIC_A"}], "sharedcars": [{"vin": "SYNTHETIC_B"}]}
    native_list(full)
    with pytest.raises(ToolError, match="not_ready"):
        vehicles.list()
    from mate_mcp.membership import register_observer
    register_observer()
    native_list(full)
    rows, _ = vehicles.list()
    assert len(rows) == 2 and calls == ["GET", "GET"]
    for bad in ({}, {"bindcars": []}, {**full, "sharedcars": None},
                {**full, "sharedcars": [{}]}, {**full, "bindcars": [{"vin": " "}]}):
        native_list(bad)
        assert vehicles.list()[0] == rows
    with pytest.raises(bridge.LeapmotorApiError):
        native_list({"bindcars": [], "sharedcars": []}, code=40)
    assert vehicles.list()[0] == rows
    native_list({**full, "sharedcars": []})
    assert len(vehicles.list()[0]) == 1
    removed = next(r["vehicle_id"] for r in rows if r["model"] == "T03")
    with pytest.raises(ToolError, match="not_found"):
        vehicles.with_local(removed, lambda _: pytest.fail("removed vehicle"))
    native_list({"bindcars": [], "sharedcars": []})
    assert vehicles.list() == ([], "cache")
    native_list(full)
    def storage_failure(*args):
        raise OSError("fixture")

    monkeypatch.setattr(bridge, "vehicle_list_observer", storage_failure)
    native_list({"bindcars": [], "sharedcars": []})
    assert [r["vehicle_id"] for r in vehicles.list()[0]] == [r["vehicle_id"] for r in rows]


@pytest.mark.parametrize("target", [None, "SYNTHETIC_A", "v_" + "0" * 32, "other-account"])
def test_resolver_rejects_bad_target_before_adapter(tmp_path, native, target):
    from mate_mcp.results import ToolError
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    vehicles = Vehicles(Store(tmp_path / "mcp"))
    native.seed(vehicles.store)
    listed, _ = vehicles.list()
    native.cloud.vins = ["SYNTHETIC_A"]
    native.setting("leapmotor_user", "fixture-b")
    native.proof(user="fixture-b")
    native.seed(vehicles.store)
    assert len(vehicles.list()[0]) == 1
    if target == "other-account":
        target = next(row["vehicle_id"] for row in listed if row["model"] == "C10")
    native.cloud.calls.clear()
    expected = "not_found" if isinstance(target, str) and target.startswith("v_") else "invalid_argument"
    with pytest.raises(ToolError, match=expected):
        vehicles.with_local(target, lambda _: pytest.fail("invalid target reached adapter"))
    assert native.cloud.calls == []


def test_cached_membership_rows_and_date_share_one_snapshot(tmp_path, native, monkeypatch):
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    store = Store(tmp_path / "mcp")
    vehicles = Vehicles(store)
    native.seed(vehicles.store)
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


def test_delayed_snapshot_cannot_restore_removed_car(tmp_path):
    from mate_mcp.membership import replace_members
    from mate_mcp.store import Store
    from mate_mcp.vehicles import Vehicles

    store = Store(tmp_path / "mcp")
    newer = "2026-01-02T00:00:00.000000+00:00"
    replace_members(store, "fixture", [], newer)
    replace_members(store, "fixture", ["REMOVED"], "2026-01-01T00:00:00.000000+00:00")
    assert Vehicles(store)._members("fixture") == (newer, {})
