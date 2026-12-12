"""Exercise SDK request serialization, correlation and reservation with test-only ports."""

import json
from threading import Event

import pytest
from mcp import types

from mate_mcp import confirm
from mate_mcp.fingerprint import fingerprint
from mate_mcp.server import MateServer
from mate_mcp.tokens import create_token
from test_pr01_socket import _elicitation_answer, _next_event, loopback
from test_pr01_transport import _post, _result
from test_pr06_confirmation import OP, TARGET, fx


@pytest.fixture
def adapter(fx, monkeypatch):
    original = MateServer._call
    declarations = {}
    finished = Event()

    async def call(server, request):
        if request.params.name != 'test_only':
            return await original(server, request)
        context = server.request_context
        scope = context.request.scope
        session, exchange = scope['mate_mcp.session'], scope['mate_mcp.exchange']
        # Only the test adapter supplies the raw declaration and the cancellation port
        # until the shared admission changes are available.
        session.confirmation_mode = confirm.mode_for(session.version, declarations[session.id])
        exchange.start_gate = confirm.StartGate()
        exchange.start_gate.bind(exchange_responder[exchange])
        fx.reserve_elicitation = server.app.reserve_elicitation
        fx.elicitation_metadata = server.app.elicitation_metadata
        fx.release_elicitation = server.app.release_elicitation

        def resolve(principal):
            return confirm.Preview('Change one synthetic record', (confirm.Value('version', fx.version, 'public'),),
                                   TARGET, fingerprint(fx.version))

        try:
            result = await confirm.run(fx, context, OP, TARGET, {}, resolve, fx.enter, **(request.params.arguments or {}))
            return types.ServerResult(result)
        finally:
            finished.set()

    exchange_responder = {}
    handle = MateServer._handle_message

    async def bind(server, message, *args, **kwargs):
        context = getattr(getattr(message, 'message_metadata', None), 'request_context', None)
        exchange = context.scope.get('mate_mcp.exchange') if context is not None else None
        if exchange is not None:
            exchange_responder[exchange] = message
        return await handle(server, message, *args, **kwargs)

    monkeypatch.setattr(MateServer, '_call', call)
    monkeypatch.setattr(MateServer, '_handle_message', bind)
    return declarations, finished


@pytest.fixture
def wire(adapter, loopback, fx):
    client = loopback[0]
    declarations, finished = adapter

    def initialize(version, capabilities, key=None):
        headers = {'Authorization': f'Bearer {key or fx.secret}', 'Accept': 'application/json, text/event-stream'}
        response = _post(client, headers, 'initialize', params={'protocolVersion': version, 'capabilities': capabilities,
                                                               'clientInfo': {'name': 'fixture', 'version': '1'}})
        negotiated = _result(response)['protocolVersion']
        assert negotiated == version
        sid = response.headers['mcp-session-id']
        declarations[sid] = capabilities
        headers.update({'MCP-Protocol-Version': negotiated, 'MCP-Session-Id': sid})
        assert _post(client, headers, 'notifications/initialized', id=None).status_code == 202
        return headers

    return client, initialize, finished


_CALL = {'jsonrpc': '2.0', 'id': 42, 'method': 'tools/call', 'params': {'name': 'test_only'}}


def _call(client, headers, **options):
    result = _result(_post(client, headers, 'tools/call', id=41, params={'name': 'test_only', 'arguments': options}))
    data = result['structuredContent']
    if 'confirmation_token' in data:
        assert data['confirmation_token'] not in json.dumps(result['content'])
    return data


@pytest.mark.parametrize('version', ['2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25'])
def test_omission_and_ineligible_continuations(wire, fx, version):
    client, initialize, _ = wire
    headers = initialize(version, {})
    assert 'test_only' not in json.dumps(_result(_post(client, headers, 'tools/list')))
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
    call = {**_CALL, 'params': {'name': 'test_only', 'arguments': args}}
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
