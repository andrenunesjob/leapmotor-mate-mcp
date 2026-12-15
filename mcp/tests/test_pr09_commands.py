"""Authenticated native writes and local-only receipt queries with the picker on another car."""
import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

import command_client
import db_reader
import main
import ui_command_access
from cloud_access_fixture import ABILITIES
from fakes.providers import CloudReceipts
from mate_mcp import commands, confirm
from mate_mcp.auth import Credential
from mate_mcp.entry import ForkApp
from mate_mcp.fingerprint import fingerprint
from mate_mcp.results import Outcome, ToolError
from mate_mcp.tokens import authenticate, create_token, revoke_token, token_digest
from mate_mcp.vehicles import Vehicles
from test_pr01_targeting import native
from test_pr01_transport import _handshake, _post, _result


@pytest.fixture
def cars(native, tmp_path, monkeypatch):
    folder = tmp_path / 'policy'
    folder.mkdir()
    monkeypatch.setenv('MATE_MCP_DIR', str(folder))
    monkeypatch.delenv('LEAPMOTOR_PIN', raising=False)
    app = ForkApp(Starlette(), folder)
    app.loader.path.write_text('enabled=true\ncontrol_enabled=true\nallowed_hosts=["mate.test"]\n')
    native.seed(app.store)
    vehicles = Vehicles(app.store)
    a, b = [v['vehicle_id'] for v in vehicles.list()[0]]
    key, secret = create_token(app.store, 'test', {'control', 'read'})
    principal = authenticate(app.store, secret)
    scope = {'headers': [(b'host', b'mate.test')], 'client': ('127.0.0.1', 42),
             'mate_mcp.credential': Credential(principal, token_digest(secret)),
             'mate_mcp.session': SimpleNamespace(confirmation_mode='token')}
    session = command_client.LeapmotorSession()
    api = session._api = CloudReceipts('accepted', 'confirmed', 'rejected')
    api.username = api.user_id = 'fixture-a'
    session._vehicles = [SimpleNamespace(vin=vin, car_type=model)
                         for vin, model in zip(native.cloud.vins, ('C10', 'T03'))]
    session._connect = lambda: None
    monkeypatch.setattr(command_client, '_session', session)
    monkeypatch.setattr(command_client, 'command_observer', commands.observe_browser)
    monkeypatch.setattr(main, '_last_command_at', 0)
    monkeypatch.setattr(main, '_command_epoch', 0)
    monkeypatch.setattr(db_reader, 'get_latest_status', lambda: {})
    pins = []

    def invoke(vin):
        pins.append(api.operation_password)
        api.invoke(vin)

    api.find_vehicle = api.lock_vehicle = api.unlock_vehicle = invoke
    for vehicle, pin in zip(session._vehicles, ('1111', '2222')):
        db_reader.set_operate_pin(pin, vehicle.vin)
        native.setting(ui_command_access.snapshot_key(vehicle.vin), json.dumps({
            'account': ui_command_access.account_hash(api.username), 'at': time.time(), 'shared': False,
            'vehicle': {'vin': vehicle.vin, 'carType': vehicle.car_type, 'abilities': ABILITIES}}))

    def send(car=b, operation='send_command.find_car', **options):
        return commands.dispatch(app, scope, principal, operation, car, **options)

    def call(car=b, operation='send_command.unlock', **args):
        gate = confirm.StartGate()
        gate.bind(SimpleNamespace(cancelled=False))
        scope['mate_mcp.exchange'] = SimpleNamespace(start_gate=gate)
        context = SimpleNamespace(request=SimpleNamespace(scope=scope))

        def resolve(_):
            return vehicles.with_local(car, lambda target: confirm.Preview(
                'Synthetic command', (), car, fingerprint([target.binding, target.local_id, operation])))

        return asyncio.run(confirm.run(app, context, operation, car, {}, resolve,
                                       lambda effect: lambda: send(car, operation), **args))

    def history(car=b, command_id=None):
        return vehicles.with_local(car, lambda target: commands.history(app.store, target, command_id))

    return SimpleNamespace(app=app, scope=scope, token_id=key, secret=secret, a=a, b=b, api=api, pins=pins,
                           session=session, send=send, call=call, history=history)


