"""Exercise SDK request serialization, correlation and reservation through production admission."""

import json
from itertools import count
from threading import Event

import pytest
from mcp import types

from mate_mcp import confirm
from mate_mcp.fingerprint import fingerprint
from test_c1_dispatch import install
from mate_mcp.tokens import create_token
from test_pr01_socket import _elicitation_answer, _next_event, loopback
from test_pr01_transport import _post, _result
from test_pr06_confirmation import OP, TARGET, fx


@pytest.fixture
def adapter(fx, monkeypatch):
    finished = Event()

    async def invoke_async(app, context, principal, arguments):
        def resolve(principal):
            return confirm.Preview('Change one synthetic record', (confirm.Value('version', fx.version, 'public'),),
                                   TARGET, fingerprint(fx.version))

        try:
            options = {k: v for k, v in arguments.items() if k != 'action'}
            return await confirm.run(app, context, OP, TARGET, {}, resolve, fx.enter, **options)
        finally:
            finished.set()

    module = install(monkeypatch, 'mate_update_trips', invoke_async=invoke_async)
    module.DEFINITION.outputSchema = {'type': 'object', 'required': ['outcome']}
    return finished


@pytest.fixture
def wire(adapter, loopback, fx):
    client = loopback[0]
    finished = adapter

    def initialize(version, capabilities, key=None):
        headers = {'Authorization': f'Bearer {key or fx.secret}', 'Accept': 'application/json, text/event-stream'}
        response = _post(client, headers, 'initialize', params={'protocolVersion': version, 'capabilities': capabilities,
                                                               'clientInfo': {'name': 'fixture', 'version': '1'}})
        negotiated = _result(response)['protocolVersion']
        assert negotiated == version
        sid = response.headers['mcp-session-id']
        headers.update({'MCP-Protocol-Version': negotiated, 'MCP-Session-Id': sid})
        assert _post(client, headers, 'notifications/initialized', id=None).status_code == 202
        return headers

    return client, initialize, finished


_ids = count(100)
_CALL = {'jsonrpc': '2.0', 'id': 42, 'method': 'tools/call', 'params': {'name': 'mate_update_trips', 'arguments': {'action': 'delete'}}}


def _call(client, headers, **options):
    result = _result(_post(client, headers, 'tools/call', id=next(_ids), params={'name': 'mate_update_trips', 'arguments': {'action': 'delete', **options}}))
    data = result['structuredContent']
    if 'confirmation_token' in data:
        assert data['confirmation_token'] not in json.dumps(result['content'])
    return data


@pytest.mark.parametrize('version', ['2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25'])
def test_omission_and_ineligible_continuations(wire, fx, version):
    client, initialize, _ = wire
    headers = initialize(version, {})
    assert 'mate_update_trips' in json.dumps(_result(_post(client, headers, 'tools/list', id=next(_ids))))
    response = _call(client, headers)
    assert response['outcome'] == 'confirmation_required'
    token = response['confirmation_token']
    _, only = create_token(fx.store, 'restricted', {'edit'}, elicitation_only=True)
    restricted = initialize(version, {}, only)
    assert _call(client, restricted) == {'code': 'forbidden'}
    assert _call(client, restricted, confirmation_token=token) == {'code': 'forbidden'}
    for declaration in ({}, {'form': {}}, {'url': {}}, None):
        other = initialize(version, {'elicitation': declaration})
        assert _call(client, other, confirmation_token=token) == {'code': 'forbidden'}
        if confirm.mode_for(version, {'elicitation': declaration}) == 'deny':
            assert _call(client, other) == {'code': 'forbidden'}
    assert not fx.writes
    assert _call(client, headers, confirmation_token=token) == {'outcome': 'done'}
    assert len(fx.writes) == 1


@pytest.mark.parametrize(('version', 'declaration'), [('2025-06-18', {}), ('2025-11-25', {}),
                                                      ('2025-11-25', {'form': {}}),
                                                      ('2025-11-25', {'form': {}, 'url': {}})])
@pytest.mark.parametrize('action', ['accept', 'decline', 'cancel', 'malformed', 'disconnect'])
def test_correlated_sdk_frame(wire, fx, version, declaration, action):
    client, initialize, finished = wire
    _, key = create_token(fx.store, 'restricted', {'edit'}, elicitation_only=True)
    headers = initialize(version, {'elicitation': declaration}, key)
    with client.stream('POST', '/mcp', headers=headers, json=_CALL) as stream:
        lines = stream.iter_lines()
        event = _next_event(lines)
        assert event['method'] == 'elicitation/create' and type(event['id']) is int
        params = event['params']
        if version == '2025-11-25':
            assert params.pop('mode') == 'form'
        assert set(params) == {'message', 'requestedSchema'}
        assert params['requestedSchema'] == {'type': 'object', 'properties': {}}
        assert json.loads(params['message']) == {'summary': 'Change one synthetic record', 'target': TARGET,
                                                'preview': {'version': 1}}
        answer = _elicitation_answer(event)
        assert client.post('/mcp', headers=headers, json={**answer, 'id': event['id'] + 1}).status_code == 400
        assert not fx.writes
        if action != 'disconnect':
            answer['result']['action'] = action
            assert client.post('/mcp', headers=headers, json=answer).status_code == 202
            result = _next_event(lines)['result']['structuredContent']
            assert result == {'outcome': 'done' if action == 'accept' else 'cancelled'}
    assert finished.wait(4)
    assert len(fx.writes) == (1 if action == 'accept' else 0)
    assert fx.events()[-1][0] == {'accept': 'operation', 'decline': 'decline'}.get(action, 'cancel')
    assert client.post('/mcp', headers=headers, json=answer).status_code in (400, 404)


