"""Read trip records without invoking page enrichment, refuel detection or live maps."""
import json
from bisect import bisect_right
from functools import partial
from itertools import batched, chain

import db_reader as mate
import trip_energy

from .mate_get_charges import (COUNTS, DAYS, PAGE, PERIOD, QUERY, TIMES, WINDOW, collection,
                               labels, matches, normalize, page, pages, sample_indices)
from .mate_get_prices import (BOOL, DATES, ID, NUMBER, STRING, TEXT, VEHICLE, array, definition,
                              fields, obj, project, snapshot, utc)


FILTERS = QUERY | fields('km_min km_max eff_min eff_max duration_min duration_max', {'type': 'number'}) | {
    'drive_mode': {'enum': ['comfort', 'normal', 'sport']}}
RECORD = VEHICLE | {'trip_id': ID}
BASE = TIMES | fields('id distance_km duration_min start_soc end_soc start_odometer_km end_odometer_km '
                      'regen_kwh efficiency_kwh_100km energy_kwh ec_kwh ec_driving ec_ac ec_other '
                      'fuel_used_l fuel_l_100km fuel_cost cost merged_count elevation_gain_m elevation_loss_m') | fields(
    'energy_source drive_mode classification', TEXT) | fields('reconstructed ec_pending is_cloud', BOOL) | {
    'one_pedal': {'type': ['boolean', 'null']}}
SPLIT = obj(fields('total_kwh parked_kwh driving_kwh driving_kwh_100km'))
DETAIL = fields('max_speed_kmh avg_speed_kmh median_speed_kmh driving_min stopped_min unknown_min '
                'max_power_kw max_regen_kw battery_temp_max_c battery_temp_min_c outside_temp_min_c outside_temp_max_c '
                'cost_total cost_per_kwh paid_kwh free_kwh fuel_price_per_l battery_net_kwh stop_min') | {
    'energy_split': {'anyOf': [SPLIT, {'type': 'null'}]}, 'max_speed_sampled': BOOL}
MARKER = TIMES | fields('id latitude longitude kwh cost') | fields('location_name charge_type', TEXT)
LOCATION = fields('start_lat start_lon end_lat end_lon') | fields('start_place end_place', TEXT)
NOTES = fields('note purpose business_partner', TEXT) | {
    'additional_segment_notes': array(obj(TIMES | {'id': ID, 'note': TEXT}))}
TRIP = obj(BASE | DETAIL | LOCATION | NOTES | {'charges': array(obj(MARKER))}, BASE)
SIMILAR = obj(TIMES | fields('id distance_km duration_min efficiency_kwh_100km overlap_pct avg_speed_kmh'))
TOTAL = obj(fields('count cloud_zero_count km regen cost fuel_l avg_eff kwh_used fuel_l_100km kwh_100km '
                   'kwh_100km_km soc_from soc_to soc_trips soc_charges drive_min drive_time_excluded'), ['count'])
SEGMENT = obj({'gap': BOOL, 'points': array(array(NUMBER))})
TRACKS = COUNTS | {'tracks': array(array(SEGMENT))}
RECENT = obj(fields('id kwh cost') | fields('started_at charge_type', TEXT))
STATION = obj(fields('latitude longitude sessions kwh cost') | {'key': STRING, 'name': TEXT, 'recent': array(RECENT)})
DEFINITION = definition('mate_get_trips', 'Stored trips and map. Calendar day through to_day inclusive; date_to and until exclusive.', {
    'list': (VEHICLE, PAGE | DATES), 'calendar': (VEHICLE | PERIOD, PAGE | DAYS),
    'search': (VEHICLE, FILTERS | PAGE | DATES), 'detail': (RECORD, {}), 'similar': (RECORD, PAGE),
    'route': (RECORD, WINDOW), 'map': (VEHICLE, WINDOW),
}, pages(TRIP, TOTAL) | {'detail': {'trip': TRIP}, 'similar': {'items': array(SIMILAR), 'cursor': STRING, 'reason': STRING},
                         'route': TRACKS, 'map': TRACKS | {'stations': array(STATION)}})


def _timeline(rows, stamp, blend, budget):
    times, rates = [], [None]
    for row in rows:
        budget.visit()
        times.append(row[stamp])
        rates.append(blend([row], initial=rates[-1]))

    def lookup(_, when):
        return rates[bisect_right(times, when)] if when else None
    return lookup


