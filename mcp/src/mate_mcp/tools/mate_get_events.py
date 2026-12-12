"""Group projected observations before pagination. Never search hidden fields."""
from datetime import timedelta

import db_reader as mate
import i18n

from .mate_get_statistics import _DATE, _bounds, definition, scoped


DEFINITION = definition("mate_get_events", "Search observations by group, kind or visible text. "
                        "Provide local start and exclusive end dates, or use the last seven days.",
                        {"start": _DATE, "end": _DATE, "group": {"enum": list(mate.EVENT_GROUPS)},
                         "kind": {"enum": list(mate.EVENT_KINDS)}, "q": {"type": "string", "maxLength": 120},
                         "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                         "before": {"type": "string", "maxLength": 96}})


def _events(target, args, now, scopes):
    if "start" in args or "end" in args:
        lo, hi = _bounds(args, now)
    else:
        lo, hi = now - timedelta(days=7), now
    kinds = set(mate.EVENT_GROUPS[args["group"]] if "group" in args else mate.EVENT_KINDS)
    if "kind" in args:
        kinds.intersection_update([args["kind"]])
    db = mate._get()
    rows = []
    signals = kinds.intersection(mate.EVENT_SIGNAL_KINDS)
    if signals:
        rows.extend(mate._signal_moments(db, target.local_id, signals, lo, hi))
    if "trip" in kinds:
        rows.extend(mate._trip_moments(db, target.local_id, lo, hi))
    if "charge" in kinds:
        rows.extend(mate._charge_moments(db, target.local_id, lo, hi))
    if "command" in kinds:
        rows.extend(mate._command_moments(db, lo, hi))

    lang = mate.get_language()
    t = i18n.get_t(lang)
    live = mate.events_live(db, target.local_id)
    places = []
    if "location" in scopes:
        places = [dict(p) for p in db.execute(
            "SELECT id, name, latitude, longitude, radius_m FROM charging_places WHERE vehicle_id=? AND enabled=1",
            (target.local_id,))]
    grouped = {}
    query = args.get("q", "").strip().casefold()
    for row in rows:
        if not lo <= row["t"] < hi:
            continue
        stamp = row["t"].isoformat(timespec="microseconds")
        source = row["source"]
        key = f"{stamp}/{source}"
        if source != "signal":
            key += f"/{row['id']:020}/{int(bool(row['on']))}"
        mate._present_event(row, mate._local_tz(), live, t, places, lang)
        item = {field: row[field] for field in ("kind", "label", "on", "soc", "odometer_km", "level",
                                                 "duration_min", "distance_km", "energy_kwh", "cost")
                if row.get(field) is not None}
        if row["open"]:
            item["in_progress"] = True if row["still_open"] else None
        if source == "command" and row.get("outcome") in {
            "confirmed", "car_state_confirmed", "accepted_unconfirmed", "timeout_car",
            "car_state_not_seen", "rejected", "cloud_unreachable",
        }:
            item["description"] = row["extra"]
        if "location" in scopes:
            if row["has_fix"]:
                item.update(latitude=row["lat"], longitude=row["lon"])
            if row.get("place"):
                item["place"] = row["place"]
        session = row.get("session") or {}
        if {"record_text", "location"} <= scopes and session.get("note"):
            item["note"] = session["note"]
        if query and not any(query in value.casefold() for value in item.values() if isinstance(value, str)):
            continue
        group = grouped.setdefault(key, {"observed_at": stamp, "source": source, "observations": []})
        group["observations"].append(item)
    keys = sorted(grouped, reverse=True)
    if "before" in args:
        keys = [k for k in keys if k < args["before"]]
    limit = args.get("limit", 50)
    return {"start": lo.isoformat(), "end": hi.isoformat(), "groups": [grouped[k] for k in keys[:limit]],
            "next_before": keys[limit-1] if len(keys) > limit else None}


def invoke(app, scope, principal, arguments):
    return scoped(app, arguments, lambda target, args, now: _events(target, args, now, principal.scopes))