@pytest.mark.parametrize('mode', ['form', 'token'])
@pytest.mark.parametrize('started', [False, True])
def test_connected_sdk_responder_cancel_before_or_after_start(wire, fx, monkeypatch, mode, started):
    client, initialize, finished = wire
    headers = initialize('2025-11-25', {'elicitation': {}} if mode == 'form' else {})
    args = {}
    if mode == 'token':
        args['confirmation_token'] = _call(client, headers)['confirmation_token']
        finished.clear()
    reached, release = Event(), Event()

    def barrier():
        reached.set()
        assert release.wait(5)

    if started:
        original = fx.enter

        def enter(effect):
            work = original(effect)

            def finish():
                barrier()
                return work()
            return finish

        fx.enter = enter
    else:
        prepare = confirm._Call.prepare

        def pause(call, approval):
            ready = prepare(call, approval)
            barrier()
            return ready

        monkeypatch.setattr(confirm._Call, 'prepare', pause)
    call = {**_CALL, 'params': {'name': 'mate_update_trips', 'arguments': {'action': 'delete', **args}}}
    with client.stream('POST', '/mcp', headers=headers, json=call) as stream:
        lines = stream.iter_lines()
        try:
            if mode == 'form':
                answer = _elicitation_answer(_next_event(lines))
                assert client.post('/mcp', headers=headers, json=answer).status_code == 202
            assert reached.wait(4)
            assert _post(client, headers, 'notifications/cancelled', id=None, params={'requestId': 42}).status_code == 202
            frame = _next_event(lines)
            assert frame['id'] == 42 and 'error' in frame
        finally:
            release.set()
        assert finished.wait(4)
    assert len(fx.writes) == int(started)
    assert fx.events()[-1] == (('operation', 'done') if started else ('no_start', 'cancelled'))


def test_rule_changed_and_restored_invalidates_pending_approval(wire, loopback, fx):
    client, initialize, _ = wire
    headers = initialize('2025-11-25', {})
    token = _call(client, headers)['confirmation_token']
    config = loopback[1]
    original = config.read_text()
    config.write_text(original + '[confirm]\n"update_trips.delete"=false\n')
    _result(_post(client, headers, 'tools/list', id=next(_ids)))
    config.write_text(original)
    assert _call(client, headers, confirmation_token=token) == {'code': 'conflict'}
    assert not fx.writes


def test_audit_through_normal_server(loopback):
    from test_pr01_transport import _handshake

    client, config, store, _, secret, *_ = loopback
    config.write_text('enabled=true\ncontrol_enabled=true\nallowed_hosts=["127.0.0.1"]\n')
    _, key = create_token(store, 'auditor', {'admin'})
    params = {'name': 'mate_get_audit_log', 'arguments': {'limit': 1}}
    for bearer in (secret, key):
        headers = _handshake(client, bearer)
        tools = _result(_post(client, headers, 'tools/list', id=next(_ids)))['tools']
        assert any(t['name'] == params['name'] for t in tools) == (bearer == key)
        data = _result(_post(client, headers, 'tools/call', id=next(_ids), params=params))['structuredContent']
        if bearer == key:
            assert data['outcome'] == 'done' and isinstance(data['items'], list)
        else:
            assert data == {'code': 'forbidden'}


def test_audit_cursor_stays_structured(loopback):
    from test_pr01_transport import _handshake

    client, config, store, *_ = loopback
    config.write_text('enabled=true\ncontrol_enabled=true\nallowed_hosts=["127.0.0.1"]\n')
    _, key = create_token(store, 'auditor', {'admin'})
    with store.connect() as db:
        db.executemany("INSERT INTO audit (agent,at,operation,summary,outcome) VALUES ('agent',?,'list_vehicles','x','done')",
                       [(101,), (102,)])
    headers = _handshake(client, key)
    params = {'name': 'mate_get_audit_log', 'arguments': {'limit': 1}}
    response = _result(_post(client, headers, 'tools/call', id=next(_ids), params=params))
    assert response['structuredContent']['next_cursor'] not in json.dumps(response['content'])