class TripInputs:
    """One validated input set per call. Native reducers still own every price and measurement."""
    def __init__(self, req, pairs):
        self.pairs = pairs
        self.db, self.budget, self.location = req.db, req.budget, req.location
        self.car, self.vin = req.target.local_id, req.target.vin
        self.kind = mate.get_setting('is_reev_' + self.vin.lower(), mate.get_setting('is_reev'))
        self.tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.raw = {p['id']: p for root, children in pairs for p in (root, *children)}
        self.links = set()
        if 'api_lab_cloud_trip_links' in self.tables:
            self.links = {row[0] for row in self.db.execute(
                'SELECT trip_id FROM api_lab_cloud_trip_links WHERE trip_id IN (SELECT value FROM json_each(?))',
                (json.dumps(list(self.raw)),))}
        # An adjacent drive outside the requested period can make a cached measurement ambiguous.
        self.cached = ()
        if 'api_lab_cloud_history_records' in self.tables and self.kind in ('0', '1'):
            mileage = self.db.execute('''SELECT payload_json FROM api_lab_cloud_history_records
                WHERE kind='mileage' AND json_valid(payload_json) AND json_extract(payload_json,'$.vin')=?''',
                                      (self.vin,))
            first = mileage.fetchone()
            if first is not None:
                # Only one of the fuel and electric selectors applies to this car.
                self.cached = chain((first,), mileage)
                self.raw = {p['id']: p for root, kids in req.groups('trips', history=False) for p in (root, *kids)}
        self.fuel = trip_energy.cloud_fuel_by_trip(self.db, history=self)
        last_start = max(p['started_at'] or '' for p, _ in pairs)
        last_end = max(p['ended_at'] or '' for p, _ in pairs)
        columns = {r[1] for r in self.db.execute('PRAGMA table_info(fuel_purchases)')}
        purchases = []
        if {'id', 'ts', 'vehicle_id', 'fuel_before_pct', 'liters', 'price_per_l'} <= columns:
            purchases = (dict(r) for r in self.db.execute('''SELECT ts, fuel_before_pct, liters, price_per_l
                FROM fuel_purchases WHERE vehicle_id=? AND ts<=? ORDER BY ts,id''', (self.car, last_start)))
        self.fuel_rate = _timeline(purchases, 'ts', partial(mate._fuel_wac_blend, tank_l=mate.reev_tank_l()), self.budget)
        detail = req.args['view'] == 'detail'
        bound = None if detail and req.location else max(last_start, last_end) if self.kind == '1' else last_start
        charges = [p for root, children in req.groups('charges', history=False, before=bound) for p in (root, *children)]
        charges.sort(key=lambda c: (c['ended_at'], c['id']))
        self.charge_ids = {c['id'] for c in charges}
        self.budget.visit(len(charges))
        prior = [c for c in charges if c['ended_at'] <= last_start]
        if detail:
            self.detail_rate = mate._wac_blend(mate._compose_priced(prior))
        else:
            priced = (c for c in prior if c['cost'] is not None and (c['energy_added_kwh'] or 0) > 0)
            self.rate = _timeline(priced, 'ended_at', mate._wac_blend, self.budget)
        self.stock = {}
        if self.kind == '1':
            draws = [dict(t, ts=t['ended_at']) for t, _ in req.groups('trips', history=False, before=last_end)
                     if t['ended_at'] <= last_end]
            draws.sort(key=lambda t: t['id'])
            groups = mate._compose_priced(charges)
            self.budget.visit(len(groups) + len(draws))
            replay = mate._stock_from_history(groups, draws, mate.get_battery_capacity_kwh())
            self.stock = {row['id']: row for row in replay}

    def cars(self, reev):
        return {self.car: self.vin}, {self.car} if self.kind == str(int(reev)) else set()

    def mileage(self):
        for row in self.cached:
            self.budget.visit()
            yield row

    def select_energy(self, rows):
        self.budget.visit(len(self.raw))
        return trip_energy.select_energy(self.db, rows, history=self)

    def cards(self):
        cards = mate.get_trips(history=self)
        return mate._localized_trips(cards, rates=(self.rate, {k: v['cost'] for k, v in self.stock.items()}))


def timed(row, props):
    return dict(project(row, props), started_at=utc(row.get('started_at')), ended_at=utc(row.get('ended_at')))


def trip_card(req, row):
    detail = req.args['view'] == 'detail'
    item = timed(row, BASE | DETAIL if detail else BASE)
    for field in ('reconstructed', 'ec_pending', 'is_cloud'):
        item[field] = bool(item[field])
    if item['one_pedal'] is not None:
        item['one_pedal'] = bool(item['one_pedal'])
    if req.location:
        item.update(project(row, LOCATION))
        if detail:
            item['charges'] = [timed(c, MARKER) for c in row['charges']]
    if req.notes:
        item.update(project(row, NOTES))
        item['additional_segment_notes'] = [timed(s, ('id', 'note')) for s in row['additional_segment_notes']]
    return item


