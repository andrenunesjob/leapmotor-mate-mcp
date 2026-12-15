"""Charge edits share Mate's pricing cascade and the browser's CSV matching plan."""
from collections import Counter
import csv

import charge_import
import charger_locator
import db_reader as mate
import demo

from ..results import Error, ToolError
from . import _records as records


_NAME = "mate_update_charges"
_TARGET = {"charge_id": records.ID}
_PAIR = records.fields({**_TARGET, "other_id": records.ID})
_KWH = {**records.NUMBER, "maximum": 500}
_SOC = {**records.NUMBER, "maximum": 100}
_MANUAL = {"started_at": records.TIME, "energy_kwh": records.POSITIVE}
_OPTIONAL = {"cost": records.NUMBER, "charge_type": {"enum": [*mate.CHARGE_TYPES, "DC"]},
             "ended_at": records.TIME, "start_soc": _SOC, "end_soc": _SOC, "odometer_km": records.POSITIVE}
_LABEL = {"type": "string", "maxLength": 200, "pattern": r"\S"}
_LOCATION = {"set_place", "relocate", "relocate_confirm", "set_station_name", "lookup_address"}
DEFINITION = records.definition(_NAME, "Edit verified charges. Manual edits replace the typed fields. Times "
                                "require offsets. Use import_csv with dry_run to preview the same CSV.", {
    "merge": _PAIR, "merge_preview": _PAIR,
    **{key: records.fields(_TARGET) for key in ("unmerge", "delete", "relocate", "relocate_cancel", "lookup_address")},
    "add_manual": records.fields(_MANUAL, _OPTIONAL),
    "edit_manual": records.fields({**_TARGET, **_MANUAL}, _OPTIONAL),
    "metadata": records.fields({**_TARGET, "note": records.NOTE}),
    "fix_times": records.fields({**_TARGET, "started_at": records.TIME, "ended_at": records.TIME}),
    "set_type": records.fields({**_TARGET, "location_type": {"enum": list(mate.CHARGE_TYPES)}}),
    "set_free": records.fields({**_TARGET, "free": records.BOOL}),
    "set_gross_kwh": records.fields({**_TARGET, "gross_kwh": _KWH}),
    "set_solar_kwh": records.fields({**_TARGET, "solar_kwh": _KWH}),
    "set_cost": records.fields({**_TARGET, "cost": {**records.NUMBER, "type": ["number", "null"]}}),
    "set_place": records.fields({**_TARGET, "place_id": {**records.ID, "type": ["integer", "null"]}}),
    "set_station_name": records.fields({**_TARGET, "name": _LABEL}),
    "relocate_confirm": records.fields({**_TARGET, "name": _LABEL},
                                       {"url": {"type": "string", "pattern": "^https://", "maxLength": 500}}),
    "import_csv": records.fields({"csv": {"type": "string", "maxLength": 1_000_000}}, {"dry_run": records.BOOL}),
})


def _import(db, vid, text):
    if len(text.encode("utf-8")) > 1_000_000:
        raise ToolError(Error.INVALID_ARGUMENT)
    try:
        rows, errors = charge_import.parse_charge_csv(text.removeprefix("\ufeff"), tz=mate._local_tz())
    except (csv.Error, ValueError, OverflowError):
        raise ToolError(Error.INVALID_ARGUMENT) from None
    plan = mate.charge_import_plan(db, rows, vid)
    roots = {match["merged_into_id"] or match["id"] for kind, _, match in plan if kind == "filled"}
    groups = [records.group(db, "charges", root, vid) for root in sorted(roots)]
    counts = Counter(kind for kind, _, _ in plan)
    preview = {"add": counts["added"], "update_odometer": counts["filled"], "unchanged": counts["unchanged"],
               "rejected": len(errors) + counts["rejected"]}

    def apply():
        mate.apply_charge_import(db, plan, vid)
        return {"preview": preview}

    return records.Plan((plan, groups), preview, apply)


