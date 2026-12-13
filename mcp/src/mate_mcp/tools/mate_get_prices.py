"""Saved tariffs, coverage and the read boundary shared by the three history tools."""
import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import batched
from weakref import WeakSet
from zoneinfo import ZoneInfo

import db_reader as mate
import jsonschema
from mcp import types

from ..results import Error, ToolError
from ..vehicles import Vehicles


STRING = {'type': 'string'}
TEXT = {'type': ['string', 'null']}
NUMBER = {'type': ['number', 'null']}
BOOL = {'type': 'boolean'}
ID = {'type': 'integer', 'minimum': 1, 'maximum': 2**63 - 1}
VEHICLE = {'vehicle_id': {'type': 'string', 'pattern': '^v_[a-f0-9]{32}$'}}
DATES = dict.fromkeys(('date_from', 'date_to'), {'type': 'string', 'format': 'date', 'maxLength': 10,
                                               'pattern': '^(?!000[01]-|9999-)[0-9]{4}-[0-9]{2}-[0-9]{2}$'})
MAX_BYTES = 2_000_000


def obj(properties, required=None):
    return {'type': 'object', 'properties': properties, 'additionalProperties': False,
            'required': list(properties if required is None else required)}


def array(items):
    return {'type': 'array', 'items': items}


def fields(names, kind=NUMBER):
    return dict.fromkeys(names.split(), kind)


def project(row, properties):
    return {name: row.get(name) for name in properties}


def definition(name, description, views, outputs):
    inputs, results = [], []
    for view, (required, optional) in views.items():
        tag = {'view': {'const': view}}
        inputs.append(obj(tag | required | optional, ['view', *required]))
        props = tag | {'outcome': {'const': 'done'}, 'as_of': STRING, 'source': STRING,
                       'freshness': STRING, 'units': STRING}
        if view != 'import_template':
            props.update(currency=STRING, timezone=STRING)
        if 'vehicle_id' in required:
            props.update(**VEHICLE, membership_verified_at=STRING)
        results.append(obj(props | outputs[view], props))
    return types.Tool(name=name, description=description,
                      inputSchema={'type': 'object', 'oneOf': inputs},
                      outputSchema={'type': 'object', 'oneOf': results},
                      annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))


def limit_error():
    error = ToolError(Error.INVALID_ARGUMENT)
    error.details['message'] = 'Result or work limit exceeded. Narrow the date range or sample window.'
    return error


@dataclass
class Budget:
    groups: int = 20_000
    visits: int = 100_000
    steps: int = 2_000_000
    exhausted: bool = False
    cursors: WeakSet = field(default_factory=WeakSet)

    def step(self):
        self.steps -= 100
        self.exhausted |= self.steps <= 0
        return self.exhausted

    def visit(self, n=1, *, candidates=0):
        self.visits -= n
        self.groups -= candidates
        self.exhausted |= self.groups < 0 or self.visits < 0
        if self.exhausted:
            raise limit_error()


def validate(tool, principal, args):
    if 'read' not in principal.scopes:
        raise ToolError(Error.FORBIDDEN)
    if not jsonschema.Draft202012Validator(tool.inputSchema, format_checker=jsonschema.FormatChecker()).is_valid(args):
        raise ToolError(Error.INVALID_ARGUMENT)
    if (args['view'] in ('route', 'map', 'places') or 'station' in args) and 'location' not in principal.scopes:
        raise ToolError(Error.FORBIDDEN)
    for key, value in args.items():
        if isinstance(value, float) and (not math.isfinite(value) or key in ('limit', 'charge_id', 'trip_id', 'year', 'month', 'day', 'to_day')):
            raise ToolError(Error.INVALID_ARGUMENT)
        if key.endswith('_max') and value < args.get(key[:-3] + 'min', value):
            raise ToolError(Error.INVALID_ARGUMENT)
    if args.get('date_to', '9999-12-31') <= args.get('date_from', ''):
        raise ToolError(Error.INVALID_ARGUMENT)


def utc(value):
    stamp = mate._local_dt(value, UTC) if value else None
    return stamp.isoformat(timespec='microseconds') if stamp else None


