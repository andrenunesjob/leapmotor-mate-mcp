import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from mate_mcp.entry import ForkApp
from mate_mcp.tokens import create_token
from test_pr01_transport import _handshake, _post, _result
from test_pr03_trips import drives, history, native


@pytest.fixture
def wire(drives, tmp_path):
    db, direct = drives
    directory = tmp_path / 'policy'
    app = ForkApp(Starlette(), directory)
    (directory / 'config.toml').write_text('enabled=true\nallowed_hosts=["mate.test"]\n[limits]\nrequests_per_minute=500\n')
    sessions = {}
    with TestClient(app, base_url='http://mate.test') as client:
        def call(domain, action, *, expect='done', scopes=('edit',), **args):
            if scopes not in sessions:
                _, secret = create_token(app.store, 'writer', set(scopes))
                sessions[scopes] = _handshake(client, secret)
            params = {'name': 'mate_update_' + domain,
                      'arguments': {'vehicle_id': direct.vehicle_id, 'action': action, **args}}
            response = _result(_post(client, sessions[scopes], 'tools/call', params=params))
            data = response['structuredContent']
            assert data.get('code', data.get('outcome')) == expect, data
            assert 'private' not in json.dumps(response)
            if 'confirmation_token' in data:
                assert data['confirmation_token'] not in json.dumps(response['content'])
            return data

        def confirm(domain, action, **args):
            initial = call(domain, action, expect='confirmation_required', **args)
            return call(domain, action, confirmation_token=initial['confirmation_token'], **args)

        call.confirm = confirm
        call.store = app.store
        yield db, call


def test_patch_resolves_parent_and_honours_omission(wire):
    db, call = wire
    call('trips', 'metadata', trip_id=2, one_pedal=False, purpose='test', classification='business')
    call('trips', 'metadata', trip_id=1, purpose=None, drive_mode='eco')
    assert tuple(db.execute('SELECT note,one_pedal,purpose,classification,drive_mode FROM trips WHERE id=1').fetchone()) == (
        'private', 0, None, 'business', 'eco')
    for bad in ({}, {'purpose': 'x' * 201}, {'one_pedal': 0}, {'drive_mode': 'turbo'}):
        call('trips', 'metadata', trip_id=1, expect='invalid_argument', **bad)
    call('trips', 'metadata', trip_id=5, note=None, expect='not_found')
    call('trips', 'metadata', trip_id=1, note=None, scopes=('read',), expect='forbidden')
    db.execute('UPDATE trips SET merged_into_id=1 WHERE id=5')
    db.commit()
    call('trips', 'delete', trip_id=1, expect='not_found')
    call('trips', 'metadata', trip_id=2, note=None, expect='not_found')
    assert db.execute('SELECT note FROM trips WHERE id=1').fetchone()[0] == 'private'


def test_concurrent_patches_preserve_independent_fields(drives):
    import db_reader as mate

    def patch(data):
        with mate.vehicle_scope(1):
            assert mate.patch_trip_metadata(2, data)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(patch, [{'purpose': 'first'}, {'drive_mode': 'sport'}]))
    assert tuple(drives[0].execute('SELECT purpose,drive_mode FROM trips WHERE id=1').fetchone()) == ('first', 'sport')


def test_trip_merge_and_changed_delete(wire):
    db, call = wire
    call('trips', 'unmerge', trip_id=1)
    pair = dict(trip_id=1, other_id=2, gap_min=15)
    p = call('trips', 'merge_preview', **pair)
    token = call('trips', 'merge', expect='confirmation_required', **pair)
    assert p['preview'] == token['preview']
    assert db.execute('SELECT merged_into_id FROM trips WHERE id=2').fetchone()[0] is None
    call('trips', 'merge', confirmation_token=token['confirmation_token'], **pair)
    token = call('trips', 'delete', trip_id=1, expect='confirmation_required')
    db.execute("UPDATE trips SET purpose='changed' WHERE id=2")
    db.commit()
    changed = call('trips', 'delete', trip_id=1, confirmation_token=token['confirmation_token'], expect='conflict')
    assert db.execute('SELECT count(*) FROM trips').fetchone()[0] == 5
    call('trips', 'delete', trip_id=1, confirmation_token=changed['confirmation_token'])
    assert db.execute('SELECT count(*) FROM trips').fetchone()[0] == 3


