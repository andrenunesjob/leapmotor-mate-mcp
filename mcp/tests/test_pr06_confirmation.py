import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
from mcp import types

from mate_mcp import confirm
from mate_mcp.auth import Credential
from mate_mcp.config import Config
from mate_mcp.fingerprint import fingerprint
from mate_mcp.results import Error, Outcome, ToolError
from mate_mcp.store import Store
from mate_mcp.tokens import authenticate_digest, create_token, revoke_token, rotate_token, token_digest


OP = 'update_trips.delete'
TARGET = 'v_' + 'a' * 32


@pytest.mark.parametrize('version', ['2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25'])
def test_original_capability_is_classified_before_sdk_defaults(version):
    assert confirm.mode_for(version, {}) == 'token'
    for value in (None, [], False, {'form': None}, {'url': {}}, {'other': {}}, {'form': {}, 'url': None}):
        assert confirm.mode_for(version, {'elicitation': value}) == 'deny'
    empty = {'2025-06-18': 'legacy', '2025-11-25': 'form'}.get(version, 'deny')
    assert confirm.mode_for(version, {'elicitation': {}}) == empty
    for declaration in ({'form': {}}, {'form': {}, 'url': {}}):
        expected = 'form' if version == '2025-11-25' else 'deny'
        assert confirm.mode_for(version, {'elicitation': declaration}) == expected
    assert confirm.mode_for('unknown', {}) == 'deny'


class Fixture:
    """Synthetic record and test ports for the coordinator-owned transaction and policy hooks."""

    def __init__(self, path):
        self.store = Store(path)
        self.token_id, self.secret = create_token(self.store, 'agent', {'edit'})
        self.version = 1
        self.writes = []
        self.frames = []
        self.action = 'accept'
        self.reserved = 0
        self.clock = 10
        self.policy = Config(enabled=True)
        self.generations = {OP: 0}
        self.loader = self
        self.after_prompt = lambda: None

    def authorize_context(self, scope, *, db=None):
        principal = authenticate_digest(self.store, scope['mate_mcp.credential'].digest, db=db)
        if not principal or not self.policy.enabled:
            raise ToolError(Error.FORBIDDEN)
        return replace(self.policy, rule_generation=self.generations.copy()), principal

    @contextmanager
    def guard(self, config, operation):
        if self.generations[operation] != config.rule_generation[operation]:
            raise ToolError(Error.CONFLICT)
        yield

    def reserve_elicitation(self, scope):
        self.reserved += 1

    def release_elicitation(self, scope):
        self.reserved -= 1

    def elicitation_metadata(self, request_id):
        return request_id

    async def send_request(self, request, result_type, **kwargs):
        self.frames.append(request.model_dump(by_alias=True, mode='json', exclude_none=True))
        assert self.reserved == 1 and not self.writes
        self.after_prompt()
        return types.ElicitResult(action=self.action, content={'value': 99})

    def enter(self, preview):
        def finish():
            self.writes.append(preview)
            return Outcome.DONE
        return finish

    def call(self, mode='token', *, key=None, target=TARGET, value=2, gate=None, operation=OP, **options):
        digest = token_digest(key or self.secret)
        if gate is None:
            gate = confirm.StartGate()
            gate.bind(SimpleNamespace(cancelled=False))
        scope = {'mate_mcp.session': SimpleNamespace(confirmation_mode=mode),
                 'mate_mcp.exchange': SimpleNamespace(start_gate=gate),
                 'mate_mcp.credential': Credential(authenticate_digest(self.store, digest), digest)}
        context = SimpleNamespace(request=SimpleNamespace(scope=scope), session=self, request_id=5)

        def resolve(principal):
            return confirm.Preview('Change one synthetic record', (
                confirm.Value('value', int(value), 'public'), confirm.Value('version', self.version, 'public'),
                confirm.Value('note', 'private note', 'record_text'), confirm.Value('place', 'private place', 'location'),
                confirm.Value('password', 'synthetic secret', 'secret'),
            ), target, fingerprint([self.version, int(value)]))

        response = asyncio.run(confirm.run(self, context, operation, target, {'value': int(value)}, resolve, self.enter, **options))
        assert self.reserved == 0
        if 'confirmation_token' in response.structuredContent:
            assert response.structuredContent['confirmation_token'] not in response.content[0].text
        return response.structuredContent

    def events(self):
        with self.store.connect() as db:
            return list(map(tuple, db.execute('SELECT event, outcome FROM audit ORDER BY id')))