def test_scoped_submission_and_passive_status(cars, native):
    first = cars.send()
    assert first.outcome == Outcome.ACCEPTED_UNCONFIRMED and first.mate_log_id
    assert cars.pins == ['2222'] and cars.api.vins == ['SYNTHETIC_B']
    assert db_reader.get_setting('active_vehicle_vin') == 'SYNTHETIC_A'
    assert not db_reader.get_setting('boost_until_synthetic_b')
    assert cars.send(cars.a).reason == 'cooldown'
    assert cars.history(cars.a)[0]['retry_in'] > 0
    assert cars.history()[0]['outcome'] == 'accepted_unconfirmed'
    db_reader.settle_command(first.mate_log_id, 'car_state_confirmed', 100)
    with TestClient(cars.app, base_url='http://mate.test') as client:
        headers = _handshake(client, cars.secret)
        listed = _result(_post(client, headers, 'tools/list', id=2))
        names = {t['name'] for t in listed['tools']}
        assert 'mate_get_command_status' in names and 'mate_refresh_vehicle' not in names

        def status(car, i):
            return _result(_post(client, headers, 'tools/call', id=i, params={
                'name': 'mate_get_command_status',
                'arguments': {'vehicle_id': car, 'command_id': first.command_id}}))

        reply = status(cars.b, 3)
        assert not reply['isError'] and reply['structuredContent']['items'][0]['outcome'] == 'confirmed'
        assert 'SYNTHETIC' not in json.dumps(reply)
        assert status(cars.a, 4)['structuredContent'] == {'code': 'not_found'}
    with sqlite3.connect(native.path) as db:
        db.execute("UPDATE command_log SET ts='reused', outcome='rejected'")
    assert cars.history()[0]['outcome'] == 'accepted_unconfirmed'
    assert not native.cloud.calls and len(cars.api.vins) == 1


def test_browser_picker_moves_while_sending(cars, native, monkeypatch):
    real = cars.api.find_vehicle

    def change(vin):
        native.setting('active_vehicle_vin', 'SYNTHETIC_B')
        real(vin)

    cars.api.find_vehicle = change
    verify = []
    monkeypatch.setattr(main, '_post_command_refresh', lambda *args, **kw: verify.append(kw))
    with TestClient(main.app) as client:
        response = client.post('/api/command/find_car', headers={'Accept': 'application/json'})
    assert response.json()['status'] == 'accepted_unconfirmed'
    assert cars.pins == ['1111'] and cars.api.vins == ['SYNTHETIC_A']
    assert not cars.history()
    item, = cars.history(cars.a)
    assert item['source'] == 'browser' and item['mate_log_id'] == verify[0]['log_id']
    assert verify[0]['vin'] == 'SYNTHETIC_A'
    assert cars.send().reason == 'cooldown'


@pytest.mark.parametrize('change', ['member', 'account', 'switch', 'revoked'])
def test_change_after_preview_sends_nothing(cars, native, change):
    token = cars.call().structuredContent['confirmation_token']
    if change == 'member':
        native.cloud.vins.pop()
        native.seed(cars.app.store)
    elif change == 'account':
        native.setting('leapmotor_user', 'other')
        native.proof(user='other')
    elif change == 'switch':
        cars.app.loader.path.write_text('enabled=true\nallowed_hosts=["mate.test"]')
    else:
        revoke_token(cars.app.store, cars.token_id)
    assert cars.call(confirmation_token=token).isError
    assert not cars.api.vins


def test_refusal_code_is_an_outcome_and_audit_links_to_one_row(cars):
    cars.api.outcomes.clear()
    cars.api.outcomes.append('rejected')
    token = cars.call().structuredContent['confirmation_token']
    reply = cars.call(confirmation_token=token)
    assert not reply.isError
    data = reply.structuredContent
    assert data['outcome'] == 'refused' and data['code'] == 40
    assert cars.history()[0]['outcome'] == 'refused'
    with cars.app.store.connect() as db:
        assert tuple(db.execute("SELECT outcome,mate_log_id FROM audit WHERE event='operation'").fetchone()) == (
            'refused', data['mate_log_id'])
    assert cars.call(confirmation_token=token).isError
    with pytest.raises(ToolError, match='unsupported_capability'):
        cars.send(operation='send_command.unlock')
    assert len(cars.api.vins) == 1


@pytest.mark.parametrize('gate', ['driving', 'no_pin', 'contract'])
def test_no_dispatch(cars, gate, monkeypatch):
    if gate == 'driving':
        monkeypatch.setattr(db_reader, 'get_latest_status', lambda: {'gear': 'D', 'speed_kmh': 25})
    elif gate == 'no_pin':
        db_reader.set_operate_pin('', 'SYNTHETIC_B')
    else:
        cars.api.user_id = 'different'
    result = cars.send(operation='send_command.lock')
    assert result.outcome == Outcome.NOT_SENT and result.reason == gate
    assert not cars.api.vins and cars.history()[0]['reason'] == gate


@pytest.mark.parametrize('speed,on,stamp,expected', [
    (0, 0, True, 'accepted_unconfirmed'), (12, 0, True, 'not_sent'),
    (0, 0, False, 'not_sent'), (None, 0, True, 'not_sent')])
