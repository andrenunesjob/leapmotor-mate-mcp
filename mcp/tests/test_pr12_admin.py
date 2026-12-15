"""Authenticated administration and embedded exports against disposable two-car history."""
import csv
import json
from io import StringIO
from types import SimpleNamespace
from xml.etree import ElementTree

import auth
import command_client
import db_reader as mate
import demo
import main
import pytest
import update_check
from starlette.applications import Starlette
from starlette.testclient import TestClient

from mate_mcp import operations
from mate_mcp.entry import ForkApp
from mate_mcp.tokens import create_token, revoke_token
from mate_mcp.tools import mate_export
from test_pr01_transport import _handshake, _post, _result
from test_pr03_trips import drives, history, native


@pytest.fixture
def api(drives, tmp_path, monkeypatch):
    db, direct = drives
    directory = tmp_path / "policy"
    app = ForkApp(Starlette(), directory)
    operations.boot(app.store)
    app.loader.path.write_text('enabled=true\ncontrol_enabled=true\nallowed_hosts=["mate.test"]\n')
    monkeypatch.delenv("MATE_AUTH_PASSWORD", raising=False)
    monkeypatch.setenv("DB_PATH", mate.DB_PATH)
    restarted = []
    monkeypatch.setattr(main, "_restart_container", lambda: restarted.append(True))
    with TestClient(app, base_url="http://mate.test") as client:
        sessions = {}

        def send(action, *, tool="mate_admin", scopes=("admin",), **kwargs):
            if scopes not in sessions:
                key, secret = create_token(app.store, "fixture", set(scopes))
                sessions[scopes] = key, _handshake(client, secret)
            return _post(client, sessions[scopes][1], "tools/call", id=2, params={
                "name": tool, "arguments": dict(action=action, **kwargs)})

        def call(action, **kw):
            return _result(send(action, **kw))["structuredContent"]

        def approve(action, **kw):
            pending = call(action, **kw)
            assert pending.get("outcome") == "confirmation_required", pending
            return call(action, confirmation_token=pending["confirmation_token"], **kw)

        def export(action, scopes=("read",), **kw):
            return _result(send(action, tool="mate_export", scopes=scopes, vehicle_id=direct.vehicle_id, **kw))

        yield SimpleNamespace(db=db, app=app, store=app.store, car=direct.vehicle_id, call=call, send=send,
                              approve=approve, export=export, sessions=sessions, restarted=restarted)


@pytest.mark.parametrize("kind", ["trips", "charges"])
def test_scoped_csv(api, kind):
    api.db.execute(f"UPDATE {kind} SET note='=private' WHERE id=1")
    api.db.commit()
    for scopes in (("read",), ("read", "location"), ("read", "record_text"), ("read", "location", "record_text")):
        result = api.export(kind + "_csv", scopes)
        assert not result["isError"], result
        file = result["content"][0]["resource"]
        assert file["mimeType"] == "text/csv" and file["uri"].startswith("mate-export:")
        assert "foreign" not in file["text"]
        rows = list(csv.DictReader(StringIO(file["text"])))
        assert ("note" in rows[0]) == ("record_text" in scopes)
        assert (("start_lat" if kind == "trips" else "latitude") in rows[0]) == ("location" in scopes)
        assert ("'=private" in file["text"]) == ("record_text" in scopes)
        assert result["structuredContent"]["size"] == len(file["text"].encode())
    empty = api.export(kind + "_csv", plain_text=True, date_from="2099-01-01")
    assert len(empty["content"][0]["text"].splitlines()) == 1
    plain = api.export(kind + "_csv", plain_text=True, date_from="2026-07-02", date_to="2026-07-04")
    assert plain["content"][0]["type"] == "text"
    assert "2026-07-05" not in plain["content"][0]["text"]


