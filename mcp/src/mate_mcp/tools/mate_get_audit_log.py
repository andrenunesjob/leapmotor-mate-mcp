"""Instance audit. Never project stored summaries, addresses or native logs."""

import re
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic

import jsonschema
from mcp import types

from ..catalog import CATALOG, OPERATIONS
from ..config import require_scope
from ..results import Error, Outcome, ToolError


_OPERATION = OPERATIONS['get_audit_log']
_OUTCOMES = [item.value for kind in (Outcome, Error) for item in kind]
_EVENTS = ['operation', 'request', 'accept', 'decline', 'cancel', 'token_use', 'no_start']
_UTC = {'type': 'string', 'format': 'date-time', 'pattern': r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)$'}
_HANDLE = {'type': 'string', 'pattern': '^[A-Za-z0-9_-]{43}$'}
_FIELDS = {
    'at': _UTC,
    'agent': {'type': ['string', 'null']},
    'target': {'type': ['string', 'null']},
    'operation': {'enum': list(OPERATIONS)},
    'tool': {'enum': list(CATALOG)},
    'event': {'enum': _EVENTS},
    'summary': {'type': 'string'},
    'outcome': {'enum': _OUTCOMES},
    'mate_log_id': {'type': ['integer', 'null']},
}
DEFINITION = types.Tool(
    name=_OPERATION.tool.name,
    description='Read MCP audit newest first. Repeat filters with the cursor. UTC from inclusive, to exclusive.',
    inputSchema={
        'type': 'object', 'additionalProperties': False,
        'properties': {
            'agent': {'type': 'string', 'maxLength': 64}, 'tool': _FIELDS['tool'], 'outcome': _FIELDS['outcome'],
            'from': _UTC, 'to': _UTC, 'cursor': _HANDLE,
            'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200, 'default': 50},
        },
    },
    outputSchema={
        'type': 'object', 'additionalProperties': False, 'required': ['outcome', 'items'],
        'properties': {
            'outcome': {'const': 'done'}, 'next_cursor': _HANDLE,
            'items': {'type': 'array', 'maxItems': 200, 'items': {
                'type': 'object', 'properties': _FIELDS, 'required': list(_FIELDS), 'additionalProperties': False,
            }},
        },
    },
    annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
)
_INPUT = jsonschema.Draft202012Validator(DEFINITION.inputSchema)


@dataclass(frozen=True)
class _Cursor:
    binding: tuple
    high: int
    before: tuple[int, int]
    expires: float


_cursors: OrderedDict[str, _Cursor] = OrderedDict()
_lock = threading.Lock()


def _agent(value):
    # The CLI admits dotted addresses and bearer-shaped labels. Neither is a public filter.
    if (isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', value)
            and len(value) != 43 and not value.isdigit()):
        return value
    return None


def _filters(args):
    if not _INPUT.is_valid(args) or type(args.get('limit', 50)) is not int:
        raise ToolError(Error.INVALID_ARGUMENT)
    if 'agent' in args and _agent(args['agent']) is None:
        raise ToolError(Error.INVALID_ARGUMENT)
    try:
        start, end = (datetime.fromisoformat(args[k]).timestamp() if k in args else None for k in ('from', 'to'))
    except (ValueError, OverflowError):
        raise ToolError(Error.INVALID_ARGUMENT) from None
    if start is not None and end is not None and start >= end:
        raise ToolError(Error.INVALID_ARGUMENT)
    return args.get('agent'), args.get('tool'), args.get('outcome'), start, end


def _project(row):
    target = row['target']
    log_id = row['mate_log_id']
    operation = row['operation']
    return {
        'at': datetime.fromtimestamp(row['at'], timezone.utc).isoformat(),
        'agent': _agent(row['agent']),
        'target': target if isinstance(target, str) and re.fullmatch(r'instance|v_[a-f0-9]{32}', target) else None,
        'operation': operation, 'tool': OPERATIONS[operation].tool.name,
        'event': row['event'], 'summary': f"{operation} {row['event']}", 'outcome': row['outcome'],
        'mate_log_id': log_id if type(log_id) is int and log_id > 0 else None,
    }


def _page(db, filters, high, before, limit):
    agent, tool, outcome, start, end = filters
    clauses = ["id <= ?", "typeof(at) = 'integer'", 'at BETWEEN 0 AND 253402300799', 'source_ip IS NULL']
    params = [high]
    for column, values in [('operation', [k for k, op in OPERATIONS.items() if not tool or op.tool.name == tool]),
                           ('outcome', [outcome] if outcome else _OUTCOMES), ('event', _EVENTS)]:
        clauses.append(f"{column} IN ({','.join('?' for _ in values)})")
        params.extend(values)
    for clause, value in [('agent = ?', agent), ('at >= ?', start), ('at < ?', end)]:
        if value is not None:
            clauses.append(clause)
            params.append(value)
    if before:
        clauses.append('(at, id) < (?, ?)')
        params.extend(before)
    return db.execute('SELECT id, at, agent, target, operation, event, outcome, mate_log_id FROM audit WHERE '
                      + ' AND '.join(clauses) + ' ORDER BY at DESC, id DESC LIMIT ?', (*params, limit + 1)).fetchall()


def read(app, scope, arguments):
    config, principal = app.authorize_context(scope)
    require_scope(config, principal.scopes, _OPERATION.scope)
    if config.probe or config.confirm.get('get_audit_log', _OPERATION.confirmation):
        raise ToolError(Error.FORBIDDEN)
    filters = _filters(arguments)
    binding = (app.store.path, principal.id, principal.agent, scope['mate_mcp.credential'].digest, filters)
    limit = arguments.get('limit', 50)
    cursor = None
    if 'cursor' in arguments:
        with _lock:
            cursor = _cursors.get(arguments['cursor'])
        if not cursor or cursor.binding != binding or monotonic() >= cursor.expires:
            raise ToolError(Error.INVALID_ARGUMENT)
    with app.store.connect() as db:
        high = cursor.high if cursor else db.execute('SELECT coalesce(max(id), 0) FROM audit').fetchone()[0]
        rows = _page(db, filters, high, cursor.before if cursor else None, limit)
    payload = {'outcome': Outcome.DONE.value, 'items': [_project(r) for r in rows[:limit]]}
    if len(rows) > limit:
        last = rows[limit - 1]
        handle = secrets.token_urlsafe(32)
        with _lock:
            if len(_cursors) >= 1024:
                _cursors.popitem(last=False)
            _cursors[handle] = _Cursor(binding, high, (last['at'], last['id']), monotonic() + 300)
        payload['next_cursor'] = handle
    return payload


def invoke(app, scope, principal, arguments):
    payload = read(app, scope, arguments)
    return payload, f"Audit results ({len(payload['items'])} entries)"