def test_prices_manual_and_ownership(wire):
    db, call = wire
    manual = dict(started_at='2025-03-01T10:00:00Z', energy_kwh=5, cost=2, charge_type='AC')
    cid = call('charges', 'add_manual', **manual)['charge_id']
    call('charges', 'edit_manual', charge_id=cid, **{**manual, 'energy_kwh': 6})
    call('charges', 'metadata', charge_id=cid, note='synthetic')
    assert tuple(db.execute('SELECT vehicle_id,energy_added_kwh,note FROM charges WHERE id=?', (cid,)).fetchone()) == (
        1, 6, 'synthetic')
    call('charges', 'set_cost', charge_id=cid, cost=0)
    call('charges', 'set_gross_kwh', charge_id=cid, gross_kwh=8)
    call('charges', 'set_type', charge_id=cid, location_type='HOME')
    call('charges', 'set_free', charge_id=cid, free=True)
    call('charges', 'set_solar_kwh', charge_id=cid, solar_kwh=8, expect='invalid_argument')
    call('charges', 'set_cost', charge_id=5, cost=1, expect='not_found')
    call.confirm('charges', 'delete', charge_id=cid)
    assert db.execute('SELECT count(*) FROM charges WHERE id=?', (cid,)).fetchone()[0] == 0
    with call.store.connect() as audit:
        events = audit.execute("SELECT event FROM audit WHERE operation='update_charges.delete' ORDER BY id")
        assert [r[0] for r in events] == ['request', 'token_use', 'operation']
    db.execute('UPDATE charges SET merged_into_id=1 WHERE id=5')
    db.commit()
    call('charges', 'set_type', charge_id=1, location_type='HOME', expect='not_found')
    assert db.execute('SELECT cost FROM charges WHERE id=5').fetchone()[0] == 99


def test_charge_merge_and_unmerge(wire):
    db, call = wire
    call('charges', 'unmerge', charge_id=1)
    pair = dict(charge_id=1, other_id=2)
    call('charges', 'merge_preview', **pair)
    call.confirm('charges', 'merge', **pair)
    assert db.execute('SELECT merged_into_id FROM charges WHERE id=2').fetchone()[0] == 1


def test_csv_preview_rechecks_ambiguity_and_saved_values(wire):
    db, call = wire
    db.execute("INSERT INTO charges(id,vehicle_id,started_at,energy_added_kwh) VALUES(6,1,'2026-07-03T08:00:00+00:00',4)")
    db.commit()
    csv = """date,energy_kwh,cost,odometer_km
2026-07-03 08:00,4,0,123
2026-07-05 08:00,6,0,50
2026-07-05 08:00,6,0,51
2026-07-03 08:00,10,99,777
2026-07-03 08:17,5,1,
2025-01-03,4,2,47
oops,2,2,3
"""
    before = list(db.iterdump())
    dry = call('charges', 'import_csv', csv=csv, dry_run=True)
    initial = call('charges', 'import_csv', csv=csv, expect='confirmation_required')
    assert list(db.iterdump()) == before
    assert dry['preview'] == initial['preview'] == {'add': 1, 'update_odometer': 1, 'unchanged': 1, 'rejected': 4}
    db.execute("UPDATE charges SET charge_type='DC', cost=19 WHERE id=1")
    db.commit()
    changed = call('charges', 'import_csv', csv=csv, confirmation_token=initial['confirmation_token'], expect='conflict')
    assert db.execute('SELECT count(*) FROM charges').fetchone()[0] == 6
    call('charges', 'import_csv', csv=csv, confirmation_token=changed['confirmation_token'])
    assert db.execute('SELECT count(*) FROM charges').fetchone()[0] == 7
    assert tuple(db.execute('SELECT cost,charge_type,start_soc,odometer_km FROM charges WHERE id=1').fetchone()) == (
        19, 'DC', 10, 777)
    assert db.execute('SELECT odometer_km FROM charges WHERE id=4').fetchone()[0] is None


