import json
import sqlite3
from contextlib import contextmanager
from functools import partial

import pytest
from test_pr03_trips import drives, history, native

from mate_mcp.results import ToolError
from mate_mcp.tools import mate_get_charges as charges, mate_get_prices as prices, mate_get_trips as trips


@pytest.mark.parametrize('limited', [True, False])
def test_binding_recheck_after_cleanup_discards_data_and_errors(drives, monkeypatch, limited):
    import db_reader as mate
    db, call = drives
    original = mate.history_snapshot
    held = []

    @contextmanager
    def lose_binding(budget):
        try:
            with original(budget) as conn:
                held.append(conn)
                if limited:
                    budget.groups = 1
                yield conn
        finally:
            assert not hasattr(mate._read_connections, 'snapshot')
            with pytest.raises(sqlite3.ProgrammingError, match='closed'):
                held[0].execute('SELECT 1')
            db.execute("UPDATE vehicles SET vin='REPLACED' WHERE id=1")
            db.commit()

    monkeypatch.setattr(mate, 'history_snapshot', lose_binding)
    handles = list(charges._handles)
    with pytest.raises(ToolError, match='not_found'):
        call(charges, 'list', limit=1)
    assert held and list(charges._handles) == handles


@pytest.mark.parametrize('tool', [trips, charges])
@pytest.mark.parametrize('ceiling', [{'steps': 100}, {'groups': 1}, {'visits': 12}])
def test_sticky_budget_failure_then_clean_reuse(drives, monkeypatch, tool, ceiling):
    db, call = drives
    args = dict(year=2026, month=7, day=2, to_day=5, limit=1)
    before = list(db.iterdump())
    with monkeypatch.context() as m:
        m.setattr(prices, 'Budget', partial(prices.Budget, **ceiling))
        with pytest.raises(ToolError, match='invalid_argument') as error:
            call(tool, 'calendar', **args)
        assert set(error.value.details) == {'code', 'message'}
    assert call(tool, 'calendar', **args)['totals']['count'] == 3
    assert before == list(db.iterdump())


def test_swallowed_interrupt_cannot_return_a_fallback(drives, monkeypatch):
    import db_reader as mate
    _, call = drives

    def expensive_setting():
        try:
            mate._get().execute('''WITH RECURSIVE n(i) AS (VALUES(0) UNION ALL
                SELECT i+1 FROM n WHERE i<200000) SELECT sum(i) FROM n''').fetchone()
        except sqlite3.OperationalError:
            return 'UTC'
        pytest.fail('SQL work escaped the VM budget')

    with monkeypatch.context() as m:
        m.setattr(mate, 'display_tz_name', expensive_setting)
        with pytest.raises(ToolError, match='invalid_argument'):
            call(prices, 'config')
    assert call(prices, 'config')['timezone'] == 'UTC'


def test_calendar_and_undated_boundaries(drives):
    db, call = drives
    db.executescript("""UPDATE settings SET value='Europe/Lisbon' WHERE key='timezone';
        UPDATE charges SET started_at='legacy' WHERE id=4;""")
    assert call(charges, 'search')['items'][-1]['started_at'] is None
    assert [c['id'] for c in call(charges, 'calendar', year=2026, month=7)['undated']] == [4]
    for month, start, end in [(3, '03-29T00', '03-29T23'), (10, '10-24T23', '10-26T00')]:
        at = f'2026-{start}:00:00+00:00'
        stop = f'2026-{end}:00:00+00:00'
        db.execute('UPDATE charges SET started_at=? WHERE id=3', (at,))
        db.execute('UPDATE charges SET started_at=? WHERE id=4', (stop,))
        db.commit()
        result = call(charges, 'calendar', year=2026, month=month, day=29 if month == 3 else 25)
        assert [c['id'] for c in result['items']] == [3]
    db.execute("UPDATE charges SET started_at='2026-10-25T23:59:59.999999+00:00' WHERE id=3")
    db.commit()
    assert call(charges, 'calendar', year=2026, month=10, day=25)['totals']['count'] == 1


def test_cursor_walk_oversize_expiry_and_concurrent_insert(drives, monkeypatch):
    db, call = drives
    db.execute("UPDATE charges SET note=? WHERE id IN (1,3)", ('é' * 510000,))
    db.commit()
    kwargs = dict(scopes=['record_text'], limit=3)
    first = call(charges, 'search', **kwargs)
    assert [r['id'] for r in first['items']] == [4, 3]
    assert first['search_total']['count'] == 3
    db.execute("INSERT INTO charges(vehicle_id,started_at,ended_at) VALUES (1,'2026-07-07','2026-07-08')")
    db.commit()
    second = call(charges, 'search', cursor=first['cursor'], **kwargs)
    assert [r['id'] for r in second['items']] == [1] and second['search_total']['count'] == 4
    for module, view in [(trips, 'search'), (charges, 'list')]:
        with pytest.raises(ToolError, match='invalid_argument'):
            call(module, view, cursor=first['cursor'], **kwargs)
    with monkeypatch.context() as m:
        from types import SimpleNamespace
        m.setattr(charges, 'time', SimpleNamespace(monotonic=lambda: float('inf')))
        with pytest.raises(ToolError, match='invalid_argument'):
            call(charges, 'search', cursor=first['cursor'], **kwargs)
    db.execute('UPDATE charges SET note=? WHERE id=1', ('é' * 1000000,))
    db.commit()
    with pytest.raises(ToolError, match='invalid_argument'):
        call(charges, 'detail', charge_id=1, scopes=['record_text'])
    assert 'note' not in call(charges, 'detail', charge_id=1)['charge']