@pytest.fixture
def fx(tmp_path, monkeypatch):
    fixture = Fixture(tmp_path)
    monkeypatch.setattr(confirm, 'monotonic', lambda: fixture.clock)
    return fixture


def test_concurrent_redemption_is_single_use(fx):
    preview = fx.call(value='02')
    assert not fx.writes and preview['outcome'] == 'confirmation_required'
    token = preview['confirmation_token']
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda _: fx.call(confirmation_token=token), range(2)))
    assert {'outcome': 'done'} in replies and {'code': 'invalid_argument'} in replies
    assert len(fx.writes) == 1 and fx.writes[0].values[0].value == 2
    assert [event for event, _ in fx.events()] == ['request', 'token_use', 'operation']
    for private in (token, fx.secret, 'private note', 'private place', 'synthetic secret'):
        assert private.encode() not in fx.store.path.read_bytes()


@pytest.mark.parametrize('mode', ['legacy', 'form'])
def test_form_only_uses_original_effect_and_matches_safe_preview(fx, mode):
    token = fx.call()
    assert fx.call(mode) == {'outcome': 'done'}
    assert len(fx.writes) == 1 and fx.writes[0].values[0].value == 2
    params = fx.frames[0]['params']
    assert set(params) == {'message', 'requestedSchema'} | ({'mode'} if mode == 'form' else set())
    assert params['requestedSchema'] == {'type': 'object', 'properties': {}}
    assert json.loads(params['message']) == {k: token[k] for k in ('summary', 'preview', 'target')}
    assert token['preview'] == {'password': 'value hidden', 'value': 2, 'version': 1}
    assert [event for event, _ in fx.events()] == ['request', 'request', 'accept', 'operation']


@pytest.mark.parametrize('mode', ['token', 'form'])
def test_changed_effect_requires_another_decision(fx, mode):
    if mode == 'token':
        old = fx.call()['confirmation_token']
        fx.version += 1
        result = fx.call(confirmation_token=old)
        assert result['confirmation_token'] != old
        assert fx.call(confirmation_token=old) == {'code': 'invalid_argument'}
    else:
        fx.after_prompt = lambda: setattr(fx, 'version', 2)
        result = fx.call(mode)
        assert 'confirmation_token' not in result
        assert fx.events()[-2:] == [('accept', 'done'), ('no_start', 'conflict')]
    assert result['code'] == 'conflict' and result['preview']['version'] == 2 and not fx.writes


@pytest.mark.parametrize('mode', ['legacy', 'form'])
@pytest.mark.parametrize(('veto', 'code'), [('revocation', 'forbidden'), ('policy', 'conflict'), ('busy', 'not_ready')])
def test_accept_is_audited_even_when_dispatch_is_blocked(fx, mode, veto, code, monkeypatch):
    def during_prompt():
        if veto == 'revocation':
            revoke_token(fx.store, fx.token_id)
        elif veto == 'policy':
            fx.generations[OP] += 1
        else:
            monkeypatch.setattr(confirm, '_LOCK', SimpleNamespace(acquire=lambda timeout: False))

    fx.after_prompt = during_prompt
    assert fx.call(mode) == {'code': code}
    assert not fx.writes
    assert fx.events() == [('request', 'confirmation_required'), ('accept', 'done'), ('no_start', code)]


@pytest.mark.parametrize('mode', ['form', 'legacy'])
@pytest.mark.parametrize('decision', ['decline', 'cancel', 'invalid', 'expired', 'failed'])
def test_prompt_non_accept_never_downgrades(fx, mode, decision):
    def fail():
        raise TimeoutError

    if decision == 'expired':
        fx.after_prompt = lambda: setattr(fx, 'clock', 310)
    elif decision == 'failed':
        fx.after_prompt = fail
    else:
        fx.action = decision
    assert fx.call(mode) == {'outcome': 'cancelled'}
    assert not fx.writes and fx.events()[-1] == ('decline' if decision == 'decline' else 'cancel', 'cancelled')


