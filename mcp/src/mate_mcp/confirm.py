"""One confirmation path for normalized record/settings operations.

Resolvers check ownership and return an immutable effect. Executor entry must
only take ownership of that effect, returning bounded synchronous work. It
must not wait, queue or perform I/O until the start guards have been released.
"""

import hmac
import json
import re
import secrets
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from time import monotonic, time
from types import MappingProxyType
from typing import Literal

import anyio
from mcp import types

from . import audit
from .catalog import OPERATIONS
from .config import require_scope
from .fingerprint import fingerprint
from .results import Error, Outcome, ToolError
from .tokens import Principal


_TTL = 300
_LOCK = threading.Lock()
_KEY = secrets.token_bytes(32)
_GENERATION = secrets.token_bytes(16)
_ABSENT = object()
_UNCERTAIN: dict[bytes, float] = {}  # Access only under the effect lock.


@dataclass(frozen=True)
class Value:
    name: str
    value: str | int | float | bool | None = field(repr=False)
    visibility: Literal['public', 'secret', 'location', 'record_text']


@dataclass(frozen=True)
class Preview:
    """Use a static one-line summary and field names, never interpolated inputs."""

    summary: str
    values: tuple[Value, ...]
    target: str
    effect_digest: str = field(repr=False)

    def __post_init__(self):
        if (not self.summary or len(self.summary) > 256 or len(self.summary.splitlines()) != 1
                or not self.summary.isprintable() or not re.fullmatch(r'instance|v_[a-f0-9]{32}', self.target)
                or not re.fullmatch('[a-f0-9]{64}', self.effect_digest)
                or not isinstance(self.values, tuple) or len(self.values) > 100
                or not all(isinstance(v, Value) for v in self.values)
                or len({v.name for v in self.values}) != len(self.values)):
            raise ToolError(Error.INVALID_ARGUMENT)
        for v in self.values:
            if (not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', v.name)
                    or v.visibility not in {'public', 'secret', 'location', 'record_text'}
                    or type(v.value) not in (str, int, float, bool, type(None))):
                raise ToolError(Error.INVALID_ARGUMENT)

    def project(self, scopes):
        values = {v.name: 'value hidden' if v.visibility == 'secret' else v.value for v in self.values
                  if v.visibility in {'public', 'secret'} or v.visibility in scopes}
        payload = {'summary': self.summary, 'preview': values, 'target': self.target}
        if len(json.dumps(payload, allow_nan=False)) > 8192:
            raise ToolError(Error.INVALID_ARGUMENT)
        return payload


@dataclass(frozen=True)
class CommandResult:
    command_id: str
    vehicle_id: str
    operation: str
    outcome: Outcome
    reason: str | None = None
    retry_in: int | None = None
    code: int | None = None
    mate_log_id: int | None = None
    demo: bool = False

    def payload(self):
        data = dict(command_id=self.command_id, vehicle_id=self.vehicle_id,
                    operation=self.operation, outcome=self.outcome.value)
        if self.reason in ('driving', 'cooldown', 'contract', 'no_pin'):
            data['reason'] = self.reason
        for key in ('retry_in', 'code', 'mate_log_id'):
            value = getattr(self, key)
            if type(value) is int:
                data[key] = value
        if self.demo:
            data['demo'] = True
        return data


Resolver = Callable[[Principal], Preview]
Executor = Callable[[Preview], Callable[[], Outcome | CommandResult]]


class RuleGenerations:
    """Owned by ConfigLoader. Observe under its publication lock; None means invalid/unavailable."""

    def __init__(self):
        self._rules = {}
        self._versions = {name: 0 for name in OPERATIONS}

    def observe(self, config):
        rules = {} if config is None else {
            name: config.confirm.get(name, op.confirmation) for name, op in OPERATIONS.items()
        }
        for name in self._versions:
            if rules.get(name) != self._rules.get(name):
                self._versions[name] += 1
        self._rules = rules
        return MappingProxyType(self._versions.copy())


def mode_for(version, capabilities):
    if version not in ('2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25') or not isinstance(capabilities, dict):
        return 'deny'
    if 'elicitation' not in capabilities:
        return 'token'
    declaration = capabilities['elicitation']
    if version == '2025-06-18' and declaration == {}:
        return 'legacy'
    if version == '2025-11-25' and isinstance(declaration, dict):
        if not declaration or ('form' in declaration and declaration.keys() <= {'form', 'url'}
                               and all(isinstance(v, dict) for v in declaration.values())):
            return 'form'
    return 'deny'


