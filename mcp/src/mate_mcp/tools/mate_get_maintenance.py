"""Use the native maintenance projections without browser tyre migration."""
import db_reader as mate
import maintenance

from ..results import Error, ToolError
from .mate_get_statistics import definition, scoped


DEFINITION = definition("mate_get_maintenance", "Read service intervals, logged visits and recorded tyre seasons.",
                        {"limit": {"type": "integer", "minimum": 1, "maximum": 200},
                         "before_date": {"type": "string", "format": "date", "maxLength": 10},
                         "before_id": {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}})


def _maintenance(target, args, now, scopes):
    view = args["view"]
    if ("before_date" in args) != ("before_id" in args) or (
            view != "history" and ("limit" in args or "before_id" in args)):
        raise ToolError(Error.INVALID_ARGUMENT)
    if view == "tyres":
        seasons = maintenance.tyre_seasons(target.local_id, now.astimezone(mate._local_tz()).date(),
                                             preview_legacy=True)
        if seasons is None:
            raise ToolError(Error.NOT_READY)
        return seasons
    if view == "due":
        vehicle, _ = mate.get_vehicle()
        status = mate.get_latest_status() or {}
        due = maintenance.compute(vehicle, status.get("odometer_km"), mate.get_language())
        if not due["has_pack"]:
            raise ToolError(Error.UNSUPPORTED_CAPABILITY)
        return {key: due[key] for key in ("verified", "summary", "rows", "baseline_date", "baseline_explicit")}
    rows = maintenance.events(target.local_id)
    if "before_date" in args:
        rows = [r for r in rows if (r["date"], r["id"]) < (args["before_date"], args["before_id"])]
    limit = args.get("limit", 50)
    items = rows[:limit]
    if not {"record_text", "location"} <= scopes:
        for item in items:
            item.pop("note", None)
    cursor = None
    if len(rows) > limit:
        cursor = dict(before_date=items[-1]["date"], before_id=items[-1]["id"])
    return {"items": items, "next": cursor}


def invoke(app, scope, principal, arguments):
    return scoped(app, arguments, lambda target, args, now: _maintenance(target, args, now, principal.scopes))
