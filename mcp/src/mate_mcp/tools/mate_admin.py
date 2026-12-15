"""Administrative tools share authorization, confirmation and redacted audit with all other writes."""
import base64
from contextlib import nullcontext

import db_reader as mate
import demo
from mcp import types

from .. import confirm, operations
from ..catalog import CATALOG
from ..fingerprint import fingerprint
from ..results import Error, Outcome, ToolError
from ..vehicles import Vehicles
from . import _administration as admin
from ._controls import VEHICLE, TOKEN

SECRET = {"type": "string", "minLength": 1, "maxLength": 1024, "pattern": r"\S"}
BOOL = {"type": "boolean"}
CAR = {"vehicle_id": VEHICLE}
ACTIONS = {
    "account_link": ({"user": SECRET, "password": SECRET, "pin": SECRET},
                     {"battery_kwh": {"type": "number", "exclusiveMinimum": 0, "maximum": 300}, "is_reev": BOOL}),
    "logout": ({}, {}), "set_pin": ({**CAR, "pin": SECRET}, {}),
    "set_web_password": ({"password": {"type": ["string", "null"], "minLength": 8, "maxLength": 1024}}, {}),
    "backup": ({}, {}), "list_backups": ({}, {}),
    "restore": ({"name": {"type": "string", "pattern": "^" + operations.NAME + "$"}}, {}),
    "factory_reset": ({}, {}), "demo_mode": ({"enabled": BOOL}, {}),
    "missed_charges": (CAR, {}), "charger_locator_backfill": (CAR, {}),
    "diagnostics": ({}, {**CAR, "bundle": BOOL}),
    "operation_status": ({"operation_id": {"type": "string", "pattern": "^op_[0-9a-f]{32}$"}}, {}),
    "research_consent": ({"accepted": BOOL}, {}),
    "research_logbook": (CAR, {"note": {"type": "string", "maxLength": 2000, "pattern": r"\S"}}),
    "research_bundle": (CAR, {}),
}
if set(ACTIONS) != set(CATALOG["mate_admin"].actions):
    raise ValueError("Incomplete administration catalog")

DEFINITION = types.Tool(
    name="mate_admin", description="Manage Mate. Backups stay on the server. Check operation_status after restart. "
    "Password null clears web login. Diagnostics uses cached data only. Research requires an eligible build.",
    annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True),
    inputSchema={"type": "object", "properties": {"action": {"enum": list(ACTIONS)}}, "oneOf": [
        {"properties": {"action": {"const": action}, **required, **optional, "confirmation_token": TOKEN},
         "required": ["action", *required], "additionalProperties": False}
        for action, (required, optional) in ACTIONS.items()]},
    outputSchema={"type": "object", "required": ["outcome"], "additionalProperties": False, "properties": {
        "outcome": {"enum": ["done", "unknown", "cancelled", "confirmation_required"]},
        "target": {"type": "string"}, "summary": {"type": "string"}, "confirmation_token": TOKEN,
        "preview": {"type": "object"}, "demo": BOOL, "restart": BOOL, "vehicle_id": VEHICLE,
        "operation_id": {"type": "string"}, "status": {"enum": ["pending", "complete", "failed"]},
        "check_after_seconds": {"type": "integer"}, "count": {"type": "integer"}, "configured": {"type": "integer"},
        "backup": {"type": "object"}, "backups": {"type": "array"}, "diagnostics": {"type": "object"},
        "entries": {"type": "array"}}})


async def invoke_async(app, context, principal, arguments):
    args = arguments.copy()
    action = args.pop("action")
    options = {"confirmation_token": args.pop("confirmation_token")} if "confirmation_token" in args else {}
    vehicle = args.pop("vehicle_id", None)
    destination = vehicle or "instance"
    vehicles = Vehicles(app.store)
    files, result = [], {}

    def prepare(target):
        admin.validate(action, args, principal.scopes)
        facts = admin.effect(app.store, action, args, target)
        values = [confirm.Value(k, v, "secret" if k in ("user", "password", "pin", "note") else "public")
                  for k, v in args.items()]
        if action in ("missed_charges", "charger_locator_backfill", "factory_reset"):
            values.append(confirm.Value("count", len(facts[-1]), "public"))
        summary = {"factory_reset": "Erase all Mate data and settings and restart",
                   "restore": "Replace the Mate database and restart", "logout": "Remove account credentials and PINs",
                   "account_link": "Link the submitted account and configure its vehicles",
                   "set_web_password": "Clear web login" if args.get("password", True) is None else "Set web password"}
        preview = confirm.Preview(summary.get(action, action.replace("_", " ").capitalize()),
                                  tuple(values), destination, fingerprint([action, facts, args]))
        return preview, facts

    def resolve(_):
        return (vehicles.with_local(vehicle, prepare) if vehicle else prepare(None))[0]

    def enter(approved):
        def work():
            try:
                target = vehicles.with_local(vehicle, lambda t: t) if vehicle else None
                transaction = mate.record_transaction() if action in ("missed_charges", "set_pin") else nullcontext()
                with mate.vehicle_scope(target.local_id if target else None), transaction:
                    actual, facts = prepare(target)
                    if actual != approved:
                        raise confirm.NoWrite(Error.CONFLICT)
                    result.update(admin.apply(app.store, action, args, target, facts,
                                              context.request.scope["mate_mcp.exchange"], files))
            except ToolError as exc:
                raise confirm.NoWrite(Error(exc.details["code"])) from None
            return Outcome.DONE
        return work

    reply = await confirm.run(app, context, "admin." + action, destination, args, resolve, enter, **options)
    if reply.structuredContent.get("outcome") == "done":
        reply.structuredContent.update(result, demo=demo.is_demo())
        if vehicle:
            reply.structuredContent["vehicle_id"] = vehicle
        for name, mime, body in files:
            reply.content.append(types.EmbeddedResource(type="resource", resource=types.BlobResourceContents(
                uri="mate-export://local/" + name, mimeType=mime, blob=base64.b64encode(body).decode("ascii"))))
    return reply