def _setting(name, default):
    try:
        return max(0, int(mate.get_setting(name, str(default))))
    except ValueError:
        return default


def tracks(req, ids, cap):
    where, params = '', []
    for key, op in (('since', '>='), ('until', '<')):
        if key in req.args:
            where += f' AND recorded_at {op} ?'
            params.append(req.args[key])
    tracks, count = [], 0
    for batch in batched(ids, 400):
        points = {}
        for row in req.db.execute(f'''SELECT trip_id,recorded_at,latitude,longitude FROM trip_positions
            WHERE trip_id IN ({','.join('?'*len(batch))}) AND latitude IS NOT NULL AND longitude IS NOT NULL
            {where} ORDER BY trip_id,recorded_at,id''', (*batch, *params)):
            points.setdefault(row['trip_id'], []).append(row)
        for key in batch:
            if key in points and (req.args['view'] == 'route' or len(points[key]) >= 2):
                req.budget.visit(len(points[key]))
                tracks.append(mate._split_track_gaps(points[key]))
    needed = set()
    for track in tracks:
        for segment in track:
            needed.add(count)
            count += len(segment['points'])
            needed.add(count - 1)
    selected = set(sample_indices(count, cap, needed))
    start = 0
    for track in tracks:
        for segment in track:
            original = segment['points']
            segment['points'] = [p for i, p in enumerate(original, start) if i in selected]
            start += len(original)
    req.payload.update(tracks=tracks, original_count=count, returned_count=len(selected), truncated=count > cap)


def _map(req):
    pieces = [p for root, children in req.groups('trips') for p in [root, *children]]
    pieces.sort(key=lambda t: t['started_at'] or '', reverse=True)
    shown = _setting('map_trips_shown', 0)
    tracks(req, sorted(p['id'] for p in pieces[:shown or None]), 5000)
    pairs = list(req.groups('charges'))
    ids = {p['id'] for root, children in pairs for p in [root, *children]}
    home = mate._learned_wallbox_location(req.target.local_id, allowed=ids)
    charges = [mate._charge_group_stats(*pair) for pair in pairs]
    for c in charges:
        c['started_at'] = mate._local_iso(c['started_at'], req.zone)
    stations = mate._station_clusters(charges, home, max(1, _setting('map_station_min_sessions', 1)),
                                      _setting('map_station_top_n', 15) or None, 6)
    for station in stations:
        for recent in station['recent']:
            recent['started_at'] = utc(recent['started_at'])
    req.payload['stations'] = stations


def _trips(req):
    args = req.args
    view = args['view']
    if view == 'map':
        return _map(req)
    if 'trip_id' in args:
        root, children = req.one('trips', args['trip_id'])
        if view == 'route':
            parts = sorted([root, *children], key=lambda p: p['started_at'] or '')
            return tracks(req, [p['id'] for p in parts], 2000)
        if view == 'similar':
            if not req.location:
                req.payload['reason'] = 'Route comparisons require location.'
                return None
            allowed = {r['id'] for r, _ in req.groups('trips')}
            rows = mate.get_similar_trips(root['id'], allowed=allowed, budget=req.budget)
            return page(req, rows, lambda _, r: timed(r, SIMILAR['properties']), oldest=True)
        inputs = TripInputs(req, [(root, children)])
        row = mate.get_trip_detail(root['id'], history=inputs)
        labels(req, [row], trip=True)
        req.payload['trip'] = trip_card(req, row)
        return None
    pairs = list(req.groups('trips'))
    rows, charge_ids = [], set()
    if pairs:
        inputs = TripInputs(req, pairs)
        rows = inputs.cards()
        charge_ids = inputs.charge_ids
        labels(req, rows, trip=True)
    if view == 'search':
        rows = [r for r in rows if (not args.get('drive_mode') or args['drive_mode'] == (r.get('drive_mode') or '').lower())
                and matches(args, r, {'km': r['distance_km'] or 0, 'eff': r['efficiency_kwh_100km'],
                                      'duration': r['duration_min'] or 0})]
    if view != 'calendar' or 'day' in args:
        rows.sort(key=lambda r: r['started_at'], reverse=True)
    return collection(req, rows, trip_card, mate.search_results_total_trips,
                      partial(mate.trips_day_totals, charge_ids=charge_ids))


def invoke(app, scope, principal, arguments):
    return snapshot(app.store, principal, normalize(DEFINITION, principal, arguments), _trips)