def test_gpx_foreign_and_size(api, monkeypatch):
    api.db.executemany("INSERT INTO trip_positions(trip_id,recorded_at,latitude,longitude) VALUES (?,?,?,3)",
                       [(i, "2026-07-02T09:00:00+00:00", i) for i in (1, 2, 5)])
    api.db.commit()
    scopes = ("read", "location")
    assert api.export("trip_gpx", trip_id=1)["structuredContent"]["code"] == "forbidden"
    assert api.export("trip_gpx", scopes, trip_id=5)["structuredContent"]["code"] == "not_found"
    result = api.export("trip_gpx", scopes, trip_id=1)
    gpx = ElementTree.fromstring(result["content"][0]["resource"]["text"])
    assert {float(p.attrib["lat"]) for p in gpx.findall(".//{*}trkpt")} == {1, 2}
    assert api.export("trips_csv", date_from="2026-02-31")["structuredContent"]["code"] == "invalid_argument"
    monkeypatch.setattr(mate_export, "MAX_BYTES", 64)
    assert api.export("trip_gpx", scopes, trip_id=1)["structuredContent"]["code"] == "invalid_argument"
    assert api.export("charges_csv")["structuredContent"]["code"] == "invalid_argument"
    revoke_token(api.store, api.sessions[scopes][0])
    assert api.send("trip_gpx", tool="mate_export", scopes=scopes, vehicle_id=api.car, trip_id=1).status_code == 401


def test_secrets_and_logout(api, monkeypatch):
    password = "synthetic-web-credential"
    first = api.call("set_web_password", password=password)
    assert first["preview"]["password"] == "value hidden" and password not in json.dumps(first)
    changed = api.call("set_web_password", password=password+"1", confirmation_token=first["confirmation_token"])
    assert changed["code"] == "conflict"
    assert api.approve("set_web_password", password=password)["outcome"] == "done"
    assert auth.check_password(password)
    assert api.approve("set_web_password", password=None)["outcome"] == "done"
    assert not auth.check_password(password)
    assert api.approve("set_pin", vehicle_id=api.car, pin="8947")["outcome"] == "done"
    assert mate.get_operate_pin("SYNTHETIC_A") == "8947"
    assert api.approve("logout")["outcome"] == "done"
    assert not mate.is_setup_complete() and not mate.get_operate_pin("SYNTHETIC_A")
    assert api.db.execute("SELECT count(*) FROM trips").fetchone()[0] == 5
    with api.store.connect() as db:
        data = "\n".join(r[0] for r in db.execute("SELECT summary FROM audit"))
    assert password not in data and "8947" not in data
    monkeypatch.setenv("MATE_AUTH_PASSWORD", "fixed")
    assert api.call("set_web_password", password=None)["code"] == "forbidden"


def test_link_and_demo(api, monkeypatch):
    calls = []

    def detect(user, password, pin):
        calls.append(True)
        return {"vehicles": [{"vin": "SYNTHETIC_A", "car_type": "C10"}]}

    monkeypatch.setattr(command_client, "detect_vehicle", detect)
    values = dict(user="tester@example.invalid", password="never-return-this", pin="6789")
    pending = api.call("account_link", **values)
    assert not calls and not any(v in json.dumps(pending) for v in values.values())
    result = api.call("account_link", confirmation_token=pending["confirmation_token"], **values)
    assert result.get("configured") == 1 and calls == [True], result
    assert mate.get_secret("leapmotor_pass") == values["password"]
    monkeypatch.setattr(demo, "is_demo", lambda: True)
    assert api.approve("logout")["demo"] and mate.is_setup_complete()
    assert api.approve("account_link", **values)["demo"] and calls == [True]
    assert api.call("backup")["demo"] and operations.backups(api.store) == []
    assert api.approve("factory_reset")["demo"] and not api.restarted


def test_diagnostics_is_passive_and_gated(api, monkeypatch):
    monkeypatch.setattr(update_check, "_maybe_refresh", lambda: pytest.fail("update lookup"))
    mate.set_setting("update_latest", "10.1.0")
    assert api.call("diagnostics", scopes=("read",))["code"] == "forbidden"
    result = _result(api.send("diagnostics", bundle=True))
    assert result["structuredContent"]["diagnostics"]["latest"] == "10.1.0"
    assert result["content"][-1]["resource"]["mimeType"] == "application/json"
    assert "fixture-a" not in json.dumps(result)
    assert api.call("charger_locator_backfill", vehicle_id=api.car)["code"] == "forbidden"