class Read:
    def __init__(self, db, budget, principal, target, args):
        self.db, self.budget, self.principal, self.target, self.args = db, budget, principal, target, args
        self.location = 'location' in principal.scopes
        self.notes = 'record_text' in principal.scopes
        self.zone = ZoneInfo(mate.display_tz_name())
        self.payload = {'view': args['view'], 'outcome': 'done', 'source': 'sqlite', 'freshness': 'stored',
                        'as_of': datetime.now(UTC).isoformat(), 'timezone': self.zone.key,
                        'currency': mate.get_currency_code(), 'units': 'km, min, km/h, m, kWh, kW, %, °C, L; rates per kWh or L'}
        if target:
            self.payload.update(vehicle_id=target.public_id, membership_verified_at=target.verified_at)
            if not db.execute('SELECT 1 FROM vehicles WHERE id=? AND vin=?', (target.local_id, target.vin)).fetchone():
                raise ToolError(Error.NOT_FOUND)
        self.lo = self.midnight(args['date_from']) if 'date_from' in args else None
        self.hi = self.midnight(args['date_to']) if 'date_to' in args else None

    def midnight(self, day):
        return datetime.fromisoformat(day).replace(tzinfo=self.zone).astimezone(UTC).isoformat(timespec='microseconds')

    def contains(self, stamp):
        return (not self.lo or stamp and stamp >= self.lo) and (not self.hi or stamp and stamp < self.hi)

    def groups(self, table, record=None, *, history=True, undated=False, before=None):
        """Select roots by their earliest piece. Inspect *all* links, including inbound foreign ones."""
        assert table in ('trips', 'charges')
        car = self.target.local_id
        where, params = ['vehicle_id=?', 'merged_into_id IS NULL'], [car]
        if record is not None:
            where.append(f'id=(SELECT coalesce(merged_into_id,id) FROM {table} WHERE id=? AND vehicle_id=?)')
            params.extend((record, car))
        else:
            where.append('ended_at IS NOT NULL')
            # Keep groups with an early child even when their parent is outside the period.
            if history and (self.lo or self.hi) or before:
                terms, bounds = [], []
                # SQLite may round the last microsecond up to midnight. Include the
                # boundary here and let contains() apply the exact half-open range.
                for op, value in [('>=', self.lo if history else None), ('<=', self.hi if history else None)]:
                    if value:
                        terms.append(f'julianday(started_at) {op} julianday(?)')
                        bounds.append(value)
                if before:
                    # Billing depends on the end, even for undated starts. SoC windows use the start.
                    terms.append('(ended_at <= ? OR julianday(started_at) <= julianday(?))')
                    bounds.extend((before, before))
                match = ' AND '.join(terms)
                if undated:
                    match = f'({match}) OR julianday(started_at) IS NULL'
                where.append(f'id IN (SELECT coalesce(merged_into_id,id) FROM {table} WHERE vehicle_id=? AND ({match}))')
                params.extend((car, *bounds))
        roots = self.db.execute(f"SELECT id FROM {table} WHERE {' AND '.join(where)} ORDER BY started_at DESC", params)
        for ids in batched((r[0] for r in roots), 400):
            self.budget.visit(0, candidates=len(ids))
            marks = ','.join('?' * len(ids))
            pieces = {i: [] for i in ids}
            bad = set()
            for row in self.db.execute(f'''SELECT * FROM {table} WHERE id IN ({marks}) OR merged_into_id IN ({marks})
                                           ORDER BY started_at, id''', ids + ids):
                root = row['merged_into_id'] or row['id']
                if row['vehicle_id'] != car or (record is None and row['ended_at'] is None):
                    bad.add(root)
                else:
                    pieces[root].append(dict(row))
            bad.update(r[0] for r in self.db.execute(f'''SELECT child.merged_into_id FROM {table} child
                JOIN {table} grand ON grand.merged_into_id=child.id WHERE child.merged_into_id IN ({marks})''', ids))
            for root, rows in pieces.items():
                if root in bad:
                    continue
                parent = next(r for r in rows if r['id'] == root)
                stamp = utc(rows[0]['started_at'])
                if record is None and history and not (self.contains(stamp) or undated and not stamp):
                    continue
                yield parent, [r for r in rows if r['id'] != root]

    def one(self, table, record):
        pair = next(self.groups(table, record), None)
        if pair is None:
            raise ToolError(Error.NOT_FOUND)
        return pair


def encoded_size(value):
    try:
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())
    except ValueError:
        # A non-finite stored measurement is not a JSON number.
        raise ToolError(Error.NOT_READY) from None


def size(payload, text):
    # Include the SDK result and reserve room for the JSON-RPC envelope.
    return encoded_size({'structuredContent': payload, 'content': [{'type': 'text', 'text': text}],
                         'isError': False}) + 1024


