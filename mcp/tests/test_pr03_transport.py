"""Offline SDK contract tests. CTO registration is a separate integration gate."""
import json

import anyio
import jsonschema
import pytest
from mcp import types
from starlette.applications import Starlette
from starlette.testclient import TestClient
from test_pr01_transport import _handshake, _post, _result
from test_pr03_trips import drives, history, native

from mate_mcp.catalog import CATALOG
from mate_mcp.entry import ForkApp
from mate_mcp.results import ToolError
from mate_mcp.server import result
from mate_mcp.tokens import create_token
from mate_mcp.tools import mate_get_charges as charges, mate_get_prices as prices, mate_get_trips as trips
from mate_mcp.vehicles import Vehicles


TOOLS = {t.DEFINITION.name: t for t in (trips, charges, prices)}


def _fixture_dispatch(server):
    """Test-only SDK handlers until coordinator activation. Never replace enabled dispatch."""
    if any(CATALOG[name].implemented for name in TOOLS):
        return

    async def listing(request):
        response = await server._list(request)
        if not server.app.authorize_context(server.request_context.request.scope)[0].probe:
            response.root.tools.extend(t.DEFINITION for t in TOOLS.values())
        return response

    async def invoke(request):
        config, principal = server.app.authorize_context(server.request_context.request.scope)
        module = TOOLS.get(request.params.name)
        if config.probe or module is None:
            return await server._call(request)
        try:
            data, text = await anyio.to_thread.run_sync(module.invoke, Vehicles(server.app.store),
                                                       principal, request.params.arguments or {})
            return types.ServerResult(result(data, text=text))
        except ToolError as error:
            return types.ServerResult(result(error.details, error=True))

    server.request_handlers[types.ListToolsRequest] = listing
    server.request_handlers[types.CallToolRequest] = invoke


@pytest.fixture
def wire(drives, tmp_path):
    _, direct = drives
    directory = tmp_path / 'policy'
    config = directory / 'config.toml'
    app = ForkApp(Starlette(), directory, list_vehicles=lambda: pytest.fail('active membership refresh'))
    _fixture_dispatch(app.server)
    sessions = {}
    with TestClient(app, base_url='http://mate.test') as client:
        assert client.get('/mcp').status_code == 404
        config.write_text('enabled=true\nallowed_hosts=["mate.test"]\n[limits]\nrequests_per_minute=500\n')
        assert _post(client, {}, 'tools/list').status_code == 401

        def call(module, view, *, scopes=(), read=True, error=None, **kw):
            permissions = frozenset(scopes) | ({'read'} if read else set())
            if permissions not in sessions:
                _, secret = create_token(app.store, 'fixture', permissions)
                sessions[permissions] = _handshake(client, secret)
            headers = sessions[permissions]
            args = dict(view=view, **kw)
            if view not in ('config', 'import_template') and 'vehicle_id' not in args:
                args['vehicle_id'] = direct.vehicle_id
            params = {'name': module.DEFINITION.name, 'arguments': args}
            response = _result(_post(client, headers, 'tools/call', params=params))
            data = response['structuredContent']
            assert response['isError'] is bool(error), data.get('code')
            text = response['content'][0]['text']
            assert len(text) < 200 and 'foreign' not in json.dumps([data, text])
            if error:
                assert data['code'] == error and 'cursor' not in data
            else:
                jsonschema.Draft202012Validator(module.DEFINITION.outputSchema).validate(data)
                assert data['view'] == view and data['outcome'] == 'done'
            return data

        yield call, client, sessions


def test_authenticated_view_contracts(wire):
    call, client, sessions = wire
    vehicle = call(prices, 'coverage')['vehicle_id']
    listed = _result(_post(client, sessions[frozenset({'read'})], 'tools/list'))['tools']
    definitions = {d['name']: d for d in listed}
    assert not any(name.startswith('probe_') for name in definitions)
    for module, views in [(trips, 'list calendar search detail route similar map'),
                          (charges, 'list calendar search detail curve places import_template'),
                          (prices, 'config coverage')]:
        tool = definitions[module.DEFINITION.name]
        assert tool['inputSchema'] == module.DEFINITION.inputSchema
        assert tool['outputSchema'] == module.DEFINITION.outputSchema
        assert tool['annotations']['readOnlyHint'] and not tool['annotations']['openWorldHint']
        assert not tool['annotations']['destructiveHint']
        for view in views.split():
            args = {}
            if view == 'calendar':
                args.update(year=2026, month=7)
            if view in ('detail', 'route', 'similar', 'curve', 'places'):
                args['trip_id' if module is trips else 'charge_id'] = 1
            call(module, view, scopes=['location'], **args)
            call(module, view, scopes=['location'], read=False, error='forbidden', **args)
            call(module, view, scopes=['location'], refresh=True, error='invalid_argument', **args)
            if view in ('config', 'import_template'):
                call(module, view, vehicle_id=vehicle, error='invalid_argument')
            else:
                call(module, view, scopes=['location'], vehicle_id='v_' + '0'*32, error='not_found', **args)
            if view in ('route', 'map', 'places'):
                call(module, view, error='forbidden', **args)