def test_prerequisite_history_cutoff_and_reev_draws(drives, monkeypatch):
    import db_reader as mate
    db, call = drives
    db.executescript("""UPDATE charges SET ended_at='2026-07-04T10:00:00+00:00' WHERE id=1;
        UPDATE charges SET started_at='2026-07-04T10:01:00+00:00',ended_at='2026-07-04T10:19:00+00:00' WHERE id=2;
        UPDATE trips SET ec_stable=1,ec_kwh=12 WHERE id IN (3,4);""")
    for reev in ('0', '1'):
        db.execute("UPDATE settings SET value=? WHERE key='is_reev_synthetic_a'", (reev,))
        db.commit()
        with mate.vehicle_scope(1):
            expected = mate.get_trip_detail(3)
            later = mate.get_trip_detail(4)
            total = mate.trips_day_totals(mate.get_trips_calendar_day(2026, 7, 4))
        assert call(trips, 'calendar', year=2026, month=7, day=4, limit=1)['totals'] == total
        for oracle in (expected, later):
            got = call(trips, 'detail', trip_id=oracle['id'])['trip']
            for k in ('cost', 'cost_per_kwh', 'paid_kwh', 'free_kwh'):
                assert got[k] == oracle[k]
        if reev == '1':
            assert later['paid_kwh'] == 3
        with monkeypatch.context() as m:
            m.setattr(prices, 'Budget', partial(prices.Budget, groups=2))
            with pytest.raises(ToolError, match='invalid_argument'):
                call(trips, 'detail', trip_id=4)


def test_membership_and_nested_location_invariance(drives):
    db, call = drives
    initial = call(trips, 'detail', trip_id=1)['trip']
    db.executescript("""UPDATE charges SET latitude=NULL,location_name='hidden' WHERE id=1;
        UPDATE trips SET purpose='hidden',business_partner='hidden',note='hidden' WHERE id=1;""")
    assert initial == call(trips, 'detail', trip_id=1)['trip']
    assert call(trips, 'detail', trip_id=1, scopes=['location'])['trip']['charges'] == []
    db.executescript('''UPDATE charges SET latitude=1 WHERE id=1;
        UPDATE charges SET merged_into_id=2 WHERE id=5;''')
    assert call(trips, 'detail', trip_id=1, scopes=['location'])['trip']['charges'] == []
    assert 'hidden' not in json.dumps(call(charges, 'search', scopes=['location']))
    for view in ('places', 'curve', 'detail'):
        with pytest.raises(ToolError, match='not_found'):
            call(charges, view, charge_id=1, scopes=['location'])


def test_map_excludes_singletons_and_matches_native_track_order(drives):
    import db_reader as mate
    db, call = drives
    db.executemany('INSERT INTO trip_positions(trip_id,recorded_at,latitude,longitude) VALUES (?,?,?,3)',
                   [(i, f'2026-07-0{i}T09:00:0{j}+00:00', i+j) for i in [1, 3, 4] for j in range(1 if i == 3 else 2)])
    db.commit()
    with mate.vehicle_scope(1):
        expected = mate.get_all_track()
    assert call(trips, 'map', scopes=['location'])['tracks'] == expected


def test_cached_measurements_respect_car_and_ambiguous_neighbors(drives, monkeypatch):
    from datetime import datetime
    db, call = drives
    db.execute('CREATE TABLE api_lab_cloud_history_records(kind TEXT, payload_json TEXT)')
    start, end = db.execute('SELECT started_at, ended_at FROM trips WHERE id=3').fetchone()
    record = dict(vin='SYNTHETIC_B', routeStartTs=int(datetime.fromisoformat(start).timestamp()*1000),
                  routeEndTs=int(datetime.fromisoformat(end).timestamp()*1000), totalMileage=15, totalEnergy=2.5)
    db.execute("INSERT INTO api_lab_cloud_history_records VALUES ('mileage',?)", (json.dumps(record),))
    db.commit()
    # One trip and two preceding charge groups suffice without an owned measurement.
    with monkeypatch.context() as m:
        m.setattr(prices, 'Budget', partial(prices.Budget, groups=3))
        assert call(trips, 'detail', trip_id=3)['trip']['energy_source'] != 'cloud'
    db.execute("INSERT INTO api_lab_cloud_history_records VALUES ('mileage',?)",
               (json.dumps(dict(record, vin='SYNTHETIC_A')),))
    db.commit()
    trip = call(trips, 'detail', trip_id=3)['trip']
    assert trip['energy_source'] == 'cloud' and trip['energy_kwh'] == 2.5
    db.execute('INSERT INTO trips(vehicle_id,started_at,ended_at,distance_km) VALUES (1,?,?,15)', (start, end))
    db.commit()
    assert call(trips, 'detail', trip_id=3)['trip']['energy_source'] != 'cloud'