class _LegacyForm(types.ServerRequest):
    # SDK 1.30 serializes a default mode even if it wasn't supplied.
    def model_dump(self, **kwargs):
        data = super().model_dump(**kwargs)
        del data['params']['mode']
        return data


class NoWrite(ToolError):
    """Raise only when the executor can prove it made no change or external request."""


class _Cancelled(Exception):
    pass


class StartGate:
    """One per exchange. Bind the SDK responder before running the handler."""

    def __init__(self):
        self._lock = threading.Lock()
        self._responder = None
        self._cancelled = False
        self.started = False

    def bind(self, responder):
        with self._lock:
            self._responder = responder

    def cancel(self):
        with self._lock:
            self._cancelled = True

    def check(self):
        if self._cancelled or self._responder is None or self._responder.cancelled or self.started:
            raise _Cancelled

    def enter(self, deadline, expires, executor, effect, *, fallback):
        with self._lock:
            self.check()
            if expires is not None and time() >= expires:
                raise ToolError(Error.FORBIDDEN)
            if monotonic() >= deadline:
                if fallback:
                    raise ToolError(Error.INVALID_ARGUMENT)
                raise _Cancelled
            self.started = True
            return executor(effect)


def _digest(*parts):
    return hmac.digest(_KEY, fingerprint(parts).encode('ascii'), 'sha256')


@dataclass(frozen=True)
class _Approval:
    inputs: bytes
    effect: bytes
    rule: int
    deadline: float


@contextmanager
def _writer(store):
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        yield db


