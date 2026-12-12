"""Read existing refuels without starting Mate's detection or table initialization."""

import db_reader as mate

from ..results import Error, ToolError
from .mate_get_statistics import definition, scoped


DEFINITION = definition("mate_get_fuel", "Read REEV fuel totals, purchases or pending detections. "
                        "Calendar requires a local month. Continue lists with before_time and before_id.",
                        {"month": {"type": "string", "pattern": "^[0-9]{4}-(0[1-9]|1[0-2])$"},
                         "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                         "before_time": {"type": "string", "maxLength": 40},
                         "before_id": {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}})


def _records(target, args, scopes):
    view = args["view"]
    filters = set(args) - {"view", "vehicle_id"}
    if view == "calendar":
        if filters != {"month"}:
            raise ToolError(Error.INVALID_ARGUMENT)
    elif "month" in args or ("before_time" in args) != ("before_id" in args) or (view == "summary" and filters):
        raise ToolError(Error.INVALID_ARGUMENT)
    if not mate.is_reev_car():
        raise ToolError(Error.UNSUPPORTED_CAPABILITY)
    if view == "summary":
        return {"consumption": mate.reev_total_consumption(), "fuel": mate.reev_fuel_summary()}

    db = mate._get()
    detected = view == "detected"
    table = "fuel_detected" if detected else "fuel_purchases"
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        raise ToolError(Error.NOT_READY)
    if view == "calendar":
        return _calendar(db, target.local_id, args["month"])
    fields = "id, ts, liters, fuel_before_pct, "
    fields += "ts_from, fuel_after_pct" if detected else "total_cost, price_per_l"
    if not detected and {"record_text", "location"} <= scopes:
        fields += ", note"
    query = f"SELECT {fields} FROM {table} WHERE vehicle_id=?"
    params = [target.local_id]
    if detected:
        query += " AND status='pending'"
    if "before_time" in args:
        query += " AND (ts,id) < (?,?)"
        params.extend([args["before_time"], args["before_id"]])
    limit = args.get("limit", 50)
    rows = [dict(row) for row in db.execute(query + " ORDER BY ts DESC,id DESC LIMIT ?", (*params, limit + 1))]
    cursor = None
    if len(rows) > limit:
        rows.pop()
        cursor = dict(before_time=rows[-1]["ts"], before_id=rows[-1]["id"])
    if detected:
        for row in rows:
            row["capped"] = mate._fill_is_capped(row["fuel_after_pct"])
    return {"items": rows, "next": cursor}


def _calendar(db, vehicle, month):
    days = {}
    total = dict(count=0, liters=0.0, cost=0.0, has_cost=False)
    for row in db.execute("SELECT ts, liters, total_cost FROM fuel_purchases WHERE vehicle_id=? "
                          "ORDER BY ts DESC,id DESC", (vehicle,)):
        dt = mate._local_dt(row["ts"])
        if dt is None or dt.strftime("%Y-%m") != month:
            continue
        day = days.setdefault(dt.day, dict(count=0, liters=0.0, cost=0.0, has_cost=False))
        for node in (day, total):
            node["count"] += 1
            node["liters"] = round(node["liters"] + row["liters"], 2)
            if row["total_cost"] is not None:
                node["cost"] = round(node["cost"] + row["total_cost"], 2)
                node["has_cost"] = True
    return {"month": month, "days": days, "total": total}


def invoke(app, scope, principal, arguments):
    return scoped(app, arguments, lambda target, args, now: _records(target, args, principal.scopes))