def _station(action, charge, args):
    cid = charge["id"]
    if action == "relocate_confirm":
        mate.set_charge_location_name(cid, args["name"].strip(), args.get("url"))
    elif action == "set_station_name":
        name = args["name"].strip()
        poi = charger_locator.parse_ocm_id(name)
        if not poi:
            mate.set_charge_location_name(cid, name)
        elif not demo.is_demo():
            station, reason = charger_locator.ocm_station_by_id(poi)
            if reason or not station:
                raise ToolError(Error.INTEGRATION_UNAVAILABLE)
            mate.set_charge_location_name(cid, station["name"][:200], station["url"])
    elif not demo.is_demo():
        lat, lon = charge["latitude"], charge["longitude"]
        if not mate.has_gps_fix(lat, lon):
            raise ToolError(Error.NOT_READY)
        if action == "lookup_address":
            records.lookup([(lat, lon)])
        else:
            options, ok = charger_locator.find_station_candidates(lat, lon)
            if not ok:
                raise ToolError(Error.INTEGRATION_UNAVAILABLE)
            if len(options) == 1:
                mate.set_charge_location_name(cid, options[0].get("name") or "", options[0].get("url"))
            else:
                return {"candidates": [{"name": o.get("name"), "url": o.get("url")} for o in options]}
    return {}


def _plan(db, vid, action, args):
    if action == "import_csv":
        return _import(db, vid, args["csv"])
    if action == "add_manual":
        return records.Plan(args, {"energy_kwh": args["energy_kwh"]},
                            lambda: {"charge_id": mate.add_manual_charge(**args)})
    cid = args["charge_id"]
    if action in ("merge_preview", "merge"):
        return records.merge(db, "charges", vid, cid, args["other_id"], mate.CHARGE_MERGE_GAP_DEFAULT)
    group = records.group(db, "charges", cid, vid)
    charge = next(row for row in group if row["id"] == cid)
    facts = {"group": group}
    if action == "unmerge" and group[0]["id"] != cid:
        raise ToolError(Error.INVALID_ARGUMENT)
    if action == "set_place" and args["place_id"] is not None:
        facts["place"] = records.owned(db, "charging_places", args["place_id"], vid)
    if action == "set_free" and charge["location_type"] != "HOME":
        raise ToolError(Error.INVALID_ARGUMENT)
    if action in {"set_gross_kwh", "set_solar_kwh"} and charge["location_type"] not in mate.CHARGE_TYPES:
        raise ToolError(Error.INVALID_ARGUMENT)
    if action == "set_gross_kwh" and mate._charges_have_gross_from(db):
        rows = [dict(r) for r in db.execute("SELECT * FROM charges WHERE gross_kwh_from=? ORDER BY id", (cid,))]
        if any(row["vehicle_id"] != vid for row in rows):
            raise ToolError(Error.NOT_FOUND)
        facts["prior"] = rows

    def apply():
        out = {"charge_id": cid}
        if action == "metadata":
            mate.save_charge_note(cid, args["note"])
        elif action == "delete":
            mate.delete_charge(cid)
        elif action == "unmerge":
            out["restored"] = mate.unmerge_charges(cid)["restored"]
        elif action == "edit_manual":
            if not mate.update_manual_charge(**args):
                raise ToolError(Error.INVALID_ARGUMENT)
        elif action == "fix_times":
            if mate.set_reconstructed_charge_times(**args):
                raise ToolError(Error.INVALID_ARGUMENT)
        elif action == "relocate_cancel":
            return out
        elif action in _LOCATION and action != "set_place":
            out.update(_station(action, charge, args))
        else:
            method = {"set_type": mate.update_charge_type, "set_place": mate.assign_charging_place,
                      "set_cost": mate.set_charge_cost, "set_free": mate.set_charge_free,
                      "set_gross_kwh": mate.set_charge_gross_kwh, "set_solar_kwh": mate.set_charge_solar_kwh}[action]
            if method(**args).get("error"):
                raise ToolError(Error.INVALID_ARGUMENT)
        if action.startswith("set_") or action in ("edit_manual", "fix_times"):
            changes = []
            for old in group:
                cost = records.owned(db, "charges", old["id"], vid)["cost"]
                if cost != old["cost"]:
                    changes.append({"charge_id": old["id"], "old_cost": old["cost"], "new_cost": cost})
            out.update(prices=changes, currency=mate.get_currency_code())
        return out

    return records.Plan(facts, {"charge_id": cid, "members": len(group)}, apply)


async def invoke_async(app, context, principal, arguments):
    args = arguments.copy()
    if args["action"] in _LOCATION and "location" not in principal.scopes:
        raise ToolError(Error.FORBIDDEN)
    for field in ("started_at", "ended_at"):
        if field in args:
            args[field] = records.utc(args[field])
    if "ended_at" in args and args["ended_at"] <= args["started_at"]:
        raise ToolError(Error.INVALID_ARGUMENT)
    preview = args["action"] == "merge_preview" or args.pop("dry_run", False)
    return await records.run(app, context, args, _NAME, _plan, preview_only=preview)