def snapshot(store, principal, args, reader):
    def read(target):
        budget = Budget()
        try:
            with mate.history_snapshot(budget) as db:
                request = Read(db, budget, principal, target, args)
                continuation = reader(request)
                budget.visit(0)
                return request.payload, continuation
        except (sqlite3.Error, ToolError) as error:
            if budget.exhausted:
                return limit_error()
            if isinstance(error, ToolError):
                return ToolError(Error(error.details['code']))
            return ToolError(Error.NOT_READY)

    result = Vehicles(store).with_local(args['vehicle_id'], read) if 'vehicle_id' in args else read(None)
    if isinstance(result, ToolError):
        raise result
    payload, continuation = result
    text = fallback(payload)
    if size(payload, text) > MAX_BYTES:
        raise limit_error()
    if continuation:
        continuation()
    return payload, text


def fallback(payload):
    count = f" ({len(payload['items'])} returned)" if 'items' in payload else ''
    return f"Mate: {payload['view']}{count}."


COVERAGE = {**fields('total_kwh battery_kwh total_cost priced_kwh avg_price priced_count total_count'), 'partial': BOOL}
CONFIG = {'prices': obj(dict.fromkeys(mate.PRICE_KEYS.values(), NUMBER)),
          'modes': obj(dict.fromkeys(mate.PRICE_KEYS, STRING)), 'method': STRING,
          'bands': array(obj({'start': STRING, 'end': STRING,
                              'days': array({'type': 'integer', 'minimum': 0, 'maximum': 6}),
                              'prices': obj(dict.fromkeys(mate.PRICE_KEYS, NUMBER))})),
          'dynamic_price_entity': STRING, 'custom_kwh_entity': STRING, 'home_charges_default': BOOL, 'wallbox_auto_home': BOOL}
DEFINITION = definition('mate_get_prices', 'Saved instance tariffs or billed coverage for one car. Local date_to is exclusive.',
                        {'config': ({}, {}), 'coverage': (VEHICLE, DATES)},
                        {'config': {'config': obj(CONFIG)}, 'coverage': {'coverage': obj(COVERAGE)}})


def _band(band):
    if not isinstance(band, dict) or not isinstance(band.get('prices'), dict):
        raise ToolError(Error.NOT_READY)
    days = band.get('days')
    return {'start': band.get('start'), 'end': band.get('end'),
            'days': days if isinstance(days, list) and days else list(range(7)),
            'prices': project(band['prices'], mate.PRICE_KEYS)}


def _prices(request):
    if request.target is None:
        cfg = mate.get_cost_config()
        prices = {k: mate.get_setting(k) for k in mate.PRICE_KEYS.values()}
        request.budget.visit(len(cfg['bands']))
        try:
            flat = {k: float(v) if v else None for k, v in prices.items()}
        except ValueError:
            raise ToolError(Error.NOT_READY) from None
        config = {
            'prices': flat,
            'modes': cfg['modes'], 'method': cfg['method'],
            'bands': [_band(b) for b in cfg['bands']],
            'dynamic_price_entity': mate.get_dynamic_price_entity_for('HOME'),
            'custom_kwh_entity': mate.get_custom_kwh_entity_for('HOME'),
            'home_charges_default': mate.get_setting('home_charges_default') == '1',
            'wallbox_auto_home': mate.get_setting('wallbox_auto_home') == '1',
        }
        if not jsonschema.Draft202012Validator(obj(CONFIG)).is_valid(config):
            raise ToolError(Error.NOT_READY)
        request.payload['config'] = config
        return
    groups = [mate._charge_group_stats(*pair) for pair in request.groups('charges')]
    billed = [mate._billed_kwh(g) for g in groups]
    priced = [kwh for g, kwh in zip(groups, billed) if g.get('cost') is not None]
    # Native charge stats use SQLite rounding for stored values and Python rounding for composed energy.
    ids = [p['id'] for g in groups for p in g.get('_pieces', [g])]
    cost, battery = request.db.execute('''SELECT round(sum(cost),2), round(sum(energy_added_kwh),2)
        FROM charges WHERE vehicle_id=? AND id IN (SELECT value FROM json_each(?))''',
                                       (request.target.local_id, json.dumps(ids))).fetchone()
    denominator = round(sum(priced), 2) if priced else None
    request.payload['coverage'] = dict(mate.price_coverage(cost, denominator, len(priced), len(groups)),
                                       total_cost=cost, battery_kwh=battery, priced_kwh=denominator,
                                       total_kwh=round(sum(billed), 2) if billed else None)


def invoke(app, scope, principal, arguments):
    validate(DEFINITION, principal, arguments)
    return snapshot(app.store, principal, arguments, _prices)
