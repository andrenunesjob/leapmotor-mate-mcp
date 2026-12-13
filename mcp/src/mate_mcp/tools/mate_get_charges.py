"""Charge cards and the scoped history/calendar mechanics also used by trips."""
import calendar
import hashlib
import json
import secrets
import threading
import time
from bisect import bisect_left
from collections import OrderedDict, defaultdict
from datetime import UTC, date, datetime, timedelta
from itertools import batched

import db_reader as mate
from charge_import import TEMPLATE

from ..results import Error, ToolError
from . import mate_get_prices as pricing
from .mate_get_prices import (BOOL, DATES, ID, NUMBER, STRING, TEXT, VEHICLE, array, definition,
                              fields, limit_error, obj, project, snapshot, utc, validate)


PAGE = {'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200, 'default': 50},
        'cursor': {'type': 'string', 'pattern': '^[A-Za-z0-9_-]{32}$'}}
PERIOD = {'year': {'type': 'integer', 'minimum': 2, 'maximum': 9998},
          'month': {'type': 'integer', 'minimum': 1, 'maximum': 12}}
DAYS = fields('day to_day', {'type': 'integer', 'minimum': 1, 'maximum': 31})
WINDOW = fields('since until', {
    'type': 'string', 'format': 'date-time', 'maxLength': 40,
    'pattern': r'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-5][0-9])$',
})
QUERY = {'text': {'type': 'string', 'maxLength': 512}}
STATION = {'station': {'type': 'string', 'maxLength': 60}}
FILTERS = QUERY | fields('cost_min cost_max kwh_min kwh_max', {'type': 'number'}) | {
    'charge_type': {'enum': ['AC', 'FAST', 'HPC', 'HOME', 'FREE', 'MANUAL']}}
COUNTS = {'original_count': NUMBER, 'returned_count': NUMBER, 'truncated': BOOL}
TIMES = fields('started_at ended_at', TEXT)
BASIC = TIMES | fields('id start_soc end_soc cost energy_added_kwh gross_kwh ac_energy_kwh duration_min')
PIECE = BASIC | {'basis': STRING, 'override_id': NUMBER}
SITE = fields('latitude longitude charging_place_id charging_place_rate') | fields(
    'location_name charging_place_name charging_place_source address place', TEXT)
PLACE = fields('id latitude longitude radius_m rate') | fields('name charge_type', STRING) | {'enabled': BOOL}
CARD = BASIC | fields('max_power_kw solar_kwh odometer_km billed_kwh merged_count') | fields(
    'location_type charge_type billed_basis', TEXT) | fields('reconstructed undated cost_manual', BOOL) | {'pieces': array(obj(PIECE))}
CHARGE = obj(CARD | SITE | {'note': TEXT}, CARD)
TOTAL = obj(fields('count kwh battery_kwh cost') | {'has_cost': BOOL})
CHANNELS = fields('power soc battery_temp outside_temp remaining_min', array(NUMBER)) | {'times': array(STRING)}


def pages(item, total):
    page = {'items': array(item), 'cursor': STRING}
    headings = array(obj({'day': ID, 'totals': total}))
    return {'list': page, 'search': page | {'search_total': total},
            'calendar': page | PERIOD | {'total': total, 'days': {'type': 'object', 'additionalProperties': total},
                                          'undated': array(item), 'range_days': headings, 'totals': total}}


RECORD = VEHICLE | {'charge_id': ID}
DEFINITION = definition('mate_get_charges', 'Stored sessions. Calendar day through to_day inclusive; date_to and until exclusive. Station is lat,lon.', {
    'list': (VEHICLE, PAGE | DATES | STATION), 'search': (VEHICLE, PAGE | DATES | STATION | FILTERS),
    'calendar': (VEHICLE | PERIOD, DAYS | STATION | PAGE), 'detail': (RECORD, {}), 'curve': (RECORD, WINDOW),
    'places': (RECORD, {}), 'import_template': ({}, {}),
}, pages(CHARGE, TOTAL) | {'detail': {'charge': CHARGE}, 'places': {'charge': CHARGE, 'places': array(obj(PLACE))},
                           'curve': {'curve': obj(CHANNELS | COUNTS | {'breaks': array(NUMBER)})},
                           'import_template': {'mime_type': STRING, 'csv': STRING}})


_handles = OrderedDict()
_lock = threading.Lock()


def normalize(tool, principal, arguments):
    args = dict(arguments)
    for key in ('charge_type', 'drive_mode', 'text'):
        if isinstance(args.get(key), str):
            value = args[key].strip()
            args[key] = value.upper() if key == 'charge_type' else value.lower()
    validate(tool, principal, args)
    try:
        if args['view'] == 'calendar':
            year, month = args['year'], args['month']
            start = date(year, month, args.get('day', 1))
            end = date(year, month, args.get('to_day', args.get('day', calendar.monthrange(year, month)[1])))
            if end < start or 'to_day' in args and 'day' not in args:
                raise ValueError
            args.update(date_from=start.isoformat(), date_to=(end + timedelta(days=1)).isoformat())
        if 'station' in args:
            lat, lon = map(float, args['station'].split(','))
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
            args['station'] = f'{lat:.3f},{lon:.3f}'
        for name in WINDOW:
            if name in args:
                stamp = datetime.fromisoformat(args[name])
                if stamp.tzinfo is None:
                    raise ValueError
                args[name] = stamp.astimezone(UTC).isoformat()
        if 'since' in args and 'until' in args and utc(args['since']) >= utc(args['until']):
            raise ValueError
    except (ValueError, OverflowError):
        raise ToolError(Error.INVALID_ARGUMENT) from None
    return args


