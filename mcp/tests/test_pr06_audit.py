import json

import jsonschema
import pytest
from starlette.applications import Starlette

from mate_mcp.auth import Credential
from mate_mcp.entry import ForkApp
from mate_mcp.results import ToolError
from mate_mcp.tokens import authenticate, create_token, revoke_token, rotate_token, token_digest


@pytest.fixture
def page(tmp_path):
    from mate_mcp.tools import mate_get_audit_log as log

    app = ForkApp(Starlette(), tmp_path)
    app.loader.path.write_text('enabled=true\ncontrol_enabled=true\nallowed_hosts=["mate.test"]\n')
    _, key = create_token(app.store, 'reader', {'admin'})

    def read(args, secret=key):
        scope = {'headers': [(b'host', b'mate.test')], 'client': ('127.0.0.1', 42),
                 'mate_mcp.credential': Credential(authenticate(app.store, secret), token_digest(secret))}
        payload = log.read(app, scope, args)
        jsonschema.validate(payload, log.DEFINITION.outputSchema)
        return payload

    with app.store.connect() as db:
        db.executemany('INSERT INTO audit (at, agent, operation, outcome, summary, mate_log_id, target) '
                       "VALUES (?, ?, ?, ?, 'private text', ?, 'instance')",
                       [(100, 'agent', 'list_vehicles', 'done', i) for i in range(1, 7)] + [
                           (99, 'agent', 'list_vehicles', 'done', 10), (101, 'agent', 'list_vehicles', 'done', 11),
                           (100, 'other', 'list_vehicles', 'done', 12), (100, 'agent', 'get_audit_log', 'done', 13),
                           (100, 'agent', 'list_vehicles', 'cancelled', 14)])
    return read, app, key


def test_filtered_ties_and_intervening_insert(page):
    read, app, _ = page
    args = {'agent': 'agent', 'tool': 'mate_list_vehicles', 'outcome': 'done', 'limit': 2,
            'from': '1970-01-01T00:01:40Z', 'to': '1970-01-01T00:01:41Z'}
    data = read(args)
    with app.store.connect() as db:
        db.execute("INSERT INTO audit (at, agent, operation, outcome, summary) "
                   "VALUES (100, 'agent', 'list_vehicles', 'done', 'private')")
    seen = []
    while True:
        seen.extend(row['mate_log_id'] for row in data['items'])
        if 'next_cursor' not in data:
            break
        data = read(dict(args, cursor=data['next_cursor']))
    assert seen == [6, 5, 4, 3, 2, 1]


def test_high_water_excludes_backdated_rows_and_bounds_page_size(page):
    read, app, _ = page
    with app.store.connect() as db:
        db.executemany("INSERT INTO audit (at, operation, outcome, summary) VALUES (?, 'list_vehicles', 'done', 'x')",
                       [(i,) for i in range(200, 400)])
    first = read({})
    assert len(first['items']) == 50
    with app.store.connect() as db:
        db.execute("INSERT INTO audit (at, operation, outcome, summary, mate_log_id) "
                   "VALUES (250, 'list_vehicles', 'done', 'x', 999)")
    last = read({'cursor': first['next_cursor'], 'limit': 200})
    assert len(last['items']) == 161 and 'next_cursor' not in last
    assert all(row['mate_log_id'] != 999 for row in last['items'])
    assert len(read({'limit': 200})['items']) == 200


def test_projection_ignores_untrusted_legacy_fields_and_auth_rows(page):
    read, app, key = page
    with app.store.connect() as db:
        db.execute("INSERT INTO audit (at, source_ip, summary, outcome) VALUES (103, '::1', 'private', 'unauthorized')")
        db.execute("INSERT INTO audit (at, agent, target, operation, summary, outcome, mate_log_id) "
                   "VALUES (102, '127.0.0.1', 'address', 'list_vehicles', 'private', 'done', 'private')")
        db.execute("INSERT INTO audit (at, agent, operation, summary, outcome) VALUES (102, ?, 'private', 'x', 'private')", (key,))
        db.execute("INSERT INTO audit (at, agent, operation, summary, outcome, event) "
                   "VALUES (103, 'agent', 'update_trips.delete', 'private', 'cancelled', 'decline')")
    result = read({})
    assert result['items'][0]['event'] == 'decline'
    for value in ('private', 'unauthorized', 'address', '::1', '127.0.0.1', key):
        assert value not in json.dumps(result)


@pytest.mark.parametrize('bad', [{'limit': 0}, {'limit': True}, {'limit': 201}, {'limit': 2.0}, {'cursor': 'bad'},
                                 {'agent': '127.0.0.1'}, {'agent': 'a' * 43}, {'agent': 'text field'},
                                 {'tool': 'private'}, {'outcome': 'unauthorized'}, {'id': 1}, {'from': '2026-03-01'},
                                 {'to': '2026-02-31T12:00:00Z'}, {'from': '2026-01-01T01:00:00+01:00'},
                                 {'from': '2026-01-01T00:00:00Z', 'to': '2026-01-01T00:00:00Z'}])
def test_invalid_arguments(page, bad):
    with pytest.raises(ToolError, match='invalid_argument'):
        page[0](bad)


def test_cursor_bound_to_filters_credential_and_clock(page, monkeypatch):
    from mate_mcp.tools import mate_get_audit_log as log

    read, app, key = page
    monkeypatch.setattr(log, 'monotonic', lambda: 10)
    cursor = read({'limit': 1})['next_cursor']
    with pytest.raises(ToolError, match='invalid_argument'):
        read({'cursor': cursor, 'outcome': 'done'})
    _, other = create_token(app.store, 'reader', {'admin'})
    with pytest.raises(ToolError, match='invalid_argument'):
        read({'cursor': cursor}, other)
    new = rotate_token(app.store, authenticate(app.store, key).id)
    with pytest.raises(ToolError, match='invalid_argument'):
        read({'cursor': cursor}, new)
    cursor = read({'limit': 1}, new)['next_cursor']
    monkeypatch.setattr(log, 'monotonic', lambda: 310)
    with pytest.raises(ToolError, match='invalid_argument'):
        read({'cursor': cursor}, new)
    revoke_token(app.store, authenticate(app.store, new).id)
    with pytest.raises(ToolError, match='forbidden'):
        read({'cursor': cursor}, new)


def test_live_gate_on_every_page(page):
    read, app, _ = page
    args = {'cursor': read({'limit': 1})['next_cursor']}
    _, other = create_token(app.store, 'user', {'read', 'control'})
    with pytest.raises(ToolError, match='forbidden'):
        read({}, other)
    config = app.loader.path.read_text()
    for denied in [config.replace('control_enabled=true', 'control_enabled=false'),
                   config + '[confirm]\nget_audit_log=true', 'invalid']:
        app.loader.path.write_text(denied)
        with pytest.raises(ToolError, match='forbidden'):
            read(args)