def test_token_binds_agent_credential_target_operation_inputs_and_clock(fx):
    token = fx.call()['confirmation_token']
    for label in ('agent', 'other'):
        _, key = create_token(fx.store, label, {'edit'})
        assert fx.call(key=key, confirmation_token=token) == {'code': 'invalid_argument'}
    for args in [{'operation': 'update_trips.merge'}, {'operation': 'update_charges.delete'}, {'target': 'instance'}]:
        assert fx.call(**args, confirmation_token=token) == {'code': 'invalid_argument'}
    for mode in ('form', 'legacy', 'deny'):
        assert fx.call(mode, confirmation_token=token) == {'code': 'forbidden'}
    assert fx.call('deny') == {'code': 'forbidden'}
    assert not fx.frames
    changed = fx.call(value=4, confirmation_token=token)
    assert changed['code'] == 'conflict' and changed['preview']['value'] == 4
    assert fx.call(confirmation_token=token) == {'code': 'invalid_argument'}
    fx.clock = 310
    assert fx.call(value=4, confirmation_token=changed['confirmation_token']) == {'code': 'invalid_argument'}
    assert not fx.writes


def test_eligibility_and_scope_projection(fx):
    _, key = create_token(fx.store, 'reader', {'edit', 'record_text', 'location'}, elicitation_only=True)
    assert fx.call(key=key) == {'code': 'forbidden'}
    assert fx.call(key=key, confirmation_token=fx.call()['confirmation_token']) == {'code': 'forbidden'}
    assert fx.call('form', key=key) == {'outcome': 'done'}
    values = json.loads(fx.frames[0]['params']['message'])['preview']
    assert values['place'] == 'private place' and values['note'] == 'private note'
    assert values['password'] == 'value hidden'


def test_rule_relaxation_never_turns_continuation_into_ordinary_call(fx):
    token = fx.call()['confirmation_token']
    fx.policy = Config(enabled=True, confirm={OP: False})
    fx.generations[OP] += 1
    assert fx.call(confirmation_token=token) == {'code': 'conflict'}
    for supplied in (None, '', False, 'invalid'):
        assert fx.call(confirmation_token=supplied) == {'code': 'invalid_argument'}
    assert not fx.writes
    assert fx.call() == {'outcome': 'done'}
    assert len(fx.writes) == 1 and not fx.frames


def test_generations_follow_effective_rules_not_file_edits():
    rules = confirm.RuleGenerations()
    first = rules.observe(Config(enabled=True))
    unrelated = rules.observe(Config(enabled=True, confirm={OP: True, 'list_vehicles': True}))
    assert unrelated[OP] == first[OP] and unrelated['list_vehicles'] != first['list_vehicles']
    relaxed = rules.observe(Config(enabled=True, confirm={OP: False}))
    restored = rules.observe(Config(enabled=True))
    assert first[OP] < relaxed[OP] < restored[OP]
    rules.observe(None)
    assert rules.observe(Config(enabled=True))[OP] > restored[OP]
    with pytest.raises(TypeError):
        first[OP] = 100


@pytest.mark.parametrize('mode', ['form', 'token'])
def test_credential_expiry_at_entry_not_only_at_query(fx, mode, monkeypatch):
    deadline = 4_000_000_000
    with fx.store.connect() as db:
        db.execute('UPDATE tokens SET expires_at=?', (deadline,))
    args = {'confirmation_token': fx.call()['confirmation_token']} if mode == 'token' else {}
    monkeypatch.setattr(confirm, 'time', lambda: deadline)
    assert fx.call(mode, **args) == {'code': 'forbidden'}
    assert not fx.writes and fx.events()[-1][0] == 'no_start'


@pytest.mark.parametrize('mode', ['form', 'token'])
@pytest.mark.parametrize('veto', ['rotation', 'revocation', 'cancel', 'deadline'])
def test_before_first_reservation(fx, mode, veto, monkeypatch):
    args = {'confirmation_token': fx.call()['confirmation_token']} if mode == 'token' else {}
    prepare = confirm._Call.prepare

    def before(call, approval):
        if veto == 'rotation':
            fx.secret = rotate_token(fx.store, fx.token_id)
        elif veto == 'revocation':
            revoke_token(fx.store, fx.token_id)
        elif veto == 'cancel':
            call.gate.cancel()
        else:
            fx.clock = 310
        return prepare(call, approval)

    monkeypatch.setattr(confirm._Call, 'prepare', before)
    result = fx.call(mode, **args)
    assert not fx.writes
    if veto in ('rotation', 'revocation'):
        assert result == {'code': 'forbidden'}
    elif veto == 'deadline' and mode == 'token':
        assert result == {'code': 'invalid_argument'}
    else:
        assert result == {'outcome': 'cancelled'}
        assert fx.events()[-1] == ('cancel', 'cancelled')
    if veto in ('cancel', 'rotation') and mode == 'token':
        monkeypatch.setattr(confirm._Call, 'prepare', prepare)
        assert fx.call(**args) == {'code': 'invalid_argument'}


