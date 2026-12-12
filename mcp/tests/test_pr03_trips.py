import json

import pytest
from test_pr03_history import history, native


@pytest.fixture
def drives(history):
    db, call = history
    db.executescript('''
        INSERT OR REPLACE INTO settings(key,value) VALUES ('is_reev_synthetic_a','0');
        INSERT INTO trips(id, vehicle_id,started_at,ended_at,distance_km,duration_min,start_soc,end_soc,efficiency_kwh_100km,note,merged_into_id) VALUES
         (1,1,'2026-07-02T09:00:00+00:00','2026-07-02T09:10:00+00:00',10,10,90,88,16,'private',NULL),
         (2,1,'2026-07-02T09:20:00+00:00','2026-07-02T09:25:00+00:00',5,5,88,87,16,'piece',1),
         (3,1,'2026-07-04T10:00:00+00:00','2026-07-04T10:19:00+00:00',15,19,80,74,20,'next',NULL),
         (4,1,'2026-07-04T13:00:00+00:00','2026-07-04T13:05:00+00:00',7,5,74,72,17,NULL,NULL),
         (5,2,'2026-07-06T09:00:00+00:00','2026-07-06T10:00:00+00:00',80,60,80,40,16,'foreign',NULL);
        UPDATE charges SET start_soc=10,end_soc=30,latitude=2,longitude=3 WHERE id=1;
        UPDATE charges SET start_soc=30,end_soc=40 WHERE id=2;
        UPDATE charges SET start_soc=40,end_soc=50 WHERE id=3;
    ''')
    return db, call


@pytest.mark.parametrize('limit', [1, 2, 50])
def test_calendar_and_search_totals(drives, limit):
    import db_reader as mate
    from mate_mcp.tools import mate_get_trips as trips
    db, call = drives
    with mate.vehicle_scope(1):
        rows = mate.get_trips_calendar_day(2026, 7, 2, to_day=4)
        total = mate.trips_day_totals(rows)
        days = [{'day': day, 'totals': mate.trips_day_totals([r for r in rows if r['_dt'].day == day])}
                for day in (4, 2)]
        search = mate.search_results_total_trips(mate.search_trips(km_min=7))
    args = dict(year=2026, month=7, day=2, to_day=4, limit=limit)
    ids = []
    while True:
        result = call(trips, 'calendar', **args)
        assert result['totals'] == total and result['range_days'] == days
        assert result['totals']['soc_charges'] == 40
        ids.extend(r['id'] for r in result['items'])
        if 'cursor' not in result:
            break
        args['cursor'] = result['cursor']
    assert ids == [4, 3, 1]
    assert call(trips, 'search', limit=limit, km_min=7)['search_total'] == search


def test_detail_location_and_ownership(drives, monkeypatch):
    import db_reader as mate
    from mate_mcp.tools import mate_get_trips as trips
    from mate_mcp.results import ToolError
    db, call = drives
    with monkeypatch.context() as m:
        m.setattr(mate, '_trip_stop_charges', lambda *a, **k: pytest.fail('unscoped relation'))
        m.setattr(mate, 'get_similar_trips', lambda *a, **k: pytest.fail('unscoped matcher'))
        detail = call(trips, 'detail', trip_id=2)['trip']
        assert detail['duration_min'] == 15 and detail['id'] == 1
        assert 'private' not in json.dumps(detail) and 'charges' not in detail
        assert 'items' not in call(trips, 'similar', trip_id=1)
    data = call(trips, 'detail', scopes=['location', 'record_text'], trip_id=2)['trip']
    assert data['note'] == 'private' and [r['id'] for r in data['charges']] == [1]
    assert data['charges'][0]['kwh'] == 12
    db.execute('UPDATE trips SET merged_into_id=1 WHERE id=5')
    db.commit()
    for view in ('route', 'similar', 'detail'):
        for value in (1, 2, 5, 999):
            with pytest.raises(ToolError, match='not_found'):
                call(trips, view, trip_id=value, scopes=['location'])
    assert len(call(trips, 'list')['items']) == 2


def test_read_only_fuel_and_electric_cost(drives, monkeypatch):
    import db_reader as mate
    from mate_mcp.tools import mate_get_trips as trips
    db, call = drives
    with mate.vehicle_scope(1):
        expected = mate.get_trip_detail(3)
    assert call(trips, 'detail', trip_id=3)['trip']['cost'] == expected['cost']
    db.executescript('''UPDATE settings SET value='1' WHERE key='is_reev_synthetic_a';
        UPDATE trips SET fuel_start_pct=80, fuel_end_pct=65, fuel_start_l=42, fuel_end_l=39 WHERE id=3;
        DROP TABLE IF EXISTS fuel_purchases;''')
    for name in ('_conn_rw', '_ensure_fuel_purchases'):
        monkeypatch.setattr(mate, name, lambda *a: pytest.fail('unsafe native dependency'))
    before = list(db.iterdump())
    assert call(trips, 'detail', trip_id=3)['trip']['fuel_cost'] is None
    assert list(db.iterdump()) == before
    db.executescript('''CREATE TABLE fuel_purchases(id INTEGER PRIMARY KEY,vehicle_id,ts,liters,price_per_l,fuel_before_pct);
        INSERT INTO fuel_purchases VALUES (1,1,'2026-07-01',10,2,20),(2,2,'2026-07-02',20,8,0),
        (3,NULL,'2026-07-03',20,9,0),(4,1,'2026-07-05',20,4,0);''')
    trip = call(trips, 'detail', trip_id=3)['trip']
    assert trip['fuel_cost'] == 6 and trip['fuel_price_per_l'] == 2
    for view in ('list', 'search'):
        assert call(trips, view, date_from='2026-07-04')['items'][1]['fuel_cost'] == 6