@pytest.mark.parametrize('scopes', [[], ['location'], ['record_text'], ['location', 'record_text']])
def test_hidden_changes_do_not_move_search_boundaries(wire, drives, scopes):
    db, _ = drives
    call, _, _ = wire
    db.executescript("""UPDATE trips SET start_lat=2,start_lon=3 WHERE id IN (1,3,4);
        UPDATE charges SET location_name='garage' WHERE id IN (1,3,4);
        INSERT INTO charging_places(vehicle_id,name,latitude,longitude,radius_m,rate)
            VALUES (1,'garage',2,3,80,.5);""")
    for module, table, filters in [(trips, 'trips', {'km_min': 7}), (charges, 'charges', {'kwh_min': 1})]:
        args = dict(scopes=scopes, limit=1, **filters)
        before = call(module, 'search', **args)
        if 'location' not in scopes:
            db.execute("UPDATE charging_places SET name='hidden'")
            db.execute("UPDATE charges SET location_name='hidden'")
        if 'record_text' not in scopes:
            db.execute(f"UPDATE {table} SET note='hidden'")
        db.commit()
        assert not call(module, 'search', text='hidden', **args)['items']
        after = call(module, 'search', **args)
        assert before['items'] == after['items'] and before['search_total'] == after['search_total']
        old = call(module, 'search', cursor=before['cursor'], **args)
        new = call(module, 'search', cursor=after['cursor'], **args)
        assert old['items'] == new['items']
        assert call(module, 'search', text='garage', **args)['search_total']['count'] == (3 if 'location' in scopes else 0)


def test_dates_and_empty_drawers(wire):
    call, _, _ = wire
    for module in (trips, charges):
        empty = call(module, 'calendar', year=2025, month=7, day=2, to_day=4)
        assert empty['range_days'] == [] and not empty['items'] and empty['totals']['count'] == 0
        assert call(module, 'search', date_from='2025-01-01', date_to='2025-01-02')['search_total']['count'] == 0
    for stamp in ('2026-07-03', '2026-07-03T08:00:00', '20260703T080000+0000', '2026-07-03 08:00:00Z'):
        call(charges, 'curve', charge_id=1, since=stamp, error='invalid_argument')


def test_saved_tariffs_keep_weekdays_but_not_unrelated_settings(wire, drives, monkeypatch):
    import ha_client

    db, _ = drives
    call, _, _ = wire
    for name in ('list_entities', 'list_price_entities'):
        monkeypatch.setattr(ha_client, name, lambda *a, **k: pytest.fail('live sensor lookup'))
    band = dict(start='23:30', end='06:00', days=[5], prices={'HOME': 0, 'foreign': 9}, foreign=43)
    db.executemany('INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)', [
        ('tou_bands', json.dumps([band, dict(start='08:00', end='09:00', prices={'AC': .2})])),
        ('dynamic_price_entities', json.dumps({'HOME': 'sensor.saved', 'HPC': 'foreign'})),
        ('custom_kwh_entities', json.dumps({'HOME': 'sensor.energy'})),
    ])
    db.commit()
    config = call(prices, 'config', scopes=['location'])['config']
    saturday, legacy = config['bands']
    assert saturday['days'] == [5] and legacy['days'] == list(range(7))
    assert saturday['prices'] == {'HOME': 0, 'AC': None, 'FAST': None, 'HPC': None}
    assert (config['dynamic_price_entity'], config['custom_kwh_entity']) == ('sensor.saved', 'sensor.energy')
    db.execute("UPDATE settings SET value=? WHERE key='tou_bands'", (json.dumps([{'start': {'foreign': 1}}]),))
    db.commit()
    call(prices, 'config', error='not_ready')
    db.executescript("UPDATE settings SET value='[]' WHERE key='tou_bands';"
                     "UPDATE settings SET value='NaN' WHERE key='price_home_kwh';")
    call(prices, 'config', error='not_ready')


def test_authenticated_record_ownership(wire):
    call, _, _ = wire
    for tool, views, field in [(trips, ('detail', 'similar', 'route'), 'trip_id'),
                               (charges, ('places', 'detail', 'curve'), 'charge_id')]:
        for view in views:
            missing = call(tool, view, scopes=['location'], error='not_found', **{field: 9999})
            assert call(tool, view, scopes=['location'], error='not_found', **{field: 5}) == missing


def test_local_day_and_size_failure_never_publish_partial_pages(wire, drives, monkeypatch):
    db, _ = drives
    call, _, _ = wire
    db.executescript("""UPDATE settings SET value='Europe/Lisbon' WHERE key='timezone';
        UPDATE charges SET started_at='2026-03-29T22:59:59.999999+00:00' WHERE id=4;
        UPDATE charges SET started_at='2026-03-29T23:00:00+00:00' WHERE id=3;""")
    got = call(charges, 'calendar', year=2026, month=3, day=29)
    assert got['timezone'] == 'Europe/Lisbon' and [r['id'] for r in got['items']] == [4]
    before = list(charges._handles)
    monkeypatch.setattr(prices, 'MAX_BYTES', 1100)
    for tool in (trips, charges):
        call(tool, 'calendar', year=2026, month=7, day=2, to_day=5, limit=1, error='invalid_argument')
    assert list(charges._handles) == before