@pytest.mark.parametrize('mode', ['form', 'token'])
def test_cancel_inside_audit_commit(fx, mode, monkeypatch):
    args = {'confirmation_token': fx.call()['confirmation_token']} if mode == 'token' else {}
    gate = confirm.StartGate()
    gate.bind(SimpleNamespace(cancelled=False))
    connect = fx.store.connect

    @contextmanager
    def cancelling_commit():
        with connect() as db:
            def commit():
                gate.cancel()
                db.commit()
            yield SimpleNamespace(execute=db.execute, commit=commit)

    monkeypatch.setattr(fx.store, 'connect', cancelling_commit)
    assert fx.call(mode, gate=gate, **args) == {'outcome': 'cancelled'}
    assert not fx.writes and fx.events()[-1] == ('no_start', 'cancelled')
    if mode == 'token':
        assert fx.call(**args) == {'code': 'invalid_argument'}


def test_rows_bounded_and_restart_invalidates_all_issuers(fx, monkeypatch):
    for _ in range(32):
        token = fx.call()['confirmation_token']
    assert fx.call()['code'] == 'rate_limited'
    monkeypatch.setattr(confirm, '_GENERATION', b'x' * 16)
    assert fx.call(confirmation_token=token) == {'code': 'invalid_argument'}
    assert fx.call()['outcome'] == 'confirmation_required'
    with fx.store.connect() as db:
        assert db.execute('SELECT count(*) FROM pending_confirmations').fetchone()[0] == 1


@pytest.mark.parametrize('mode', ['form', 'token'])
@pytest.mark.parametrize('which', ['rotation', 'revocation', 'disabled', 'lost_scope', 'expiry', 'rule_revert',
                                   'deadline', 'effect', 'cancel', 'responder', 'unrelated'])
def test_after_commit_before_entry(fx, mode, which, monkeypatch):
    gate = confirm.StartGate()
    responder = SimpleNamespace(cancelled=False)
    gate.bind(responder)
    args = {'confirmation_token': fx.call()['confirmation_token']} if mode == 'token' else {}
    prepare = confirm._Call.prepare
    observed = []

    def between(call, approval):
        result = prepare(call, approval)
        observed.append(fx.events()[-1][0])
        if which == 'rotation':
            fx.secret = rotate_token(fx.store, fx.token_id)
        elif which == 'revocation':
            revoke_token(fx.store, fx.token_id)
        elif which == 'disabled':
            fx.policy = Config()
        elif which == 'lost_scope':
            with fx.store.connect() as db:
                db.execute("UPDATE tokens SET scopes='read'")
        elif which == 'expiry':
            with fx.store.connect() as db:
                db.execute('UPDATE tokens SET expires_at=1')
        elif which == 'rule_revert':
            fx.generations[OP] += 2
        elif which == 'deadline':
            fx.clock = 310
        elif which == 'effect':
            fx.version += 1
        elif which == 'cancel':
            gate.cancel()
        elif which == 'responder':
            responder.cancelled = True
        else:
            fx.policy = Config(enabled=True, confirm={'get_audit_log': True})
            confirm.StartGate().cancel()
        return result

    monkeypatch.setattr(confirm._Call, 'prepare', between)
    response = fx.call(mode, gate=gate, **args)
    assert observed == ['accept' if mode == 'form' else 'token_use']
    if which == 'unrelated':
        assert len(fx.writes) == 1 and response == {'outcome': 'done'}
        return
    assert not gate.started and not fx.writes and ('operation', 'done') not in fx.events()
    assert 'no_start' in [event for event, _ in fx.events()]
    if which == 'effect':
        assert response['code'] == 'conflict' and response['preview']['version'] == 2
        assert ('confirmation_token' in response) == (mode == 'token')
    elif which in ('cancel', 'responder') or which == 'deadline' and mode == 'form':
        assert response == {'outcome': 'cancelled'}
    else:
        code = {'rule_revert': 'conflict', 'deadline': 'invalid_argument'}.get(which, 'forbidden')
        assert response == {'code': code}
    if mode == 'token' and which in ('cancel', 'rotation', 'responder'):
        assert fx.call(**args) == {'code': 'invalid_argument'}


