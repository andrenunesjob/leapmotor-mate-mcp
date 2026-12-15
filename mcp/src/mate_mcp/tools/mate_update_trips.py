"""Local trip edits and explicit, location-scoped enrichments."""
import db_reader as mate
import demo

from ..results import Error, ToolError
from . import _records as records


_NAME = "mate_update_trips"
_TARGET = {"trip_id": records.ID}
_PAIR = records.fields({**_TARGET, "other_id": records.ID},
                       {"gap_min": {"type": "integer", "minimum": mate.TRIP_MERGE_GAP_MIN,
                                    "maximum": mate.TRIP_MERGE_GAP_MAX}})
_LOG_TEXT = {"type": ["string", "null"], "maxLength": mate.TRIP_LOG_TEXT_MAX}
DEFINITION = records.definition(_NAME, "Edit a verified trip. Omitted metadata stays unchanged. Null clears a "
                                "field. Official energy requires a stable stored reading.", {
    "metadata": records.fields(_TARGET, {
        "note": records.NOTE, "purpose": _LOG_TEXT, "business_partner": _LOG_TEXT,
        "drive_mode": {"enum": [*mate.DRIVE_MODES, None]}, "one_pedal": {"type": ["boolean", "null"]},
        "classification": {"enum": [*mate.TRIP_CLASSES, None]},
    }, patch=True),
    "merge": _PAIR, "merge_preview": _PAIR,
    **{key: records.fields(_TARGET) for key in ("unmerge", "delete", "use_official_energy",
                                                "revert_official_energy", "calc_elevation", "lookup_places")},
})


def _plan(db, vid, action, args):
    tid = args["trip_id"]
    if action in ("merge_preview", "merge"):
        return records.merge(db, "trips", vid, tid, args["other_id"], args.get("gap_min", mate.TRIP_MERGE_GAP_DEFAULT))
    group = records.group(db, "trips", tid, vid)
    root = group[0]["id"]
    if root != tid and action != "metadata":
        raise ToolError(Error.INVALID_ARGUMENT)
    preview = {"trip_id": root, "members": len(group)}
    if action == "metadata":
        patch = {k: v for k, v in args.items() if k != "trip_id"}
        preview.update({f"change_{k}": True for k in patch})
    if action == "use_official_energy" and (not group[0]["ec_stable"] or group[0]["ec_kwh"] is None):
        raise ToolError(Error.NOT_READY)
    if action == "calc_elevation" and mate.get_setting("elevation_enabled", "1") != "1":
        raise ToolError(Error.INTEGRATION_UNAVAILABLE)

    if action == "lookup_places":
        trip = mate._trip_group_stats(group[0], group[1:])
        points = [(trip.get(f"{side}_lat"), trip.get(f"{side}_lon")) for side in ("start", "end")]

    def apply():
        out = {"trip_id": root}
        if action == "metadata":
            mate.patch_trip_metadata(tid, patch)
        elif action == "unmerge":
            out["restored"] = mate.unmerge_trip(root)["restored"]
        elif action == "delete":
            mate.delete_trip(root)
        elif action == "use_official_energy":
            if not mate.apply_ec_trip_energy(root):
                raise ToolError(Error.NOT_READY)
        elif action == "revert_official_energy":
            if not mate.revert_trip_ec(root):
                raise ToolError(Error.NOT_READY)
        elif not demo.is_demo():
            if action == "calc_elevation":
                import elevation_enrich
                if not elevation_enrich.recalc_trip(root)["ok"]:
                    raise ToolError(Error.INTEGRATION_UNAVAILABLE)
            elif action == "lookup_places":
                records.lookup(points)
        return out

    return records.Plan(group, preview, apply)


async def invoke_async(app, context, principal, arguments):
    if arguments["action"] in ("lookup_places", "calc_elevation") and "location" not in principal.scopes:
        raise ToolError(Error.FORBIDDEN)
    return await records.run(app, context, arguments, _NAME, _plan, preview_only=arguments["action"] == "merge_preview")
