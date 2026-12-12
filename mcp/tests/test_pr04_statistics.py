import json
import sqlite3

from starlette.applications import Starlette
from starlette.testclient import TestClient

from mate_mcp.entry import ForkApp
from mate_mcp.tokens import create_token
from mate_mcp.vehicles import Vehicles
from test_pr01_targeting import native
from test_pr01_transport import _handshake, _post, _result


def test_stored_statistics(native, tmp_path, monkeypatch):
    import db
    import db_reader

    path = tmp_path / "stats.db"
    conn = db.Database(str(path))._conn
    with sqlite3.connect(native.path) as source:
        for table, columns in (("settings", "key,value"), ("vehicles", "id,vin,car_type")):
            marks = ",".join("?" for _ in columns.split(","))
            conn.executemany(f"INSERT OR REPLACE INTO {table}({columns}) VALUES ({marks})",
                             source.execute(f"SELECT {columns} FROM {table}"))
    conn.executescript("""
        INSERT OR REPLACE INTO settings VALUES ('timezone','Europe/Lisbon');
        INSERT INTO positions(vehicle_id,recorded_at,soc,outside_temp)
          VALUES (2,'2025-03-30T12:15:00+00:00',60,15);
        INSERT INTO events(vehicle_id,kind,at,state,latitude,longitude) VALUES
          (2,'climate','2025-03-31T23:15:00+00:00',1,41,20),
          (2,'unlocked','2025-03-31T23:15:00+00:00',1,41,20),
          (1,'trunk','2025-03-31T23:15:00+00:00',1,41,20);
        INSERT INTO charges(vehicle_id,started_at,ended_at,energy_added_kwh,cost) VALUES
          (2,'2025-03-29T22:00:00+00:00','2025-03-29T23:00:00+00:00',5,0);
        INSERT INTO trips(vehicle_id,started_at,ended_at,distance_km) VALUES
          (2,'2025-03-31T23:15:00+00:00','2025-03-31T23:35:00+00:00',12),
          (1,'2025-03-31T23:15:00+00:00','2025-03-31T23:35:00+00:00',999);
        INSERT INTO energy_counter_snapshots(vin,taken_at,total_energy_kwh,ec_driving_kwh,ec_status) VALUES
          ('SYNTHETIC_B','2025-03-30T00:00:00+00:00',10,NULL,'first'),
          ('SYNTHETIC_B','2025-03-30T03:00:00+00:00',10,0,'empty'),
          ('SYNTHETIC_A','2025-03-30T04:00:00+00:00',999,999,'ok'),
          ('SYNTHETIC_B','2025-03-30T05:00:00+00:00',11,NULL,'miss');
    """)
    monkeypatch.setattr(db_reader, "DB_PATH", str(path))
    app = ForkApp(Starlette(), tmp_path / "policy")
    app.loader.path.parent.mkdir()
    app.loader.path.write_text('enabled=true\nallowed_hosts=["mate.test"]\n')
    native.seed(app.store)
    car = next(c["vehicle_id"] for c in Vehicles(app.store).list()[0] if c["model"] == "T03")
    conn.execute("INSERT OR REPLACE INTO settings VALUES ('is_reev_synthetic_b','1')")
    db_reader._ensure_fuel_purchases(conn)
    db_reader._ensure_fuel_detected(conn)
    conn.executescript("""
        INSERT INTO fuel_purchases(vehicle_id,ts,liters,price_per_l,total_cost,note) VALUES
          (2,'2025-03-31T23:15:00+00:00',5,0,0,'hidden'),
          (2,'2025-03-31T23:15:00+00:00',7,0,NULL,'hidden'),
          (1,'2025-03-31T23:15:00+00:00',100,0,NULL,'foreign');
        INSERT INTO fuel_detected(vehicle_id,ts,ts_from,liters,fuel_after_pct)
          VALUES (2,'2025-03-31T23:15:00+00:00','2025-03-31T22:15:00+00:00',10,100);
    """)
    before = list(conn.iterdump())
    with TestClient(app, base_url="http://mate.test") as client:
        session = _handshake(client, create_token(app.store, "tester", {"read"})[1])

        def call(view, fuel=False, **extra):
            name = "mate_get_fuel" if fuel else "mate_get_report" if view in ("month", "driving") else "mate_get_statistics"
            if view == "search":
                name = "mate_get_events"
            if view in ("due", "history", "tyres"):
                name = "mate_get_maintenance"
            result = _result(_post(client, session, "tools/call", params={
                "name": name, "arguments": {"vehicle_id": car, "view": view, **extra}}))
            assert "SYNTHETIC" not in json.dumps(result)
            return result["structuredContent"]

        period = dict(start="2025-04-01", end="2025-04-02")
        groups = call("search", **period)["data"]["groups"]
        assert len(groups) == 3
        pair = next(g for g in groups if g["source"] == "signal")
        assert len(pair["observations"]) == 2 and "latitude" not in str(pair)
        assert all(o.get("in_progress") is None for o in pair["observations"])
        label = pair["observations"][0]["label"]
        assert call("search", q=label, **period)["data"]["groups"][0]["source"] == "signal"
        assert call("search", q="41", **period)["data"]["groups"] == []
        part = call("search", limit=1, **period)["data"]
        assert call("search", before=part["next_before"], **period)["data"]["groups"] == groups[1:]
        assert call("history")["data"]["items"] == []
        assert call("tyres")["code"] == "not_ready"
        assert call("due")["outcome"] == "done"
        assert call("summary", fuel=True)["outcome"] == "done"
        first = call("purchases", fuel=True, limit=1)["data"]
        assert "hidden" not in str(first) and first["items"][0]["liters"] == 7
        last = call("purchases", fuel=True, **first["next"])["data"]
        assert last["next"] is None and last["items"][0]["liters"] == 5
        assert call("detected", fuel=True)["data"]["items"][0]["capped"]
        totals = call("calendar", fuel=True, month="2025-04")["data"]["total"]
        assert totals == {"count": 2, "liters": 12, "cost": 0, "has_cost": True}
        assert call("summary")["data"]["total_km"] == 12
        assert call("monthly")["data"]["months"][0]["month"] == "2025-04"
        assert call("month", month="2025-04")["data"]["totals"]["total_km"] == 12
        assert call("month", month="2025-02")["data"] == {"has_data": False, "month": "2025-02"}
        assert call("consumption")["outcome"] == "done"
        dates = dict(start="2025-03-30", end="2025-03-31")
        chart = call("chart", **dates)["data"]
        assert chart["hi"] - chart["lo"] == 23 * 3600
        chart = call("chart", series=["outside_temp", "speed"], strips=["ready"], **dates)["data"]
        assert chart["unavailable"] == ["speed"] and "outside_temp" in chart["lines"]
        assert call("chart", series=["wallbox"], **dates)["code"] == "invalid_argument"
        assert call("summary", fold=True)["code"] == "invalid_argument"
        assert call("cumulative")["data"]["total_energy_kwh"] == 11
        assert call("energy")["data"]["windows"][0]["status"] == "miss"
        for view, options in [("since_charge", {}), ("period", dates)]:
            gap, empty = call(view, **options)["data"]["windows"]
            assert gap["ec_driving_kwh"] is None and empty["ec_driving_kwh"] == 0
            assert gap["start"] == empty["end"]
        assert call("period", start="2025-04-01", end="2025-04-02")["code"] == "not_ready"
        assert call("period")["code"] == "invalid_argument"
        for view in ("rank", "plugin_consumption", "driving"):
            assert call(view)["code"] == "unsupported_capability"
        for view in ("month", "energy"):
            assert call(view, refresh=True)["code"] == "invalid_argument"
        assert list(conn.iterdump()) == before
        for key, value in (("seasons_enabled", "1"), ("winter_on", "11-01"), ("summer_on", "04-01")):
            conn.execute("INSERT INTO settings VALUES (?,?)", (f"tyre_{key}_synthetic_b", value))
        conn.commit()
        before = list(conn.iterdump())
        assert call("tyres")["data"]["current"] in ("summer", "winter")
    assert list(conn.iterdump()) == before
    assert not native.cloud.calls
    conn.close()