def test_fuel_transaction_and_tombstones(wire):
    import db_reader as mate
    db, call = wire
    call('fuel', 'delete', purchase_id=1, expect='unsupported_capability')
    db.execute("UPDATE settings SET value='1' WHERE key='is_reev_synthetic_a'")
    mate._ensure_fuel_detected(db)
    mate._ensure_fuel_purchases(db)
    db.executescript("""
        INSERT INTO fuel_detected(id,vehicle_id,ts,ts_from,liters,fuel_before_pct) VALUES
        (1,1,'2025-02-01','2025-01-31',12,20),(2,2,'2025-02-02','2025-02-01',9,21),
        (3,1,'2025-03-03','2025-03-02',8,22);
        CREATE TRIGGER fail_detected BEFORE DELETE ON fuel_detected BEGIN SELECT RAISE(ABORT,'injected'); END;
    """)
    call('fuel', 'confirm_detected', detection_id=2, price_per_l=1, expect='not_found')
    with pytest.raises(sqlite3.IntegrityError):
        mate.confirm_fuel_detected(1, price_per_l=2)
    assert db.execute('SELECT count(*) FROM fuel_purchases').fetchone()[0] == 0
    assert db.execute('SELECT count(*) FROM fuel_detected').fetchone()[0] == 3
    db.execute('DROP TRIGGER fail_detected')
    db.commit()
    pid = call('fuel', 'confirm_detected', detection_id=1, price_per_l=2)['purchase_id']
    assert tuple(db.execute('SELECT vehicle_id,fuel_before_pct,total_cost FROM fuel_purchases').fetchone()) == (1, 20, 24)
    call('fuel', 'edit', purchase_id=pid, liters=13)
    call('fuel', 'dismiss_detected', detection_id=3)
    assert db.execute('SELECT status FROM fuel_detected WHERE id=3').fetchone()[0] == 'dismissed'
    call.confirm('fuel', 'delete', purchase_id=pid)
    call('fuel', 'add', liters=12, price_per_l=1.5, ts='2025-02-01T12:00:00Z')


def test_maintenance_grouped_visit(wire):
    db, call = wire
    services = ['tire_rotation', 'brake_fluid_replace']
    day = '2025-01-01'
    call('maintenance', 'log', service_type=services[0], date=day, km=11)
    call('maintenance', 'unlog', service_type=services[0])
    call('maintenance', 'set_baseline', date=day, km=55)
    call('maintenance', 'set_tyre_prior_km', winter=22, summer=33)
    call('maintenance', 'add_event', date=day, kind='other', km=10)
    visit = call('maintenance', 'add_visit', service_types=services, date=day, km=33)
    assert db.execute('SELECT count(*) FROM maintenance_logs WHERE vehicle_id=1').fetchone()[0] == 4
    call.confirm('maintenance', 'delete_event', event_id=visit['event_id'])
    assert db.execute('SELECT count(*) FROM maintenance_logs').fetchone()[0] == 1


@pytest.mark.parametrize(('domain','action','fields'), [
    ('trips', 'calc_elevation', {'trip_id': 3}), ('trips', 'lookup_places', {'trip_id': 3}),
    ('charges', 'lookup_address', {'charge_id': 1}), ('charges', 'relocate', {'charge_id': 1}),
    ('charges', 'set_station_name', {'charge_id': 1, 'name': 'test'}),
    ('charges', 'set_place', {'charge_id': 1, 'place_id': None}),
    ('fuel', 'auto_note', {'purchase_id': 1}),
])
def test_location_gate(wire, domain, action, fields):
    wire[1](domain, action, **fields, expect='forbidden')