@pytest.mark.parametrize('mode', ['form', 'token'])
def test_before_start_audit_failure_rolls_back(fx, mode):
    args = {'confirmation_token': fx.call()['confirmation_token']} if mode == 'token' else {}
    with fx.store.connect() as db:
        db.execute("CREATE TRIGGER reject_event BEFORE INSERT ON audit WHEN new.event IN ('accept','token_use') "
                   "BEGIN SELECT RAISE(ABORT, 'no audit'); END")
    assert fx.call(mode, **args) == {'code': 'integration_unavailable'}
    assert not fx.writes and [k for k, _ in fx.events()] == ['request']
    with fx.store.connect() as db:
        assert not db.execute("SELECT 1 FROM pending_confirmations WHERE state='spent'").fetchone()


@pytest.mark.parametrize('durable', [True, False])
def test_indeterminate_commit_cannot_be_retried(fx, durable, monkeypatch):
    token = fx.call()['confirmation_token']
    connect = fx.store.connect

    @contextmanager
    def failing_commit():
        with connect() as db:
            def commit():
                if durable:
                    db.commit()
                raise sqlite3.OperationalError('uncertain')
            yield SimpleNamespace(execute=db.execute, commit=commit)

    monkeypatch.setattr(fx.store, 'connect', failing_commit)
    assert fx.call(confirmation_token=token) == {'code': 'integration_unavailable'}
    monkeypatch.setattr(fx.store, 'connect', connect)
    assert fx.call(confirmation_token=token) == {'code': 'invalid_argument'}
    assert not fx.writes and (('token_use', 'done') in fx.events()) == durable


@pytest.mark.parametrize('mode', ['form', 'token'])
@pytest.mark.parametrize('uncertain', [False, True])
def test_after_start_finishes_once_outside_writer(fx, mode, uncertain):
    gate = confirm.StartGate()
    gate.bind(SimpleNamespace(cancelled=False))
    args = {'confirmation_token': fx.call()['confirmation_token']} if mode == 'token' else {}
    evidence = []

    def enter(effect):
        evidence.append((gate.started, fx.events()[-1][0]))
        with sqlite3.connect(fx.store.path, timeout=0) as writer:
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                writer.execute('BEGIN IMMEDIATE')

        def finish():
            gate.cancel()
            fx.secret = rotate_token(fx.store, fx.token_id)
            fx.writes.append(effect)
            if uncertain:
                raise RuntimeError('uncertain')
            return Outcome.DONE
        return finish

    fx.enter = enter
    outcome = 'unknown' if uncertain else 'done'
    assert fx.call(mode, gate=gate, **args) == {'outcome': outcome}
    assert evidence == [(True, 'accept' if mode == 'form' else 'token_use')]
    assert fx.events()[-1] == ('operation', outcome)
    if mode == 'token':
        assert fx.call(**args) == {'code': 'invalid_argument'}
    assert len(fx.writes) == 1


@pytest.mark.parametrize('mode', ['token', 'form'])
@pytest.mark.parametrize('no_write', [True, False])
def test_final_guard_requires_proof_of_no_write(fx, mode, no_write):
    args = {'confirmation_token': fx.call()['confirmation_token']} if mode == 'token' else {}

    def enter(effect):
        def finish():
            if no_write:
                raise confirm.NoWrite(Error.CONFLICT)
            fx.writes.append(effect)
            raise ToolError(Error.CONFLICT)
        return finish

    fx.enter = enter
    expected = {'code': 'conflict'} if no_write else {'outcome': 'unknown'}
    assert fx.call(mode, **args) == expected
    assert fx.events()[-1] == (('no_start', 'conflict') if no_write else ('operation', 'unknown'))
    if mode == 'token':
        assert fx.call(**args) == {'code': 'invalid_argument'}
    assert len(fx.writes) == int(not no_write)
