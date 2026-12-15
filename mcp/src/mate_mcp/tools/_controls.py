"""Resolve a requested state under the selected VIN before asking for confirmation."""
from functools import partial

import db_reader
from mcp import types

from .. import commands, confirm
from ..catalog import CATALOG
from ..fingerprint import fingerprint
from ..results import Error, ToolError
from ..vehicles import Vehicles


VEHICLE = {"type": "string", "pattern": "^v_[a-f0-9]{32}$"}
TOKEN = {"type": "string", "pattern": "^[a-zA-Z0-9_-]{43}$"}
COMMON = {"vehicle_id": VEHICLE, "confirmation_token": TOKEN}
OUTPUT = {"type": "object", "required": ["outcome"], "additionalProperties": False, "properties": {
    "outcome": {"enum": ["confirmed", "accepted_unconfirmed", "not_sent", "unknown", "refused",
                         "cancelled", "confirmation_required"]},
    "summary": {"type": "string"}, "target": VEHICLE, "preview": {"type": "object"},
    "confirmation_token": TOKEN, "vehicle_id": VEHICLE, "operation": {"type": "string"},
    "command_id": {"type": "string"}, "reason": {"type": "string"}, "retry_in": {"type": "integer"},
    "code": {"type": "integer"}, "mate_log_id": {"type": "integer"}, "demo": {"type": "boolean"},
}}


def definition(name, description, actions):
    tool = CATALOG[name]
    if set(actions) != set(tool.actions):
        raise ValueError(name)
    variants = [{"properties": {**COMMON, "action": {"const": action}, **fields},
                 "required": ["vehicle_id", "action", *fields], "additionalProperties": False}
                for action, fields in actions.items()]
    return types.Tool(name=name, description=description,
                      annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=tool.destructive,
                                                        openWorldHint=True),
                      inputSchema={"type": "object", "properties": {"action": {"enum": list(actions)}},
                                   "oneOf": variants}, outputSchema=OUTPUT)


def supported(vehicle, action):
    import main

    if not main.command_supported(vehicle, action):
        return False
    return action != "ac_off" or main.command_supported(vehicle, "climate_off")


def resolve_action(vehicle, action, values):
    import main
    import ui_command_access

    if action == "ac_on" and (vehicle.get("car_type") or "").upper() == "T03":
        return main._T03_SWITCH_ON.get(db_reader.last_climate_mode(), "quick_cool")
    if action == "temperature":
        return "set_climate_temp"
    if action == "fan":
        if values["level"] > ui_command_access.fan_top(vehicle["vin"], db_reader.get_setting):
            raise ToolError(Error.INVALID_ARGUMENT)
        return "set_fan_level"
    if action == "recirculation":
        state = (db_reader.get_latest_status() or {}).get("recirculation")
        if state not in (0, 1):
            raise ToolError(Error.NOT_READY)
        return "unchanged" if bool(state) == (values["state"] == "on") else "recirc_toggle"
    if action == "seat":
        return f"seat_{values['function']}_{values['side']}_on"
    if action in ("windows_open", "windows_close"):
        if values.get("percent", 0) not in main._wins_stops():
            raise ToolError(Error.INVALID_ARGUMENT)
        return "set_windows"
    return action


def native_command(name, values):
    import main
    import command_client as client

    if name == "set_climate_temp":
        return partial(client.set_climate_temp, values["celsius"])
    if name == "set_fan_level":
        return partial(client.set_fan_level, values["level"])
    if name == "set_windows":
        return partial(client.set_windows, values.get("percent", 0))
    if "side" in values:
        side = "driver" if values["side"] == "driver" else "copilot"
        return partial(client.seat_comfort, values["function"], side, values["level"])
    if name in ("unchanged", "recirc_toggle"):
        # Pin the requested direction even if a poll lands after the status check.
        return partial(client.set_recirc, values["state"] == "on")
    return main._COMMANDS[name]


def overlay(vin, name, values):
    import main

    status = dict(main._OPTIMISTIC.get(name, {}))
    comfort = dict(main._COMFORT_CMD_OPTIMISTIC.get(name, {}))
    if name in main._CLIMATE_TILES:
        status.update(climate_on=1)
        status[main._CLIMATE_TILES[name]] = 1
    elif name == "ac_off":
        status.update(dict.fromkeys(main._CLIMATE_TILES.values(), 0))
    elif name == "set_windows":
        pct = values.get("percent", 0)
        status.update(main._OPTIMISTIC["open_windows" if pct else "close_windows"])
        db_reader.set_setting("windows_cmd_pct", str(pct))
    elif name == "set_fan_level":
        status["fan_level"] = values["level"]
    elif name == "set_climate_temp":
        status["climate_target_temp"] = values["celsius"]
    elif name == "recirc_toggle":
        status["recirculation"] = int(values["state"] == "on")
    elif "side" in values:
        comfort[f"seat_{values['function']}_{values['side']}"] = values["level"]
    if status:
        db_reader.write_optimistic_status(status)
    if comfort:
        main._optimistic_comfort(vin, comfort)


async def invoke(tool, app, context, principal, arguments):
    values = arguments.copy()
    vehicle_id = values.pop("vehicle_id")
    action = values.pop("action")
    token = {"confirmation_token": values.pop("confirmation_token")} if "confirmation_token" in values else {}
    operation = tool.removeprefix("mate_") + "." + action

    def preview(target):
        vehicle, _ = db_reader.get_vehicle()
        name = resolve_action(vehicle, action, values)
        gate = "recirc_toggle" if name == "unchanged" else name
        if not supported(vehicle, gate) or (tool == "mate_send_command" and not supported(vehicle, action)):
            raise ToolError(Error.UNSUPPORTED_CAPABILITY)
        effect = {"command": name, **values}
        digest = fingerprint([target.binding, target.local_id, target.vin, vehicle.get("car_type"), effect])
        fields = tuple(confirm.Value(k, v, "public") for k, v in effect.items())
        return confirm.Preview("Vehicle command " + action, fields, vehicle_id, digest)

    def resolve(_):
        return Vehicles(app.store).with_local(vehicle_id, preview)

    def execute(effect):
        name = effect.values[0].value
        return lambda: commands.dispatch(
            app, context.request.scope, principal, operation, vehicle_id, native=native_command(name, values),
            capability="recirc_toggle" if name == "unchanged" else name, satisfied=name == "unchanged",
            demo_apply=lambda vin: overlay(vin, name, values))

    return await confirm.run(app, context, operation, vehicle_id, values, resolve, execute, **token)