def test_scoped_lookup_never_waits_for_geocoder_with_writer_held(wire, monkeypatch):
    import db_reader as mate
    import geocode
    import place_lookup
    from fakes.providers import Geography

    db, call = wire
    db.execute('UPDATE trips SET start_lat=2, start_lon=3 WHERE id=3')
    db.commit()
    geo = Geography(places={(2, 3): {'road': 'Example'}})
    monkeypatch.setattr(geocode, 'reverse_place', geo.reverse_place)
    native_lookup = place_lookup.look_up_now

    def lookup(points):
        with sqlite3.connect(mate.DB_PATH, timeout=0) as writer:
            writer.execute('BEGIN IMMEDIATE')
        return native_lookup(points)

    monkeypatch.setattr(place_lookup, 'look_up_now', lookup)
    call('trips', 'lookup_places', scopes=('edit', 'location'), trip_id=3)
    call('charges', 'lookup_address', scopes=('edit', 'location'), charge_id=1)
    assert geo.lookups == [('reverse_place', 2, 3)]
    assert db.execute('SELECT status FROM addresses').fetchone()[0] == 'found'


def test_energy_is_applied_and_reverted_for_one_trip(wire):
    db, call = wire
    db.execute('UPDATE trips SET ec_stable=1,ec_kwh=3 WHERE id IN (3,4,5)')
    db.commit()
    call('trips', 'use_official_energy', trip_id=3)
    assert [r[0] for r in db.execute('SELECT efficiency_soc FROM trips WHERE id>=3 ORDER BY id')] == [20, None, None]
    call('trips', 'revert_official_energy', trip_id=3)
    assert db.execute('SELECT ec_kwh FROM trips WHERE id=3').fetchone()[0] is None
    call('trips', 'use_official_energy', trip_id=3, expect='not_ready')


def test_charge_labels_times_and_locations(wire):
    db, call = wire
    target = dict(scopes=('edit', 'location'), charge_id=3)
    db.execute('UPDATE charges SET reconstructed=1 WHERE id=3')
    db.commit()
    call('charges', 'fix_times', charge_id=3, started_at='2026-07-03T08:01:00Z', ended_at='2026-07-03T08:09:00Z')
    call('charges', 'relocate_confirm', name='Location', **target)
    call('charges', 'relocate_cancel', **target)
    assert db.execute('SELECT location_name FROM charges WHERE id=3').fetchone()[0] == 'Location'
    call('charges', 'set_station_name', name='Revised', **target)
    assert db.execute('SELECT location_name FROM charges WHERE id=3').fetchone()[0] == 'Revised'
    call('charges', 'set_place', place_id=None, **target)
    call('charges', 'relocate', expect='not_ready', **target)


def test_large_csv_dry_run_and_unknown_fields(wire):
    db, call = wire
    sample = 'date,energy_kwh\n2025-01-03,4\n'
    csv = sample + '\n' * (1_000_000 - len(sample))
    assert call('charges', 'import_csv', csv=csv, dry_run=True)['preview']['add'] == 1
    assert db.execute('SELECT count(*) FROM charges').fetchone()[0] == 5
    call('charges', 'import_csv', csv=sample, dry_run=True, arbitrary=True, expect='invalid_argument')


def test_all_42_actions_require_edit(wire):
    from mate_mcp.catalog import CATALOG

    count = 0
    for domain in ("trips", "charges", "fuel", "maintenance"):
        for action in CATALOG["mate_update_" + domain].actions:
            wire[1](domain, action, scopes=("read",), expect="forbidden")
            count += 1
    assert count == 42


def test_csv_rechecks_every_merged_member_before_filling_odometer(wire):
    db, call = wire
    csv = 'date,energy_kwh,cost,odometer_km\n2026-07-03 08:00,10,99,777\n'
    initial = call('charges', 'import_csv', csv=csv, expect='confirmation_required')
    assert initial['preview']['update_odometer'] == 1
    db.execute('UPDATE charges SET merged_into_id=1 WHERE id=5')
    db.commit()
    call('charges', 'import_csv', csv=csv, confirmation_token=initial['confirmation_token'], expect='not_found')
    call('charges', 'import_csv', csv=csv, dry_run=True, expect='not_found')
    assert db.execute('SELECT odometer_km FROM charges WHERE id=1').fetchone()[0] != 777