def test_server_backup_and_restore(api, tmp_path):
    saved = api.call("backup")["backup"]
    name = saved["name"]
    assert set(saved) == {"name", "size", "time"}
    assert api.call("list_backups")["backups"] == [saved]
    folder = operations.directory(api.store)
    path = folder / name
    assert path.read_bytes()[:2] == b"\x1f\x8b"
    (folder / "link.db").symlink_to(tmp_path / "history.db")
    for bad in ("link.db", "../history.db", "/tmp/bad.db"):
        assert "code" in api.call("restore", name=bad)
    first = api.call("restore", name=name)
    original = path.read_bytes()
    path.write_bytes(b"corrupt")
    assert api.call("restore", name=name, confirmation_token=first["confirmation_token"])["code"] == "conflict"
    failed = api.approve("restore", name=name)
    assert failed["status"] == "failed" and not api.restarted
    path.write_bytes(original)
    api.db.execute("DELETE FROM trips")
    api.db.commit()
    api.call("logout")
    result = api.approve("restore", name=name)
    assert result["restart"] and api.restarted == [True]
    assert api.db.execute("SELECT count(*) FROM trips").fetchone()[0] == 5
    key = result["operation_id"]
    assert api.call("operation_status", operation_id=key)["status"] == "pending"
    operations.boot(api.store)
    assert api.call("operation_status", operation_id=key)["status"] == "complete"
    with api.store.connect() as db:
        for table in ("pending_confirmations", "membership_refresh", "vehicle_membership"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM audit").fetchone()[0]


def test_retention_and_reset(api):
    folder = operations.directory(api.store)
    folder.mkdir()
    for n in range(10):
        (folder / f"old{n}.db").write_bytes(b"test")
    (folder / "unrelated.txt").write_text("keep")
    newest = api.call("backup")["backup"]
    listing = api.call("list_backups")["backups"]
    assert newest in listing and len(listing) == 10 and (folder / "unrelated.txt").exists()
    reset = api.approve("factory_reset")
    assert reset["restart"] and api.restarted == [True]
    operations.boot(api.store)
    key = reset["operation_id"]
    assert api.call("operation_status", operation_id=key)["status"] == "pending"
    mate.set_setting("factory_reset_pending", "0")
    assert api.call("operation_status", operation_id=key)["status"] == "complete"


def test_demo_switch_boot_mismatch(api, monkeypatch):
    assert api.call("demo_mode", enabled=True)["code"] == "invalid_argument"
    mate.set_setting("setup_complete", "0")
    flags = []
    monkeypatch.setattr(demo, "set_flag", flags.append)
    result = api.approve("demo_mode", enabled=True)
    assert flags == [True] and result["restart"]
    operations.boot(api.store)
    assert api.call("operation_status", operation_id=result["operation_id"])["status"] == "failed"


def test_research_vehicle_notes_and_encrypted_bundle(api, monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile

    import research
    from mate_mcp.vehicles import Vehicles

    monkeypatch.setenv("MATE_RESEARCH", "1")
    scopes = ("admin", "record_text")
    car = dict(scopes=scopes, vehicle_id=api.car)
    assert api.call("research_logbook", **car)["code"] == "forbidden"
    assert api.approve("research_consent", accepted=True)["outcome"] == "done"
    assert api.call("research_logbook", vehicle_id=api.car)["code"] == "forbidden"
    other = next(row["vehicle_id"] for row in Vehicles(api.store).list()[0] if row["vehicle_id"] != api.car)
    api.call("research_logbook", vehicle_id=other, scopes=scopes, note="unrelated")
    notes = api.call("research_logbook", note="selected", **car)
    assert [row["note"] for row in notes["entries"]] == ["selected"]

    def encrypt(data):
        log = ZipFile(BytesIO(data)).read("logbook.csv")
        assert b"selected" in log and b"unrelated" not in log
        return b"encrypted"

    monkeypatch.setattr(research, "encrypt_bundle", encrypt)
    monkeypatch.setattr(command_client, "get_fresh_signals", lambda: pytest.fail("live signals"))
    monkeypatch.setattr(command_client, "get_consumption_probe_raw", lambda: pytest.fail("live probe"))
    pending = api.call("research_bundle", **car)
    result = _result(api.send("research_bundle", confirmation_token=pending["confirmation_token"], **car))
    assert result["content"][-1]["resource"]["blob"] == "ZW5jcnlwdGVk"


def test_reconstruction_and_backfill(api, monkeypatch):
    import charger_locator
    monkeypatch.setattr(charger_locator, "backfill_urls_now", lambda: 3)
    assert api.approve("charger_locator_backfill", scopes=("admin", "location"), vehicle_id=api.car)["count"] == 3
    assert api.approve("missed_charges", vehicle_id=api.car)["count"] >= 0
