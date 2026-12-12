import json
import sqlite3
from dataclasses import replace

import jsonschema
import pytest
from test_pr01_targeting import native


@pytest.fixture
def history(native, tmp_path, monkeypatch):
    import db
    import db_reader
    from mate_mcp.store import Store
    from mate_mcp.tokens import Principal
    from mate_mcp.vehicles import Vehicles

    path = tmp_path / 'history.db'
    conn = db.Database(str(path))._conn
    with sqlite3.connect(native.path) as source:
        conn.executemany('INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)',
                         source.execute('SELECT key,value FROM settings'))
        conn.executemany('INSERT INTO vehicles(id,vin,car_type) VALUES (?,?,?)',
                         source.execute('SELECT * FROM vehicles'))
    conn.executescript('''
        INSERT OR REPLACE INTO settings(key,value) VALUES ('timezone','UTC'),('price_home_kwh','0.23'),
            ('price_other_kwh','99'),('cost_mode','dynamic');
        INSERT INTO charges(id,vehicle_id,started_at,ended_at,energy_added_kwh,cost,merged_into_id,note) VALUES
            (1,1,'2026-07-03T08:00:00+00:00','2026-07-03T08:15:00+00:00',10,3,NULL,'needle'),
            (2,1,'2026-07-03T08:17:00+00:00','2026-07-03T08:30:00+00:00',5,NULL,1,'piece'),
            (3,1,'2026-07-03T08:00:00+00:00','2026-07-03T08:10:00+00:00',4,0,NULL,'free'),
            (4,1,'2026-07-05T08:00:00+00:00','2026-07-05T09:30:00+00:00',6,NULL,NULL,NULL),
            (5,2,'2026-07-06T08:00:00+00:00','2026-07-06T09:00:00+00:00',11,99,NULL,'foreign');
        UPDATE charges SET gross_kwh=12 WHERE id=1;
    ''')
    monkeypatch.setattr(db_reader, 'DB_PATH', str(path))
    vehicles = Vehicles(Store(tmp_path / 'policy'))
    rows, _ = vehicles.list()
    native.cloud.calls.clear()
    principal = Principal('test', 'fixture', frozenset({'read'}), False)
    conn.execute("UPDATE settings SET value='SYNTHETIC_B' WHERE key='active_vehicle_vin'")
    conn.commit()

    def call(module, view, *, scopes=(), **kw):
        args = {'view': view, **kw}
        if view not in ('config', 'import_template'):
            args.setdefault('vehicle_id', rows[0]['vehicle_id'])
        payload, text = module.invoke(vehicles, replace(principal, scopes=principal.scopes.union(scopes)), args)
        jsonschema.Draft202012Validator(module.DEFINITION.outputSchema).validate(payload)
        assert len(text) < 200 and 'foreign' not in json.dumps([payload, text])
        return payload

    yield conn, call
    assert not native.cloud.calls
    conn.close()


def test_coverage_counts_composed_groups_and_free_but_not_unpriced(history):
    from mate_mcp.tools import mate_get_prices as prices
    import db_reader

    db, call = history
    with db_reader.vehicle_scope(1):
        expected = db_reader.get_charge_stats()
    before = list(db.iterdump())
    coverage = call(prices, 'coverage')['coverage']
    for key in ('total_cost', 'total_kwh', 'priced_kwh', 'priced_count', 'total_count', 'partial', 'avg_price'):
        assert coverage[key] == expected[key]
    assert coverage['priced_kwh'] == 21 and coverage['total_count'] == 3
    assert before == list(db.iterdump())
    db.execute('UPDATE charges SET merged_into_id=1 WHERE id=5')
    db.commit()
    assert call(prices, 'coverage')['coverage']['priced_kwh'] == 4


def test_config_is_instance_only_and_never_uses_places(history, monkeypatch):
    import db_reader
    from mate_mcp.tools import mate_get_prices as prices
    from mate_mcp.results import ToolError

    db, call = history
    monkeypatch.setattr(db_reader, 'charging_places_context', lambda: pytest.fail('vehicle read'))
    config = call(prices, 'config')['config']
    assert config['modes']['HOME'] == 'dynamic' and config['modes']['AC'] == 'flat'
    assert config['prices']['price_home_kwh'] == .23 and 'price_other_kwh' not in config['prices']
    db.execute("INSERT INTO charging_places(vehicle_id,name,latitude,longitude,radius_m,rate) VALUES (1,'private',1,2,100,.3)")
    db.commit()
    assert call(prices, 'config', scopes=['location'])['config'] == config
    with pytest.raises(ToolError, match='invalid_argument'):
        call(prices, 'config', vehicle_id='v_' + '0' * 32)
