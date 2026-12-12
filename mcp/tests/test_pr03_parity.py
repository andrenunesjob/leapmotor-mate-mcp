"""Exercise the browser first. Nothing in an adapter may run a render-time sweep."""
import json
from datetime import UTC, datetime, timedelta

import pytest
from starlette.responses import HTMLResponse
from starlette.testclient import TestClient
from test_pr03_trips import drives, history, native
from test_pr03_transport import wire


@pytest.fixture
def pages(drives, monkeypatch):
    import main
    import ha_client
    import db_reader as mate

    db, call = drives
    db.executescript("""UPDATE settings SET value='SYNTHETIC_A' WHERE key='active_vehicle_vin';
        INSERT INTO charging_places(vehicle_id,name,latitude,longitude,radius_m,rate) VALUES
            (1,'garage',4,5,50,.3),(2,'foreign',2,3,200,.5);""")
    captured = {}

    def capture(request, name, context, **kwargs):
        captured.update(context)
        return HTMLResponse('captured')

    monkeypatch.setattr(main.templates, 'TemplateResponse', capture)
    monkeypatch.setattr(main.update_check, 'get_update_status', lambda version: None)
    sweeps = [main.place_lookup, main.charger_locator, main.ec_enrich, main.elevation_enrich]
    for module in sweeps:
        monkeypatch.setattr(module, 'maybe_sweep', lambda: None)
    monkeypatch.setattr(ha_client, 'get_history', lambda *a, **k: pytest.fail('HA history'))
    client = TestClient(main.app)

    def page(path, **params):
        captured.clear()
        response = client.get(path, params=params, follow_redirects=False)
        assert response.status_code == 200, (path, response.status_code)
        return captured.copy() if captured else response.content.decode('utf-8-sig')

    def switch():
        db.execute("UPDATE settings SET value='SYNTHETIC_B' WHERE key='active_vehicle_vin'")
        db.commit()
        for module in sweeps:
            monkeypatch.setattr(module, 'maybe_sweep', lambda *a: pytest.fail('enrichment'))
        for name in ('_conn_rw', '_ensure_fuel_purchases', 'auto_confirm_home_charges',
                     'price_default_home_charges', 'join_charges_split_by_a_pause'):
            monkeypatch.setattr(mate, name, lambda *a: pytest.fail('write path'))
        return list(db.iterdump())

    yield page, switch
    client.close()


@pytest.mark.parametrize('limit', [1, 2, 50])
def test_drawers_and_search(pages, drives, wire, limit):
    from mate_mcp.tools import mate_get_trips, mate_get_charges
    db, _ = drives
    call, _, _ = wire
    page, switch = pages
    dates = dict(year=2026, month=7, day=2, to_day=5)
    cases = []
    for tool, name, filters in [(mate_get_trips, 'trips', {'km_min': 7}), (mate_get_charges, 'charges', {'kwh_min': 0})]:
        drawer = page(f'/api/{name}/calendar/day', **dates)
        search = page(f'/api/{name}/search', **filters)
        cases.append((tool, name, filters, drawer, search))
    before = switch()
    for tool, name, filters, drawer, search in cases:
        for view, params, context in [('calendar', dates, drawer), ('search', filters, search)]:
            args = dict(params, limit=limit)
            ids = []
            while True:
                result = call(tool, view, **args)
                if view == 'calendar':
                    assert result['totals'] == context['day_totals']
                    assert result['range_days'] == [{'day': d['day'], 'totals': d['totals']} for d in context['range_days']]
                else:
                    assert result['search_total'] == context['search_total']
                ids.extend(r['id'] for r in result['items'])
                if 'cursor' not in result:
                    break
                args['cursor'] = result['cursor']
            assert sorted(ids) == sorted(r['id'] for r in context[name])
    assert before == list(db.iterdump())