def test_native_operating_decision(cars, monkeypatch, speed, on, stamp, expected):
    from test_a_setting_waits_for_the_cars_word import _api
    import api_v2_bridge as bridge

    api = _api(monkeypatch, [])
    api.username = api.user_id = 'fixture-a'
    vehicle = bridge.Vehicle.from_dict({'vin': 'SYNTHETIC_B', 'carType': 'T03', 'abilities': ABILITIES}, False)
    api.get_vehicle_list = lambda: [vehicle]
    api._get_vehicle_raw_status = lambda _: {'data': {'signal': {
        '1319': speed, '1258': on, '1': (time.time()-3600)*1000 if stamp else None}}}
    cars.session._api = api
    reply = cars.send()
    assert reply.outcome == expected
    assert len([p for p, _ in api.sent if p == bridge.CONTROL_PATH]) == int(expected != 'not_sent')
    if expected == 'not_sent':
        assert reply.reason == 'contract' and not api.sent


def test_native_missing_pin_stays_a_refusal(cars):
    db_reader.set_operate_pin('', 'SYNTHETIC_A')
    ok, _, call = command_client.dispatch('SYNTHETIC_A', command_client.find_car)
    assert not ok and call.blocked == 'no_pin'
    assert commands._log(call.vin, call.log_id)['outcome'] == 'rejected'
    assert not cars.api.vins


def test_browser_and_mcp_keep_call_local_receipts(cars, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    logged, release = Event(), Event()
    log = db_reader.log_command

    def pause_log(*args, **kwargs):
        if kwargs['vin'] == 'SYNTHETIC_B':
            logged.set()
            assert release.wait(5)
        return log(*args, **kwargs)

    monkeypatch.setattr(db_reader, 'log_command', pause_log)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(cars.send)
        try:
            assert logged.wait(5)
            ok, _, browser = command_client.dispatch('SYNTHETIC_A', command_client.find_car)
            assert ok and browser.receipt.outcome == 'confirmed'
        finally:
            release.set()
        result = pending.result()
    assert result.outcome == Outcome.ACCEPTED_UNCONFIRMED
    assert cars.pins == ['2222', '1111']
    assert cars.history()[0]['mate_log_id'] == result.mate_log_id != browser.log_id
    assert cars.history(cars.a)[0]['mate_log_id'] == browser.log_id


@pytest.mark.parametrize('change', ['account', 'epoch', 'vin', 'none'])
def test_browser_readback_requires_same_account_epoch_and_vin(cars, native, monkeypatch, change):
    result = cars.send()
    account = (cars.api.username, cars.api.user_id)

    def read(vin, **options):
        assert options['account'] == account
        if change == 'account':
            native.setting('leapmotor_user', 'different')
        elif change == 'epoch':
            main._command_epoch += 1
        return {'1938': 1}

    monkeypatch.setattr(command_client, 'get_fresh_signals', read)
    monkeypatch.setattr(db_reader, 'save_fresh_signals', lambda *args: None)
    vin = 'SYNTHETIC_A' if change == 'vin' else 'SYNTHETIC_B'
    main._post_command_refresh({'climate_on': True}, main._command_epoch, delay=0, vin=vin,
                               account=account, log_id=result.mate_log_id)
    row = commands._log('SYNTHETIC_B', result.mate_log_id)
    assert row['outcome'] == ('car_state_confirmed' if change == 'none' else 'accepted_unconfirmed')


def test_status_is_bounded_and_can_still_address_old_receipt(cars):
    first = cars.send()
    for _ in range(20):
        assert cars.send().reason == 'cooldown'
    items = cars.history()
    assert len(items) == 20 and all(item['reason'] == 'cooldown' for item in items)
    assert cars.history(command_id=first.command_id)[0]['outcome'] == 'accepted_unconfirmed'
    assert len(cars.api.vins) == 1


def test_revocation_during_native_pin_check_prevents_submission(cars, monkeypatch):
    from test_a_setting_waits_for_the_cars_word import _api
    import api_v2_bridge as bridge

    api = _api(monkeypatch, [])
    api.username = api.user_id = 'fixture-a'
    vehicle = bridge.Vehicle.from_dict({'vin': 'SYNTHETIC_B', 'carType': 'T03', 'abilities': ABILITIES}, False)
    api.get_vehicle_list = lambda: [vehicle]
    wire = api._wire

    def revoke(origin, path, body, **kwargs):
        reply = wire(origin, path, body, **kwargs)
        if path == bridge.VERIFY_PATH:
            revoke_token(cars.app.store, cars.token_id)
        return reply

    api._wire = revoke
    cars.session._api = api
    result = cars.send()
    assert result.outcome == Outcome.NOT_SENT and result.reason == 'contract'
    assert [path for path, _ in api.sent] == [bridge.VERIFY_PATH]
    assert cars.history()[0]['outcome'] == 'not_sent'


def test_nested_dispatch_restores_outer_target_after_exception():
    def fail():
        assert command_client._dispatch.call.vin == 'SYNTHETIC_B'
        raise ValueError('rejected')

    def outer():
        with pytest.raises(ValueError, match='rejected'):
            command_client.dispatch('SYNTHETIC_B', fail)
        assert command_client._dispatch.call.vin == 'SYNTHETIC_A'
        return True, ''

    command_client.dispatch('SYNTHETIC_A', outer)
    assert command_client._dispatch.call is None