def test_legacy_charge_with_readable_end_still_prices_trip(drives):
    import db_reader as mate
    db, call = drives
    db.execute("UPDATE charges SET started_at='unknown',cost=4 WHERE id=3")
    db.commit()
    with mate.vehicle_scope(1):
        expected = mate.get_trip_detail(3)
    assert call(trips, 'detail', trip_id=3)['trip']['cost_per_kwh'] == expected['cost_per_kwh']


def test_similar_resampling_shares_the_request_budget(drives, monkeypatch):
    db, call = drives
    db.executescript('''UPDATE trips SET start_lat=30,start_lon=2,end_lat=31,end_lon=3 WHERE id=3;
        INSERT INTO trip_positions(trip_id,recorded_at,latitude,longitude) VALUES
            (3,'2026-07-04T10:01:00',30,2),(3,'2026-07-04T10:16:00',31,3);''')
    monkeypatch.setattr(prices, 'Budget', partial(prices.Budget, visits=150))
    with pytest.raises(ToolError, match='invalid_argument'):
        call(trips, 'similar', trip_id=3, scopes=['location'])


@pytest.mark.parametrize('bad', [{'date_to': '2026-02-29'}, {'date_from': '20260701'},
                                 {'date_from': '2026-07-04', 'date_to': '2026-07-04'},
                                 {'date_to': '0001-01-01'}, {'limit': 201}, {'limit': 1.0}])
def test_invalid_dates_and_limits_fail_before_reading(drives, monkeypatch, bad):
    import db_reader as mate
    _, call = drives
    monkeypatch.setattr(mate, 'history_snapshot', lambda *_: pytest.fail('invalid query reached snapshot'))
    with pytest.raises(ToolError, match='invalid_argument'):
        call(charges, 'list', **bad)


def test_station_and_sparse_pages_use_whole_population(drives):
    db, call = drives
    db.executemany('''INSERT INTO charges(vehicle_id,started_at,ended_at,latitude,longitude,note,cost)
                      VALUES (1,'2026-07-04T12:00:00Z','2026-07-04T12:10:00Z',2,3,?,0)''',
                   [('rare' if i % 100 == 0 else None,) for i in range(500)])
    db.commit()
    with pytest.raises(ToolError, match='forbidden'):
        call(charges, 'search', station='2,3')
    args = dict(scopes=['location', 'record_text'], station='2,3')
    first = call(charges, 'search', **args)
    assert first['search_total']['count'] == 501 and len(first['items']) == 50
    assert call(trips, 'map', scopes=['location'])['stations'][0]['sessions'] == 501
    assert call(charges, 'calendar', year=2026, month=7, **args)['total']['count'] == 501
    match = call(charges, 'search', **args, text='rare', limit=2)
    assert match['search_total']['count'] == 5
    assert [r['id'] for r in match['items']] == [406, 306]
    with pytest.raises(ToolError, match='invalid_argument'):
        call(charges, 'list', cursor=first['cursor'], **args)


def test_merged_trip_start_drives_history_and_rate(drives):
    import db_reader as mate
    db, call = drives
    db.executescript('''UPDATE trips SET merged_into_id=NULL WHERE id=2;
        UPDATE trips SET merged_into_id=2 WHERE id=1;
        UPDATE trips SET started_at='2026-07-03T09:00:00+00:00',ended_at='2026-07-03T09:15:00+00:00' WHERE id=2;
        UPDATE charges SET cost=0.5 WHERE id=3;''')
    with mate.vehicle_scope(1):
        rows = mate.get_trips_calendar_day(2026, 7, 2)
        expected = mate.trips_day_totals(rows)
    assert call(trips, 'calendar', year=2026, month=7, day=2)['totals'] == expected


def test_native_picker_and_group_override(drives):
    import db_reader as mate
    db, call = drives
    db.executescript('''INSERT INTO charging_places(vehicle_id,name,latitude,longitude,radius_m,rate,enabled) VALUES
        (1,'aaa',4,5,50,.3,0),(1,'BBB',6,7,50,.4,1);
        UPDATE charges SET location_type='HOME',ac_energy_kwh=13,gross_kwh_from=1 WHERE id=1;
        UPDATE charges SET gross_kwh_from=1 WHERE id=2;''')
    with mate.vehicle_scope(1):
        options = mate.charging_places_context()['charging_places']
    result = call(charges, 'places', scopes=['location'], charge_id=1)
    assert [p['name'] for p in result['places']] == [p['name'] for p in options]
    assert result['charge']['billed_kwh'] == 12
    assert [p['override_id'] for p in result['charge']['pieces']] == [1, 1]
    db.execute("UPDATE charges SET location_type='HOME',ac_energy_kwh=6 WHERE id=2")
    db.commit()
    charge = call(charges, 'detail', charge_id=1)['charge']
    assert charge['billed_kwh'] == 19 and [p['basis'] for p in charge['pieces']] == ['meter', 'meter']
