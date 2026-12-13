"""Mate aggregates and the actual windows retained by its energy sampler."""
import json
from datetime import datetime, timedelta, timezone

import chart_params as charts
import db_reader as mate
import demo
from mcp import types

from ..catalog import CATALOG
from ..results import Error, ToolError
from ..vehicles import Vehicles


def definition(name, description, options):
    vehicle = {"type": "string", "pattern": "^v_[a-f0-9]{32}$"}
    view = {"enum": list(CATALOG[name].actions)}
    stamp = {"type": "string", "format": "date-time"}
    output = {"outcome": {"const": "done"}, "vehicle_id": vehicle, "view": view,
              "membership_verified_at": stamp, "as_of": stamp, "source": {"enum": ["cache", "demo"]},
              "demo": {"type": "boolean"}, "timezone": {"type": "string"}, "currency": {"type": "string"},
              "units": {"type": "object"}, "data": {"type": "object"}}
    return types.Tool(name=name, description=description,
                      annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
                      inputSchema={"type": "object", "properties": {"vehicle_id": vehicle, "view": view, **options},
                                   "required": ["vehicle_id", "view"], "additionalProperties": False},
                      outputSchema={"type": "object", "properties": output, "required": list(output),
                                    "additionalProperties": False})


_DATE = {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
_SERIES = [p.key for p in charts.PARAMS if not p.column.startswith("ha:")]
DEFINITION = definition("mate_get_statistics",
    "Read stored statistics. Chart and period require local start and exclusive end dates. "
    "Energy uses recorded windows only. Ranking and plugin results are unavailable.",
    {"start": _DATE, "end": _DATE,
     "series": {"type": "array", "items": {"enum": _SERIES}, "uniqueItems": True,
                "minItems": 1, "maxItems": len(_SERIES)},
     "strips": {"type": "array", "items": {"enum": list(charts.STRIP_BY_KEY)}, "uniqueItems": True,
                "maxItems": charts.MAX_STRIPS},
     "fold": {"type": "boolean"}})


def scoped(app, args, reader):
    def read(target):
        now = datetime.now(timezone.utc)
        data = reader(target, args, now)
        simulated = demo.is_demo()
        result = dict(outcome="done", vehicle_id=target.public_id, view=args["view"],
                      membership_verified_at=target.verified_at, as_of=now.isoformat(),
                      source="demo" if simulated else "cache", demo=simulated,
                      timezone=mate.display_tz_name(), currency=mate.get_currency_code(),
                      units=dict(distance="km", energy="kWh", efficiency="kWh/100 km", fuel="L",
                                 temperature="°C", soc="%", speed="km/h"), data=data)
        encoded = json.dumps(result, allow_nan=False)
        if len(encoded.encode()) > 1_990_000:
            raise ToolError(Error.INVALID_ARGUMENT)
        return json.loads(encoded), f"Stored {args['view']} for the selected vehicle"

    return Vehicles(app.store).with_local(args["vehicle_id"], read)


def _bounds(args, now):
    try:
        start, end = (datetime.strptime(args[k], "%Y-%m-%d").replace(tzinfo=mate._local_tz())
                      for k in ("start", "end"))
    except (ValueError, KeyError):
        raise ToolError(Error.INVALID_ARGUMENT) from None
    if not start < end or end - start > timedelta(days=93) or start >= now:
        raise ToolError(Error.INVALID_ARGUMENT)
    return start.astimezone(timezone.utc), min(now, end.astimezone(timezone.utc))


def _energy(target, view, start, end):
    db = mate._get()
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='energy_counter_snapshots'").fetchone():
        raise ToolError(Error.NOT_READY)
    rows = db.execute("""
        SELECT taken_at, total_energy_kwh, total_mileage_km, ec_status,
               ec_driving_kwh, ec_ac_kwh, ec_other_kwh
        FROM energy_counter_snapshots WHERE vin=? AND taken_at<=?
        ORDER BY taken_at DESC, id DESC LIMIT ?
    """, (target.vin, end.isoformat(), 202 if start else 2)).fetchall()
    if not rows:
        raise ToolError(Error.NOT_READY)
    if view == "cumulative":
        return {key: rows[0][key] for key in ("taken_at", "total_energy_kwh", "total_mileage_km")}
    windows = []
    for row, previous in zip(rows, rows[1:]):
        if start and previous["taken_at"] < start.isoformat():
            break
        status = row["ec_status"]
        if status not in ("ok", "empty", "miss") or previous["taken_at"] >= row["taken_at"]:
            continue
        windows.append(dict(start=previous["taken_at"], end=row["taken_at"], status=status,
                            **{key: row[key] if status != "miss" else None
                               for key in ("ec_driving_kwh", "ec_ac_kwh", "ec_other_kwh")}))
    if len(windows) > 200:
        raise ToolError(Error.INVALID_ARGUMENT)
    if not windows:
        raise ToolError(Error.NOT_READY)
    return {"windows": windows, "coverage": "stored_windows_only",
            "requested_start": start.isoformat() if start else None, "requested_end": end.isoformat()}


def _read(target, args, now):
    view = args["view"]
    if view != "chart" and {"series", "strips", "fold"}.intersection(args):
        raise ToolError(Error.INVALID_ARGUMENT)
    start, end = None, now
    if view in ("period", "chart"):
        start, end = _bounds(args, now)
    elif "start" in args or "end" in args:
        raise ToolError(Error.INVALID_ARGUMENT)
    if view == "summary":
        return mate.get_stats_summary()
    if view == "monthly":
        months = [dict(month=key, **{k: v for k, v in month.items() if k not in ("trips", "days")})
                  for year in mate.get_stats_grouped() for key, month in year["months"].items()]
        if len(months) > 200:
            raise ToolError(Error.INVALID_ARGUMENT)
        return {"months": months}
    if view == "consumption":
        data = mate.get_efficiency_vs_temp(include_fuel=mate.is_reev_car())
        for key in ("points", "fuel_points"):
            if len(data[key]) > 200:
                raise ToolError(Error.INVALID_ARGUMENT)
            for point in data[key]:
                point.pop("id", None)
        return data
    if view == "chart":
        if (end - start).total_seconds() > charts.MAX_PERIOD_S:
            raise ToolError(Error.INVALID_ARGUMENT)
        available = mate.chart_available(target.local_id).intersection(_SERIES)
        if not mate.is_reev_car():
            available.difference_update({"fuel_range", "combined_range", "fuel_pct", "fuel_l"})
        requested = args.get("series", ["soc", "speed"])
        params, strips, cut = charts.picked(requested, args.get("strips", []), available)
        if cut:
            raise ToolError(Error.INVALID_ARGUMENT)
        data = mate.stats_chart(target.local_id, start, end, [p.key for p in params],
                                [s.key for s in strips], 150, "metric", now=now, fold=args.get("fold", False))
        data["unavailable"] = sorted(set(requested) - available)
        data["series_units"] = {p.key: charts.unit(p.band, "metric") for p in params}
        return data
    if view in ("rank", "plugin_consumption"):
        raise ToolError(Error.UNSUPPORTED_CAPABILITY)
    if view == "since_charge":
        charge = mate.get_last_charge_end()
        if charge is None:
            raise ToolError(Error.NOT_READY)
        start = charge.astimezone(timezone.utc)
    return _energy(target, view, start, end)


def invoke(app, scope, principal, arguments):
    return scoped(app, arguments, _read)