def test_history_pages(pages, drives, wire):
    from mate_mcp.tools import mate_get_trips as trips, mate_get_prices as prices, mate_get_charges as charges
    db, _ = drives
    call, _, _ = wire
    page, switch = pages
    costs = page('/costs')
    charge_ctx = page('/charges', highlight=1)
    picker = page('/api/charges/1/place')
    trip_ctx = page('/trips', highlight=1)
    detail = page('/trips/1')['trip']
    similar = page('/trips/1/similar')
    chart = page('/map')
    template = page('/api/charges/import-template.csv')
    before = switch()
    config = call(prices, 'config')['config']
    assert config['modes'] == costs['cost_modes'] and config['method'] == costs['tou_method']
    assert config['prices']['price_home_kwh'] == costs['settings']['price_home_kwh']
    assert len(call(charges, 'list')['items']) == charge_ctx['total']
    coverage = call(prices, 'coverage')['coverage']
    assert all(value == charge_ctx['stats'][key] for key, value in coverage.items())
    assert call(charges, 'import_template')['csv'] == template
    loc = ['location']
    options = call(charges, 'places', scopes=loc, charge_id=1)['places']
    assert [p['name'] for p in options] == [p['name'] for p in picker['charging_places']]
    assert len(call(trips, 'list')['items']) == trip_ctx['total']
    trip = call(trips, 'detail', scopes=loc, trip_id=1)['trip']
    for key in ('distance_km', 'duration_min', 'cost', 'energy_kwh', 'merged_count'):
        assert trip[key] == detail[key]
    assert [c['kwh'] for c in trip['charges']] == [c['kwh'] for c in detail['charges']]
    assert [s['id'] for s in call(trips, 'similar', scopes=loc, trip_id=1)['items']] == [s['id'] for s in similar['similar']]
    mapped = call(trips, 'map', scopes=loc)
    assert mapped['tracks'] == chart['track']
    assert [(s['key'], s['sessions'], s['kwh']) for s in mapped['stations']] == [
        (s['key'], s['sessions'], s['kwh']) for s in chart['stations']]
    assert before == list(db.iterdump())


def test_track_gaps_and_curve_alignment(drives):
    import db_reader as mate
    from mate_mcp.tools import mate_get_trips as trips, mate_get_charges as charges
    db, call = drives
    start = datetime(2026, 7, 3, 8, tzinfo=UTC)
    stamps = [(start + timedelta(seconds=i / 2 + (300 if i >= 1800 else 0))).isoformat() for i in range(2600)]
    db.executemany('INSERT INTO trip_positions(trip_id,recorded_at,latitude,longitude) VALUES (1,?,?,3)',
                   [(stamp, 1 + i / 10000) for i, stamp in enumerate(stamps)])
    db.executemany('''INSERT INTO positions(vehicle_id,recorded_at,charging,charge_current_a,charge_voltage_v,soc)
                       VALUES (1,?,1,-10,400,?)''', [(stamp, i % 100) for i, stamp in enumerate(stamps)])
    db.commit()
    with mate.vehicle_scope(1):
        expected = mate.get_charge_power_curve(1)
        piece = mate.get_charge_power_curve(2)
        track = mate.get_all_track()[0]
    route = call(trips, 'route', scopes=['location'], trip_id=2)
    assert route['truncated'] and route['returned_count'] == 2000
    assert [s['gap'] for s in route['tracks'][0]] == [False, True, False]
    for got, original in zip(route['tracks'][0], track, strict=True):
        assert got['points'][0] == original['points'][0] and got['points'][-1] == original['points'][-1]
    curve = call(charges, 'curve', charge_id=1)['curve']
    assert curve['original_count'] == len(expected['times']) and curve['returned_count'] == 2000
    assert curve['truncated'] and curve['breaks']
    index = {datetime.fromisoformat(t): i for i, t in enumerate(expected['times'])}
    for j, t in enumerate(curve['times']):
        for key in expected.keys() - {'times'}:
            assert curve[key][j] == expected[key][index[datetime.fromisoformat(t)]]
    assert call(charges, 'curve', charge_id=2)['curve']['soc'] == piece['soc']
    window = call(charges, 'curve', charge_id=1, since=stamps[4], until=stamps[7])['curve']
    assert window['soc'] == [4, 5, 6]
