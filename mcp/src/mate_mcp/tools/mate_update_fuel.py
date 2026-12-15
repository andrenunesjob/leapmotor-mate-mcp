"""REEV fuel entries and single-use refuel detections."""
import db_reader as mate
import demo

from ..results import Error, ToolError
from . import _records as records


_NAME = "mate_update_fuel"
_TARGET = {"purchase_id": records.ID}
_DETECTION = {"detection_id": records.ID}
_PAYMENT = {"price_per_l": records.POSITIVE, "total_cost": records.POSITIVE, "note": records.NOTE}
DEFINITION = records.definition(_NAME, "Edit a verified REEV purchase. Supply a unit price or total for "
                                "new purchases and refuel confirmations. Auto notes require location.", {
    "add": records.fields({"ts": records.TIME, "liters": records.POSITIVE}, _PAYMENT),
    "edit": records.fields(_TARGET, {**_PAYMENT, "ts": records.TIME, "liters": records.POSITIVE}, patch=True),
    "delete": records.fields(_TARGET),
    "confirm_detected": records.fields(_DETECTION, {**_PAYMENT, "liters": records.POSITIVE}),
    "dismiss_detected": records.fields(_DETECTION),
    "auto_note": records.fields(_TARGET),
})


def _plan(db, vid, action, args):
    if not mate.is_reev_car():
        raise ToolError(Error.UNSUPPORTED_CAPABILITY)
    values = args.copy()
    if action in ("add", "confirm_detected") and not (values.keys() & {"price_per_l", "total_cost"}):
        raise ToolError(Error.INVALID_ARGUMENT)
    if "price_per_l" in values:
        values.pop("total_cost", None)
    if action == "add":
        return records.Plan(values, {"liters": args["liters"]},
                            lambda: {"purchase_id": mate.add_fuel_purchase(**values, vehicle_id=vid)})
    if "detection_id" in values:
        did = values.pop("detection_id")
        row = records.owned(db, "fuel_detected", did, vid)
        if row["status"] != "pending":
            raise ToolError(Error.NOT_FOUND)

        def consume():
            if action == "confirm_detected":
                return {"purchase_id": mate.confirm_fuel_detected(did, **values)}
            if not mate.dismiss_fuel_detected(did):
                raise ToolError(Error.CONFLICT)
            return {}

        return records.Plan(row, {"detection_id": did, "liters": values.get("liters", row["liters"])}, consume)
    pid = values.pop("purchase_id")
    row = records.owned(db, "fuel_purchases", pid, vid)

    def apply():
        out = {"purchase_id": pid}
        if action == "edit":
            if "note" in values and values["note"] is None:
                values["note"] = ""
            if not mate.update_fuel_purchase(pid, **values):
                raise ToolError(Error.NOT_FOUND)
        elif action == "delete":
            if not mate.delete_fuel_purchase(pid):
                raise ToolError(Error.NOT_FOUND)
        elif not demo.is_demo():
            note = mate.generate_fuel_auto_note(pid, mate.get_setting("geocoder_provider"), mate.get_secret("geocoder_key"))
            if not note:
                raise ToolError(Error.INTEGRATION_UNAVAILABLE)
            out["note"] = note[:1000]
        return out

    return records.Plan(row, {"purchase_id": pid, "liters": row["liters"]}, apply)


async def invoke_async(app, context, principal, arguments):
    args = arguments.copy()
    if args["action"] == "auto_note" and "location" not in principal.scopes:
        raise ToolError(Error.FORBIDDEN)
    if "ts" in args:
        args["ts"] = records.utc(args["ts"])
    response = await records.run(app, context, args, _NAME, _plan)
    if "record_text" not in principal.scopes:
        response.structuredContent.pop("note", None)
    return response