def page(req, rows, card, *, name='items', oldest=False):
    args = req.args
    limit = args.get('limit', 50)
    query = {'limit': limit, **{k: v for k, v in args.items() if k != 'cursor'}}
    scope = [req.principal.id, req.target.binding, req.target.local_id, req.target.vin, req.location,
             req.notes, req.zone.key, 'trip' if 'trip_id' in args or card is not charge_card else 'charge', query]
    digest = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).digest()
    boundary = None
    if 'cursor' in args:
        with _lock:
            entry = _handles.get(args['cursor'])
        if not entry or entry[0] <= time.monotonic() or entry[1] != digest:
            raise ToolError(Error.INVALID_ARGUMENT)
        boundary = entry[2]

    def key(row):
        return utc(row['started_at']) or '', row['id']

    ordered = sorted(rows, key=key, reverse=not oldest)
    if boundary is not None:
        ordered = [r for r in ordered if (key(r) > boundary if oldest else key(r) < boundary)]
    items = req.payload[name] = []
    handle = secrets.token_urlsafe(24)
    used = pricing.size(req.payload, pricing.fallback(req.payload))
    for index, row in enumerate(ordered[:limit]):
        item = card(req, row)
        used += pricing.encoded_size(item) + 2
        if used + (50 if index + 1 < len(ordered) else 0) > pricing.MAX_BYTES:
            if not items:
                raise limit_error()
            break
        items.append(item)
    if len(ordered) <= len(items):
        return None
    req.payload['cursor'] = handle
    last = key(ordered[len(items) - 1])

    def publish():
        with _lock:
            _handles[handle] = (time.monotonic() + 600, digest, last)
            if len(_handles) > 512:
                _handles.popitem(last=False)
    return publish


def collection(req, rows, card, total, drawer):
    args = req.args
    # Each independent fold traverses the pieces again, even on a one-item page.
    if args['view'] in ('calendar', 'search'):
        folds = 2 if args['view'] == 'calendar' and args.get('day') != args.get('to_day', args.get('day')) else 1
        if args['view'] == 'calendar' and 'day' not in args:
            folds = 2
        req.budget.visit(folds * sum(r['merged_count'] for r in rows))
    if args['view'] == 'search':
        req.payload['search_total'] = total(rows)
    if args['view'] == 'calendar':
        req.payload.update(year=args['year'], month=args['month'])
        days = defaultdict(list)
        for row in rows:
            if row['_dt']:
                days[row['_dt'].day].append(row)
        if 'day' not in args:
            req.payload['total'] = total([r for r in rows if r['_dt']])
            req.payload['days'] = {str(day): total(group) for day, group in days.items()}
            if card is charge_card and 'station' not in args:
                return page(req, [r for r in rows if not r['_dt']], card, name='undated')
            if 'cursor' in args:
                raise ToolError(Error.INVALID_ARGUMENT)
            return None
        req.payload['totals'] = drawer(rows)
        if args.get('to_day', args['day']) != args['day']:
            req.payload['range_days'] = [{'day': day, 'totals': drawer(days[day])} for day in sorted(days, reverse=True)]
    return page(req, rows, card)


def labels(req, rows, *, trip=False):
    import geohash
    if not rows:
        return
    for row in rows:
        if not req.notes:
            row.pop('note', None)
        row['search_text'] = row.get('note') or ''
    if not req.location:
        return
    car = req.target.local_id
    if not trip:
        links = {r['charging_place_id'] for r in rows if r.get('charging_place_id') is not None}
        foreign = set()
        for batch in batched(links, 400):
            foreign.update(r[0] for r in req.db.execute(
                f"SELECT id FROM charging_places WHERE vehicle_id!=? AND id IN ({','.join('?'*len(batch))})", (car, *batch)))
        for row in rows:
            if row.get('charging_place_id') in foreign:
                for key in SITE:
                    if key.startswith('charging_place_'):
                        row.pop(key, None)
    points = [('start_lat', 'start_lon'), ('end_lat', 'end_lon')] if trip else [('latitude', 'longitude')]
    cells = {geohash.encode(row[x], row[y], 8) for row in rows for x, y in points if mate.has_gps_fix(row.get(x), row.get(y))}
    found = {}
    for batch in batched(cells, 400):
        found.update((r['geohash'], r) for r in req.db.execute(
            f"SELECT * FROM addresses WHERE status='found' AND geohash IN ({','.join('?'*len(batch))})", batch))
    places = [dict(p) for p in req.db.execute('SELECT * FROM charging_places WHERE vehicle_id=? AND enabled=1', (car,))] if cells else []
    req.budget.visit(len(rows) * len(points) * len(places))
    (mate.trip_places if trip else mate.charge_places)(rows, sources=(found, {car: places}))


