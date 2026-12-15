"""Common confirmation and output contracts for targeted integrations."""
from mcp import types

from .. import commands, confirm
from ..catalog import CATALOG
from ..fingerprint import fingerprint
from ..results import Error, Outcome, ToolError
from ..config import require_scope
from ..vehicles import Vehicles
from ._controls import OUTPUT, TOKEN, VEHICLE

TEXT = {"type": "string", "minLength": 1, "maxLength": 128}
TEMP = {"type": "integer", "minimum": 18, "maximum": 32}
BOOL = {"type": "boolean"}
SEAT = {"enum": ["off", "heat", "vent"]}
PRESET = {"enum": ["cool", "heat", "vent", "defrost", "none"]}
DESTINATION = {
    "name": TEXT, "address": {"type": "string", "maxLength": 256},
    "lat": {"type": "number", "minimum": -90, "maximum": 90},
    "lon": {"type": "number", "minimum": -180, "maximum": 180},
}
BUNDLE = {"type": "object", "additionalProperties": False, "minProperties": 1, "properties": {
    "ac_preset": PRESET, "ac_temperature": TEMP, "steering": BOOL, "mirror": BOOL,
    "seats": {"type": "object", "additionalProperties": False,
              "properties": dict.fromkeys(("driver", "copilot", "left_rear", "right_rear"), SEAT)},
    "dest": {"type": "object", "properties": DESTINATION, "required": list(DESTINATION),
             "additionalProperties": False},
}}


def definition(name, description, variants, *, instance=False):
    tool = CATALOG[name]
    if set(variants) != set(tool.actions or (None,)):
        raise ValueError(name)
    schemas = []
    for action, fields in variants.items():
        required = {} if instance else {"vehicle_id": VEHICLE}
        if action:
            required["action"] = {"const": action}
        required.update(fields)
        schemas.append({"properties": {**required, "confirmation_token": TOKEN},
                        "required": list(required), "additionalProperties": False})
    inputs = {"type": "object", "oneOf": schemas}
    if tool.actions:
        inputs["properties"] = {"action": {"enum": list(tool.actions)}}
    outputs = {**OUTPUT["properties"], "outcome": {"enum": [o.value for o in Outcome]},
               "target": {"type": "string"}, "steps": {"type": "array", "items": {"type": "object"}},
               "timezone": TEXT, "verified": BOOL, "fingerprint": {"type": "string"}}
    return types.Tool(name=name, description=description, inputSchema=inputs,
                      outputSchema={**OUTPUT, "properties": outputs},
                      annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=tool.destructive,
                                                        openWorldHint=True))


def bundle(values):
    import command_client

    result = command_client.build_prepare_bundle(**values)
    if not result:
        raise ToolError(Error.INVALID_ARGUMENT)
    return result


def display(values, prefix=""):
    for key, value in values.items():
        if isinstance(value, dict):
            yield from display(value, prefix + key + "_")
        elif isinstance(value, list):
            yield confirm.Value(prefix + key, ",".join(map(str, value)), "public")
        elif key != "fingerprint":
            visibility = "location" if key in DESTINATION else "public"
            yield confirm.Value(prefix + key, value, visibility)


async def run(app, context, principal, arguments, operation, perform, *, binding=None):
    args = arguments.copy()
    vehicle_id = args.pop("vehicle_id", "instance")
    options = {"confirmation_token": args.pop("confirmation_token")} if "confirmation_token" in args else {}
    args.pop("action", None)
    vehicles = Vehicles(app.store)
    extra = {}

    def resolve(_):
        identity = binding() if binding else vehicles.with_local(
            vehicle_id, lambda t: [t.binding, t.vin, t.local_id])
        return confirm.Preview(operation.replace("_", " "), tuple(display(args)), vehicle_id,
                               fingerprint([identity, operation, args]))

    def enter(approved):
        def work():
            try:
                if resolve(principal) != approved:
                    raise confirm.NoWrite(Error.CONFLICT)

                def reauthorize():
                    config, current = app.authorize_context(context.request.scope)
                    if current != principal or config.probe:
                        raise confirm.NoWrite(Error.FORBIDDEN)
                    require_scope(config, current.scopes, "control")

                if binding:
                    return perform(args, extra, reauthorize)
                target = vehicles.with_local(vehicle_id, lambda t: t)
            except ToolError as exc:
                raise confirm.NoWrite(Error(exc.details["code"])) from None

            def dispatch(native, capability):
                return commands.dispatch(app, context.request.scope, principal, operation, vehicle_id,
                                         native=native, capability=capability)

            def check_target():
                try:
                    reauthorize()
                    if vehicles.with_local(vehicle_id, lambda t: t) != target:
                        raise confirm.NoWrite(Error.CONFLICT)
                except ToolError as exc:
                    raise confirm.NoWrite(Error(exc.details["code"])) from None

            return perform(target, args, extra, dispatch, check_target)
        return work

    reply = await confirm.run(app, context, operation, vehicle_id, args, resolve, enter, **options)
    if extra:
        reply.structuredContent.update(extra)
    return reply
