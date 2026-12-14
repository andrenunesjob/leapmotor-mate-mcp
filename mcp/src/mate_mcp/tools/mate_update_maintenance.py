"""Vehicle-specific service logs, grouped visits, tyre wear and baseline."""
import db_reader as mate
import maintenance

from ..results import Error, ToolError
from . import _records as records


_NAME = "mate_update_maintenance"
_SERVICE = {"type": "string", "maxLength": 100, "pattern": "^[a-z0-9_]+$"}
_DETAILS = {"km": records.NUMBER, "cost": records.NUMBER, "note": {**records.NOTE, "maxLength": 200}}
DEFINITION = records.definition(_NAME, "Change a verified vehicle's service records. Use local ISO dates, "
                                "kilometres and the configured currency.", {
    "log": records.fields({"date": records.DATE, "service_type": _SERVICE}, _DETAILS),
    "unlog": records.fields({"service_type": _SERVICE}),
    "add_event": records.fields({"date": records.DATE, "kind": {"enum": list(maintenance.EVENT_KINDS)}}, _DETAILS),
    "delete_event": records.fields({"event_id": records.ID}),
    "add_visit": records.fields({"date": records.DATE, "service_types": {
        "type": "array", "items": _SERVICE, "minItems": 1, "maxItems": 100, "uniqueItems": True}}, _DETAILS),
    "set_tyre_prior_km": records.fields({"winter": records.NUMBER, "summer": records.NUMBER}),
    "set_baseline": records.fields({"date": records.DATE}, {"km": records.NUMBER}),
})


def _plan(db, vid, action, args):
    vehicle, _ = mate.get_vehicle()
    if not vehicle or vehicle["id"] != vid:
        raise ToolError(Error.NOT_FOUND)
    if "date" in args and not maintenance._iso_day(args["date"]):
        raise ToolError(Error.INVALID_ARGUMENT)
    if action in ("log", "unlog", "add_visit"):
        pack = maintenance.load_pack(vehicle["car_type"]) or {"items": []}
        known = {item["service_type"] for item in pack["items"]}
        services = args.get("service_types") or [args["service_type"]]
        if not known.issuperset(services):
            raise ToolError(Error.INVALID_ARGUMENT)
    if action == "delete_event":
        eid = args["event_id"]
        event = records.owned(db, "maintenance_logs", eid, vid)
        if not event["service_type"].startswith("event_"):
            raise ToolError(Error.NOT_FOUND)
        linked = [dict(r) for r in db.execute("SELECT * FROM maintenance_logs WHERE visit_id=? ORDER BY id", (eid,))]
        if any(row["vehicle_id"] != vid for row in linked):
            raise ToolError(Error.NOT_FOUND)

        def remove():
            maintenance.delete_event(vid, eid)
            return {"event_id": eid}

        return records.Plan([event, linked], {"event_id": eid, "visit_items": len(linked)}, remove)
    if action == "unlog":
        log = db.execute("SELECT * FROM maintenance_logs WHERE vehicle_id=? AND service_type=? "
                         "ORDER BY done_date DESC,id DESC LIMIT 1", (vid, args["service_type"])).fetchone()
        if not log:
            raise ToolError(Error.NOT_FOUND)
        facts = dict(log)
    else:
        facts = args

    def apply():
        day = args.get("date")
        km = args.get("km")
        note = (args.get("note") or "").strip()
        cost = args.get("cost")
        if action == "unlog":
            maintenance.delete_log(vid, args["service_type"])
        elif action == "log":
            maintenance.add_log(vid, args["service_type"], day, km, note, cost)
        elif action == "add_event":
            if maintenance.add_event(vid, args["kind"], day, km, note, cost):
                raise ToolError(Error.INVALID_ARGUMENT)
            return {"event_id": db.execute("SELECT last_insert_rowid()").fetchone()[0]}
        elif action == "add_visit":
            if maintenance.add_visit(vehicle, args["service_types"], day, km, note, cost):
                raise ToolError(Error.INVALID_ARGUMENT)
            return {"event_id": db.execute("SELECT visit_id FROM maintenance_logs WHERE id=last_insert_rowid()").fetchone()[0]}
        elif action == "set_tyre_prior_km":
            maintenance.set_tyre_prior_km(args["winter"], args["summer"])
        elif action == "set_baseline":
            maintenance.set_baseline(day, km if km is not None else maintenance.get_baseline()[1])
        return {}

    return records.Plan(facts, {k: v for k, v in args.items() if k not in ("note", "service_types")}, apply)


async def invoke_async(app, context, principal, arguments):
    return await records.run(app, context, arguments, _NAME, _plan)
