import json
import sqlite3
import time
from datetime import datetime, timezone

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from mate_mcp.entry import ForkApp
from mate_mcp.tokens import create_token
from mate_mcp.vehicles import Vehicles
from test_pr01_targeting import native
from test_pr01_transport import _handshake, _post, _result


@pytest.fixture
def reads(native, tmp_path, monkeypatch):
    import db
    import db_reader

    path = tmp_path / "cars.db"
    conn = db.Database(str(path))._conn
    with sqlite3.connect(native.path) as source:
        for table in ("settings", "vehicles"):
            cols = "key,value" if table == "settings" else "id,vin,car_type"
            conn.executemany(f"INSERT OR REPLACE INTO {table}({cols}) VALUES ({','.join('?' for _ in cols.split(','))})",
                             source.execute(f"SELECT {cols} FROM {table}"))
    now = datetime.now(timezone.utc).isoformat()
    conn.executemany("INSERT INTO positions(vehicle_id, recorded_at, soc, latitude, longitude, frame_ts) "
                     "VALUES (?,?,?,?,?,?)", [(i, now, soc, 20, 30, int((time.time()-7200)*1000))
                                               for i, soc in [(1, 0), (2, 91)]])
    conn.execute("INSERT INTO poll_log(at,vehicle_id,kind,outcome,frame_age_s) VALUES (?,2,'poll','answer',0)", (now,))
    conn.execute("INSERT OR REPLACE INTO settings VALUES ('is_reev_synthetic_b','1')")
    conn.execute("INSERT OR REPLACE INTO settings VALUES ('active_vehicle_vin','SYNTHETIC_B')")
    conn.commit()
    monkeypatch.setattr(db_reader, "DB_PATH", str(path))
    app = ForkApp(Starlette(), tmp_path / "policy")
    app.loader.path.parent.mkdir()
    app.loader.path.write_text('enabled=true\nallowed_hosts=["mate.test"]\n')
    native.seed(app.store)
    rows, _ = Vehicles(app.store).list()
    ids = {car["model"]: car["vehicle_id"] for car in rows}
    native.cloud.calls.clear()
    with TestClient(app, base_url="http://mate.test") as client:
        sessions = {}
        def call(name, view, model="C10", location=False, **args):
            if location not in sessions:
                scopes = {"read", "location"} if location else {"read"}
                sessions[location] = _handshake(client, create_token(app.store, "tester", scopes)[1])
            response = _result(_post(client, sessions[location], "tools/call", params={
                "name": "mate_get_" + name, "arguments": {"view": view, "vehicle_id": ids[model], **args}}))
            assert "SYNTHETIC" not in json.dumps(response)
            return response
        yield call, conn
    conn.close()


def test_stored_views_are_scoped(reads, native):
    call, conn = reads
    for name, views in [("overview", "status live_trip live_charge tyres v2l polling link"),
                        ("vehicle", "info pack tyre_history capabilities"),
                        ("battery", "health parked_drain full_charges")]:
        for view in views.split():
            data = call(name, view)["structuredContent"]
            assert data.get("outcome") == "done", (name, view, data)
            assert data["frame_age_s"] >= 7200
    status = call("overview", "status")["structuredContent"]["data"]
    assert status["soc"] == 0 and "latitude" not in status
    assert call("overview", "status", location=True)["structuredContent"]["data"]["latitude"] == 20
    assert call("overview", "status", "T03")["structuredContent"]["data"]["soc"] == 91
    assert call("vehicle", "info", "T03")["structuredContent"]["data"]["reev"]
    assert not call("vehicle", "info")["structuredContent"]["data"]["reev"]
    assert call("vehicle", "info", days=30)["structuredContent"]["code"] == "invalid_argument"
    for car, expected in (("T03", 1), ("C10", 0)):
        polls = call("overview", "polling", car)["structuredContent"]["data"]
        assert sum(d["current"] for d in polls["days"]) == expected
    assert not native.cloud.calls
    assert conn.execute("SELECT value FROM settings WHERE key='active_vehicle_vin'").fetchone()[0] == "SYNTHETIC_B"


def test_stored_signals_and_unavailable_picture(reads, native):
    call, conn = reads
    signals = call("vehicle", "fresh_signals", "T03")["structuredContent"]
    assert signals["source"] == "cache" and signals["frame_age_s"] >= 7200
    assert signals["data"]["soc"] == 91 and signals["data"]["observed_at"]
    assert call("vehicle", "picture", "T03")["structuredContent"]["code"] == "unsupported_capability"
    conn.execute("DELETE FROM positions WHERE vehicle_id=2")
    conn.commit()
    assert call("vehicle", "fresh_signals", "T03")["structuredContent"]["code"] == "not_ready"
    assert not native.cloud.calls


def test_link_status_and_failures_are_separate(reads):
    call, conn = reads

    def state(model="C10"):
        response = call("overview", "link", model)
        assert "private" not in json.dumps(response)
        return response["structuredContent"]["data"]["state"]

    assert state() == "not_polling"
    conn.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", [
        ("last_loop_ts", str(time.time())),
        ("poll_link_synthetic_b", json.dumps({"state": "failed", "reason": "private"})),
    ])
    conn.commit()
    assert state() == "no_new_data"
    assert state("T03") == "fetch_failed"
    conn.execute("INSERT OR REPLACE INTO settings VALUES ('poll_link', ?)",
                 (json.dumps({"state": "refused", "reason": "private"}),))
    conn.commit()
    assert state() == state("T03") == "login_refused"