class _Call:
    def __init__(self, app, context, operation, target, normalized, resolve, executor, token):
        self.app = app
        self.context = context
        self.scope = context.request.scope
        self.gate = self.scope['mate_mcp.exchange'].start_gate
        self.mode = self.scope['mate_mcp.session'].confirmation_mode
        credential = self.scope['mate_mcp.credential']
        self.principal = credential.principal
        if self.principal is None:
            raise ToolError(Error.FORBIDDEN)
        self.issuer = _digest(self.principal.id, self.principal.agent, credential.digest.hex())
        self.operation = operation
        self.target = target
        self.destination = _digest(OPERATIONS[operation].tool.name, operation, target)
        self.inputs = _digest(normalized)
        self.resolve = resolve
        self.executor = executor
        self.token = None
        if token is not _ABSENT:
            if self.mode != 'token' or self.principal.elicitation_only:
                raise ToolError(Error.FORBIDDEN)
            if not isinstance(token, str) or not re.fullmatch('[a-zA-Z0-9_-]{43}', token):
                raise ToolError(Error.INVALID_ARGUMENT)
            self.token = _digest(token)

    def authorize(self, db):
        config, principal = self.app.authorize_context(self.scope, db=db)
        if (config.probe or principal.id != self.principal.id or principal.agent != self.principal.agent
                or self.token and principal.elicitation_only):
            raise ToolError(Error.FORBIDDEN)
        op = OPERATIONS[self.operation]
        require_scope(config, principal.scopes, op.scope)
        return config, principal, config.confirm.get(self.operation, op.confirmation)

    def event(self, db, kind, outcome, log_id=None):
        audit.audit_operation(self.app.store, self.principal, self.operation, outcome,
                              target=self.target, db=db, event=kind, mate_log_id=log_id)

    def record(self, kind, outcome, log_id=None):
        with _writer(self.app.store) as db:
            self.event(db, kind, outcome, log_id)

    def current(self, config, principal, deadline):
        preview = self.resolve(principal)
        if preview.target != self.target:
            raise ToolError(Error.INVALID_ARGUMENT)
        digest = _digest(preview.effect_digest, preview.summary, [(v.name, v.value, v.visibility) for v in preview.values])
        return preview, _Approval(self.inputs, digest, config.rule_generation[self.operation], deadline)

    def issue(self, db, principal, preview, approval):
        now = monotonic()
        db.execute("DELETE FROM pending_confirmations WHERE generation != ? OR deadline <= ? OR state = 'spent'",
                   (_GENERATION, now))
        total, own = db.execute('SELECT count(*), count(*) FILTER (WHERE issuer = ?) FROM pending_confirmations',
                                (self.issuer,)).fetchone()
        if total >= 1024 or own >= 32:
            raise ToolError(Error.RATE_LIMITED, retry_in=1)
        token = secrets.token_urlsafe(32)
        db.execute('INSERT INTO pending_confirmations '
                   '(token, generation, issuer, destination, inputs, effect, rule, deadline) VALUES (?,?,?,?,?,?,?,?)',
                   (_digest(token), _GENERATION, self.issuer, self.destination, approval.inputs, approval.effect,
                    approval.rule, now + _TTL))
        self.event(db, 'request', Outcome.CONFIRMATION_REQUIRED)
        return {**preview.project(principal.scopes), 'confirmation_token': token}

    def initial(self):
        with _writer(self.app.store) as db:
            config, principal, required = self.authorize(db)
            self.gate.check()
            if not required:
                return None, _Approval(self.inputs, b'', config.rule_generation[self.operation], monotonic() + _TTL)
            if self.mode not in ('legacy', 'form', 'token') or self.mode == 'token' and principal.elicitation_only:
                raise ToolError(Error.FORBIDDEN)
            preview, approval = self.current(config, principal, monotonic() + _TTL)
            if self.mode == 'token':
                return {'outcome': Outcome.CONFIRMATION_REQUIRED.value, **self.issue(db, principal, preview, approval)}, None
            self.event(db, 'request', Outcome.CONFIRMATION_REQUIRED)
            return preview.project(principal.scopes), approval

    async def prompt(self, projection, deadline):
        decision = 'cancel'
        reserved = False
        try:
            self.app.reserve_elicitation(self.scope)
            reserved = True
            remaining = deadline - monotonic()
            if remaining > 0:
                request = _LegacyForm if self.mode == 'legacy' else types.ServerRequest
                with anyio.fail_after(remaining):
                    response = await self.context.session.send_request(
                        request(types.ElicitRequest(params=types.ElicitRequestFormParams(
                            message=json.dumps(projection), requestedSchema={'type': 'object', 'properties': {}}))),
                        types.ElicitResult, request_read_timeout_seconds=timedelta(seconds=remaining),
                        metadata=self.app.elicitation_metadata(self.context.request_id))
                if monotonic() < deadline:
                    decision = response.action
        except ToolError:
            raise
        except Exception:
            decision = 'cancel'
        finally:
            if reserved:
                self.app.release_elicitation(self.scope)
            event = decision if decision in ('accept', 'decline') else 'cancel'
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self.record, event,
                                               Outcome.DONE if event == 'accept' else Outcome.CANCELLED)
        return decision == 'accept'

    def pending(self, db):
        now = monotonic()
        for key, expiry in tuple(_UNCERTAIN.items()):
            if now >= expiry:
                del _UNCERTAIN[key]
        row = db.execute("SELECT inputs, effect, rule, deadline FROM pending_confirmations WHERE token = ? "
                         "AND generation = ? AND issuer = ? AND destination = ? AND state = 'pending' AND deadline > ?",
                         (self.token, _GENERATION, self.issuer, self.destination, now)).fetchone()
        if row is None or self.token in _UNCERTAIN:
            raise ToolError(Error.INVALID_ARGUMENT)
        return _Approval(*row)

    def check(self, config, principal, required, approval):
        self.gate.check()
        if config.rule_generation[self.operation] != approval.rule or required != bool(approval.effect):
            raise ToolError(Error.CONFLICT)
        preview, fresh = self.current(config, principal, approval.deadline)
        if monotonic() >= approval.deadline:
            if self.token:
                raise ToolError(Error.INVALID_ARGUMENT)
            raise _Cancelled
        return preview, fresh, bool(approval.effect) and fresh != approval

    def conflict(self, db, principal, preview, fresh):
        if self.token:
            projection = self.issue(db, principal, preview, fresh)
        else:
            projection = preview.project(principal.scopes)
        return {'code': Error.CONFLICT.value, **projection}

    def commit(self, db, approval):
        try:
            db.commit()
        except Exception:
            # A commit failure is not proof of rollback. Never retry this approval.
            if self.token:
                _UNCERTAIN[self.token] = approval.deadline
            raise

    def prepare(self, approval):
        with _writer(self.app.store) as db:
            config, principal, required = self.authorize(db)
            if self.token:
                approval = self.pending(db)
            try:
                preview, fresh, changed = self.check(config, principal, required, approval)
            except _Cancelled:
                if self.token:
                    db.execute("UPDATE pending_confirmations SET state = 'spent' WHERE token = ?", (self.token,))
                self.event(db, 'cancel', Outcome.CANCELLED)
                self.commit(db, approval)
                return approval, {'outcome': Outcome.CANCELLED.value}
            if self.token:
                spent = db.execute("UPDATE pending_confirmations SET state = 'spent' WHERE token = ? AND state = 'pending'",
                                   (self.token,))
                if spent.rowcount != 1:
                    raise ToolError(Error.INVALID_ARGUMENT)
                self.event(db, 'token_use', Error.CONFLICT if changed else Outcome.DONE)
            elif changed:
                self.event(db, 'no_start', Error.CONFLICT)
            conflict = self.conflict(db, principal, preview, fresh) if changed else None
            self.commit(db, approval)
            return approval, conflict

    def dispatch(self, approval):
        command = None
        if not _LOCK.acquire(timeout=2):
            if approval and approval.effect:
                self.record('no_start', Error.NOT_READY)
            raise ToolError(Error.NOT_READY)
        try:
            try:
                approval, stop = self.prepare(approval)
                if stop:
                    return stop
                with _writer(self.app.store) as db:
                    config, principal, required = self.authorize(db)
                    preview, fresh, changed = self.check(config, principal, required, approval)
                    if changed:
                        self.event(db, 'no_start', Error.CONFLICT)
                        return self.conflict(db, principal, preview, fresh)
                    expires = db.execute('SELECT expires_at FROM tokens WHERE id = ?', (principal.id,)).fetchone()[0]
                    with self.app.loader.guard(config, self.operation):
                        work = self.gate.enter(approval.deadline, expires, self.executor, preview,
                                               fallback=self.token is not None)
                try:
                    outcome = work()
                except NoWrite as error:
                    self.record('no_start', Error(error.details['code']))
                    return error.details
                if isinstance(outcome, CommandResult):
                    if outcome.operation != self.operation or outcome.vehicle_id != self.target:
                        raise ValueError('command target changed')
                    command = outcome
                    outcome = command.outcome
                if not isinstance(outcome, Outcome):
                    outcome = Outcome.UNKNOWN
            except Exception as exc:
                if not self.gate.started:
                    if approval is not None:
                        reason = Error(exc.details['code']) if isinstance(exc, ToolError) else Outcome.CANCELLED
                        self.record('no_start', reason)
                    raise
                outcome = Outcome.UNKNOWN
            try:
                self.record('operation', outcome, command.mate_log_id if command else None)
            except Exception:
                outcome = Outcome.UNKNOWN
            if command is not None:
                if outcome != command.outcome:
                    return {'outcome': 'unknown', 'command_id': command.command_id, 'vehicle_id': self.target,
                            'operation': self.operation}
                return command.payload()
            return {'outcome': outcome.value}
        finally:
            _LOCK.release()

    async def invoke(self):
        approval = None
        if self.token is None:
            projection, approval = await anyio.to_thread.run_sync(self.initial)
            if approval is None:
                return projection
            if projection and not await self.prompt(projection, approval.deadline):
                return {'outcome': Outcome.CANCELLED.value}
        return await anyio.to_thread.run_sync(self.dispatch, approval)


async def run(app, context, operation: str, target: str, normalized: dict, resolve: Resolver, executor: Executor,
              *, confirmation_token=_ABSENT) -> types.CallToolResult:
    """Pass the token keyword only if supplied, even if its supplied value is null."""
    try:
        call = _Call(app, context, operation, target, normalized, resolve, executor, confirmation_token)
        payload = await call.invoke()
    except _Cancelled:
        payload = {'outcome': Outcome.CANCELLED.value}
    except ToolError as error:
        payload = error.details
    except Exception:
        payload = {'code': Error.INTEGRATION_UNAVAILABLE.value}
    text = json.dumps({k: v for k, v in payload.items() if k != 'confirmation_token'})
    return types.CallToolResult(isError='code' in payload and 'outcome' not in payload, structuredContent=payload,
                                content=[types.TextContent(type='text', text=text)])
