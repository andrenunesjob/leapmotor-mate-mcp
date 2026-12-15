"""One record mutation per worker, with a second ownership check under Mate's write lock."""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

import anyio
import db_reader as mate
import demo
from mcp import types

from .. import confirm
from ..catalog import CATALOG
from ..fingerprint import fingerprint
from ..results import Error, Outcome, ToolError
from ..server import result
from ..vehicles import Vehicles


ID = {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}
NUMBER = {"type": "number", "minimum": 0, "maximum": 1e12}
POSITIVE = {"type": "number", "exclusiveMinimum": 0, "maximum": 1e12}
NOTE = {"type": ["string", "null"], "maxLength": 1000}
DATE = {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
TIME = {"type": "string", "format": "date-time", "maxLength": 40}
BOOL = {"type": "boolean"}


def fields(required=None, optional=None, *, patch=False):
    required = required or {}
    return {"properties": {**required, **(optional or {})}, "required": list(required),
            **({"anyOf": [{"required": [k]} for k in optional]} if patch else {})}


def definition(name, description, actions):
    tool = CATALOG[name]
    if set(tool.actions) != set(actions):
        raise ValueError(f"Missing action contract for {name}")
    common = {"vehicle_id": {"type": "string", "pattern": "^v_[0-9a-f]{32}$"},
              "confirmation_token": {"type": "string", "pattern": "^[a-zA-Z0-9_-]{43}$"}}
    variants = []
    for action, schema in actions.items():
        variants.append({**schema, "properties": {**common, "action": {"const": action}, **schema["properties"]},
                         "required": ["vehicle_id", "action", *schema["required"]], "additionalProperties": False})
    return types.Tool(
        name=name, description=description,
        annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=tool.open_world),
        inputSchema={"type": "object", "properties": {"action": {"enum": list(tool.actions)}}, "oneOf": variants},
        outputSchema={"type": "object", "required": ["outcome"], "properties": {
            "outcome": {"enum": ["done", "cancelled", "unknown", "confirmation_required"]},
            "preview": {"type": "object"}, "summary": {"type": "string"}, "target": common["vehicle_id"],
            "confirmation_token": common["confirmation_token"], "demo": BOOL, "vehicle_id": common["vehicle_id"],
            "trip_id": ID, "charge_id": ID, "purchase_id": ID, "event_id": ID,
            "restored": {"type": "integer"}, "candidates": {"type": "array"}, "note": NOTE,
            "prices": {"type": "array"}, "currency": {"type": "string"},
            "as_of": TIME, "source": {"enum": ["demo", "mate"]},
        }, "additionalProperties": False})


def utc(value):
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            raise ValueError
        return dt.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        raise ToolError(Error.INVALID_ARGUMENT) from None


@dataclass(frozen=True)
class Plan:
    facts: object
    preview: dict
    apply: Callable[[], dict]


def owned(db, table, record_id, vid):
    row = db.execute(f"SELECT * FROM {table} WHERE id=? AND vehicle_id=?", (record_id, vid)).fetchone()
    if not row:
        raise ToolError(Error.NOT_FOUND)
    return dict(row)


def group(db, table, record_id, vid):
    rows = mate.record_group(db, table, record_id, vid)
    if not rows:
        raise ToolError(Error.NOT_FOUND)
    return rows


def merge(db, table, vid, first, second, gap):
    left, right = group(db, table, first, vid), group(db, table, second, vid)
    if first == second or left[0]["id"] != first or right[0]["id"] != second:
        raise ToolError(Error.INVALID_ARGUMENT)
    method = mate.merge_trips if table == "trips" else mate.merge_charges

    def perform(preview=False):
        merged = method(first, second, gap, preview=preview)
        if not merged["ok"]:
            raise ToolError(Error.INVALID_ARGUMENT)
        return merged["parent_id"]

    root = perform(preview=True)
    preview = {"first_id": first, "second_id": second, "parent_id": root, "members": len(left) + len(right)}
    return Plan(left + right, preview, lambda: {f"{table[:-1]}_id": perform()})


async def run(app, context, arguments, name, planner, *, preview_only=False):
    args = arguments.copy()
    vehicle_id = args.pop("vehicle_id")
    action = args.pop("action")
    options = {"confirmation_token": args.pop("confirmation_token")} if "confirmation_token" in args else {}
    operation = f"{name.removeprefix('mate_')}.{action}"
    vehicles = Vehicles(app.store)
    output = {}

    def prepare(target):
        plan = planner(mate._get(), target.local_id, action, args)
        summary = operation.replace("_", " ").replace(".", " / ").capitalize()
        values = tuple(confirm.Value(key, value, "public") for key, value in plan.preview.items())
        effect = fingerprint([target.binding, target.local_id, target.vin, plan.facts])
        return plan, confirm.Preview(summary, values, vehicle_id, effect)

    def resolve(principal):
        return vehicles.with_local(vehicle_id, lambda t: prepare(t)[1])

    if preview_only:
        if options:
            raise ToolError(Error.INVALID_ARGUMENT)
        preview = await anyio.to_thread.run_sync(resolve, None)
        return result({"outcome": "done", **preview.project(set())}, text=preview.summary)

    def enter(accepted):
        def execute(target):
            plan, actual = prepare(target)
            if actual != accepted:
                raise confirm.NoWrite(Error.CONFLICT)
            # Native address sweeps take the provider lock before the database writer.
            # Capture verified points here and let the cache take its own lock later.
            if action in ("lookup_address", "lookup_places"):
                return plan.apply
            try:
                output.update(plan.apply())
            except ValueError:
                raise confirm.NoWrite(Error.INVALID_ARGUMENT) from None

        def work():
            try:
                with mate.record_transaction():
                    lookup_places = vehicles.with_local(vehicle_id, execute)
                if lookup_places:
                    output.update(vehicles.with_local(vehicle_id, lambda _: lookup_places()))
            except ToolError as error:
                raise confirm.NoWrite(Error(error.details["code"])) from None
            return Outcome.DONE

        return work

    response = await confirm.run(app, context, operation, vehicle_id, args, resolve, enter, **options)
    if response.structuredContent.get("outcome") == "done":
        response.structuredContent.update(output, vehicle_id=vehicle_id, demo=demo.is_demo(),
                                          as_of=datetime.now(timezone.utc).isoformat(),
                                          source="demo" if demo.is_demo() else "mate")
    return response


def lookup(points):
    import place_lookup
    valid = [(lat, lon) for lat, lon in points if mate.has_gps_fix(lat, lon)]
    if not valid:
        raise ToolError(Error.NOT_READY)
    if place_lookup.look_up_now(valid)["failed"]:
        raise ToolError(Error.INTEGRATION_UNAVAILABLE)