def charge_card(req, row):
    item = project(row, CARD)
    item.update(started_at=utc(row.get('started_at')), ended_at=utc(row.get('ended_at')),
                undated=not utc(row.get('started_at')), reconstructed=bool(row.get('reconstructed')),
                cost_manual=bool(row.get('cost_manual')), billed_kwh=mate._billed_kwh(row),
                billed_basis=mate.billed_basis(row), pieces=[])
    pieces = row.get('_pieces', [row])
    _, covered = mate._gross_figures(pieces)
    for src, group in covered.items():
        override = src if src is not None and not all(mate._metered_at_home(p) for p in group) else None
        for piece in group:
            basis = 'typed' if override is not None else 'meter' if mate._metered_at_home(piece) else 'battery'
            item['pieces'].append(dict(project(piece, BASIC), started_at=utc(piece.get('started_at')),
                                       ended_at=utc(piece.get('ended_at')), basis=basis, override_id=override))
    if req.location:
        item.update(project(row, SITE))
    if req.notes:
        item['note'] = row.get('note')
    return item


def sample_indices(count, cap, mandatory):
    if count <= cap:
        return list(range(count))
    if len(mandatory) > cap:
        raise limit_error()
    rest = [i for i in range(count) if i not in mandatory]
    n = cap - len(mandatory)
    return sorted(mandatory.union(rest[(2*i+1)*len(rest)//(2*n)] for i in range(n)))


def curve(req, parent, children):
    args = req.args
    data = mate.get_charge_power_curve(args['charge_id'], **{k: args[k] for k in WINDOW if k in args})
    times = list(map(utc, data['times']))
    count = len(times)
    req.budget.visit(count)
    breaks = set()
    if args['charge_id'] == parent['id']:
        for piece in [parent, *children]:
            stamp = utc(piece.get('started_at'))
            if stamp:
                breaks.add(bisect_left(times, stamp))
    breaks = {b for b in breaks if 0 < b < count}
    needed = {0, count - 1}
    for i in range(1, count):
        if i in breaks or any((channel[i] is None) != (channel[i-1] is None) for channel in data.values()):
            needed.update((i-1, i))
    indices = sample_indices(count, 2000, needed)
    data['times'] = times
    result = {k: [data[k][i] for i in indices] for k in CHANNELS}
    return dict(result, original_count=count, returned_count=len(indices), truncated=count > len(indices),
                breaks=[i for i, index in enumerate(indices) if index in breaks])


def matches(args, row, numbers):
    if args.get('text', '') not in row['search_text'].lower():
        return False
    for key, value in numbers.items():
        if key+'_min' in args and (value is None or value < args[key+'_min']):
            return False
        if key+'_max' in args and (value is None or value > args[key+'_max']):
            return False
    return True


def _charges(req):
    args = req.args
    if 'charge_id' in args:
        parent, children = req.one('charges', args['charge_id'])
        if args['view'] == 'curve':
            req.payload['curve'] = curve(req, parent, children)
            return
        row = mate._charge_group_stats(parent, children)
        labels(req, [row])
        req.payload['charge'] = charge_card(req, row)
        if args['view'] == 'places':
            req.payload['places'] = [dict(project(dict(p), PLACE), enabled=bool(p['enabled'])) for p in req.db.execute(
                'SELECT * FROM charging_places WHERE vehicle_id=? ORDER BY name,id', (req.target.local_id,))]
        return
    month = args['view'] == 'calendar' and 'day' not in args
    rows = [mate._charge_group_stats(*pair) for pair in req.groups('charges', undated=month and 'station' not in args)]
    for row in rows:
        row['_dt'] = mate._local_dt(row['started_at'], req.zone)
    if 'station' in args:
        rows = mate._filter_by_station([r for r in rows if r['_dt']], args['station'])
    labels(req, rows)
    ctype = args.get('charge_type')
    if ctype:
        rows = [r for r in rows if (mate.is_manual_charge(r) if ctype == 'MANUAL' else r['location_type'] == ctype)]
    if args['view'] == 'search':
        rows = [r for r in rows if matches(args, r, {'cost': r['cost'], 'kwh': mate._billed_kwh(r)})]
    if not month:
        rows.sort(key=lambda r: r['_dt'].isoformat() if r['_dt'] else 'z', reverse=True)
    return collection(req, rows, charge_card, mate.charges_totals, mate.charges_totals)


def invoke(app, scope, principal, arguments):
    args = normalize(DEFINITION, principal, arguments)
    if args['view'] == 'import_template':
        return {'view': 'import_template', 'outcome': 'done', 'as_of': datetime.now(UTC).isoformat(),
                'source': 'static', 'freshness': 'bundled', 'units': 'CSV', 'mime_type': 'text/csv',
                'csv': TEMPLATE}, 'Mate charge import template (CSV).'
    return snapshot(app.store, principal, args, _charges)
