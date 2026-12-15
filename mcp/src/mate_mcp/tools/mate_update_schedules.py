"""VIN-locked complete plan replacement and vehicle-local Ready automation."""
from functools import partial
import json
import os
import time

import command_client as client
import db_reader
import process_lock
from leapmotor_cloud.scheduling import local_start
from leapmotor_cloud.errors import ValidationError

from .. import confirm
from ..fingerprint import fingerprint
from ..results import Error, Outcome, ToolError
from . import _actions as schema


VERSION = {"fingerprint": {"type": "string", "pattern": "^[a-f0-9]{64}$"}}
TIME = {"type": "string", "pattern": "^([01][0-9]|2[0-3]):[0-5][0-9]$"}
SOC = {"type": "integer", "minimum": 50, "maximum": 100}
DAYS = {"type": "array", "uniqueItems": True, "maxItems": 7,
        "items": {"type": "integer", "minimum": 0, "maximum": 6}}
ENTRY = {**VERSION, "set_id": {"type": ["string", "null"], "minLength": 1, "maxLength": 128},
         "start_time": TIME, "days": DAYS, "enabled": schema.BOOL}
READY = {**VERSION, "enabled": schema.BOOL, "temp_enabled": schema.BOOL, "temp_comparator": {"enum": [">", "<"]},
         "temp_value": {"type": "number", "minimum": -60, "maximum": 80}, "ac_temperature": schema.TEMP,
         "ac_preset": {"enum": ["off", *schema.PRESET["enum"]]}, "seat_driver": schema.SEAT,
         "seat_copilot": schema.SEAT, "steering": schema.BOOL, "mirror": schema.BOOL}
DEFINITION = schema.definition("mate_update_schedules",
    "Edit a complete plan. Use a zero SHA-256 to request a conflict snapshot when no version is available. "
    "A null set_id adds an appointment. Appointment days start Sunday at 0. Charge days start Monday at 0.",
    {"charge_limit": {"percent": SOC},
     "charge_schedule": {**VERSION, "enabled": schema.BOOL, "percent": SOC, "start_time": TIME,
                         "end_time": TIME, "days": DAYS},
     "climate_schedule": {**ENTRY, "preset": schema.PRESET, "temperature": schema.TEMP},
     "prepare_car_schedule_add": {**ENTRY, "bundle": schema.BUNDLE},
     "prepare_car_schedule_delete": {**VERSION, "set_id": schema.TEXT},
     "ready_automation": {**READY, "windows_pct": {"enum": [None, 0]}},
     "ready_automation_windows": {**READY, "windows_pct": {"type": "integer", "minimum": 1, "maximum": 100}}})

CAPABILITY = {"charge_limit": "set_charge_limit", "charge_schedule": "save_charge_schedule",
              "climate_schedule": "climate_schedule", "prepare_car_schedule_add": "prepare_schedule",
              "prepare_car_schedule_delete": "prepare_schedule"}


def check_version(args, current, extra, *, appointments=False):
    version = fingerprint(current)
    if args.get("fingerprint", version) == version:
        return
    if appointments:
        # Keep private destination fields and free text out of conflict results.
        current = [{key: entry[key] for key in ("set_id", "days", "start_time", "enable", "on",
                                                "mode", "temperature") if key in entry}
                   for entry in current]
    extra.update(fingerprint=version, current=current)
    raise confirm.NoWrite(Error.CONFLICT)


def ready(args, extra):
    import main

    check_version(args, db_reader.get_ready_automation_config(), extra)
    pct = args["windows_pct"]
    if pct is not None and pct not in main._wins_stops():
        raise confirm.NoWrite(Error.INVALID_ARGUMENT)
    form = {k: str(v).lower() for k, v in args.items()}
    form.update(ready_enabled=form["enabled"], ac_mode=args["ac_preset"],
                windows_enabled="true" if pct is not None else "false")
    db_reader.save_ready_automation_config(form)
    extra["fingerprint"] = fingerprint(db_reader.get_ready_automation_config())
    return Outcome.DONE


def demo_key(target, action):
    kind = CAPABILITY[action] if not action.startswith("charge") else "charge"
    return f"demo_schedule_{target.public_id}_{kind}"


def read_plan(target, action):
    import main

    if action.startswith("charge"):
        read = client.get_charge_schedule
    elif action == "climate_schedule":
        read = client.get_climate_schedule
    else:
        read = client.get_prepare_car_schedule
    if target.binding == "demo":
        default = client._simple_plan({"chargeEnable": 0, "chargesoc": 80, "starttime": "00:00"}) if action.startswith("charge") else []
        return json.loads(db_reader.get_setting(demo_key(target, action), json.dumps(default)))
    # Pin schedule reads just as dispatch pins the write, independent of the picker.
    data, _, _ = client.dispatch(target.vin, lambda: (read(), None))
    if action.startswith("charge"):
        if not isinstance(data, dict) or data.get("chargeEnable") is None or not data.get("starttime"):
            raise confirm.NoWrite(Error.NOT_READY)
        if main._simple_charge_scheduler():
            data = client._simple_plan(data)
        keys = ("chargeEnable", "chargesoc", "starttime", "endtime", "cycles", "circulation", "recharge")
        if any(data.get(k) is None for k in keys if k != "chargesoc" or action != "charge_limit"):
            raise confirm.NoWrite(Error.NOT_READY)
        return {key: data.get(key) for key in keys}
    if not isinstance(data, list) or len(data) > 20 or any(
            not isinstance(row, dict) or not isinstance(row.get("set_id"), str) or not row["set_id"]
            for row in data) or len({row["set_id"] for row in data}) != len(data):
        raise confirm.NoWrite(Error.NOT_READY)
    return data


def charge(action, args, current):
    plan = {**current, "chargesoc": args["percent"]}
    if action == "charge_schedule":
        plan.update(chargeEnable=int(args["enabled"]), starttime=args["start_time"], endtime=args["end_time"],
                    cycles=client.cycles_from_day_flags([d in args["days"] for d in range(7)]))

    def submit():
        return client._session.execute(lambda api, vin: api.set_charge_schedule(
            vin, enabled=bool(int(plan["chargeEnable"])), soc_limit=plan["chargesoc"],
            start_time=plan["starttime"], end_time=plan["endtime"], cycles=plan["cycles"],
            circulation=int(plan["circulation"]), recharge=int(plan["recharge"])))
    return plan, submit


def appointment(action, args, current, zone):
    key = args["set_id"]
    others = [dict(entry) for entry in current if entry["set_id"] != key]
    if key is not None and len(others) == len(current):
        raise confirm.NoWrite(Error.NOT_FOUND)
    climate = action == "climate_schedule"
    if action != "prepare_car_schedule_delete":
        if climate:
            entry = client.build_climate_entry(args["preset"], args["start_time"], args["days"],
                                               args["temperature"], key)
            entry["on"] = "1" if args["enabled"] else "0"
        else:
            entry = client.build_prepare_entry(bundle=schema.bundle(args["bundle"]), start_hhmm=args["start_time"],
                                               day_positions=args["days"], set_id=key)
            entry["enable"] = args["enabled"]
        try:
            local_start(entry["start_time"], zone)
        except ValidationError:
            raise confirm.NoWrite(Error.INVALID_ARGUMENT) from None
        others.append(entry)
    for row in others:
        row.setdefault("update_time", str(int(time.time() * 1000)))
    if len(others) > 20:
        raise confirm.NoWrite(Error.INVALID_ARGUMENT)
    if climate:
        return others, lambda: client._session.execute(lambda api, vin: api.set_climate_schedule(vin, controls=others))
    plan = client._drop_past_oneshots(others)
    return plan, partial(client.set_prepare_car_schedule, plan)


def save(action, target, args, extra, dispatch, check_target):
    import main

    with process_lock.schedule(target.vin, db_reader.DB_PATH), db_reader.vehicle_scope(target.local_id):
        check_target()
        if action.startswith("ready_"):
            extra["demo"] = target.binding == "demo"
            return ready(args, extra)
        vehicle, _ = db_reader.get_vehicle()
        capability = CAPABILITY[action]
        if not vehicle or vehicle["vin"] != target.vin or not main.command_supported(vehicle, capability):
            raise confirm.NoWrite(Error.UNSUPPORTED_CAPABILITY)
        timed = not action.startswith("charge")
        zone = os.environ.get("TZ")
        if timed and not zone:
            raise confirm.NoWrite(Error.NOT_READY)
        if zone:
            extra["timezone"] = zone
        current = read_plan(target, action)
        check_target()
        check_version(args, current, extra, appointments=timed)
        try:
            expected, submit = (appointment(action, args, current, zone) if timed else charge(action, args, current))
        except ToolError as exc:
            raise confirm.NoWrite(Error(exc.details["code"])) from None
        result = dispatch(submit, capability)
        if result.demo:
            db_reader.set_setting(demo_key(target, action), json.dumps(expected))
            extra.update(fingerprint=fingerprint(expected), verified=True)
        elif result.outcome in (Outcome.CONFIRMED, Outcome.ACCEPTED_UNCONFIRMED):
            try:
                check_target()
                observed = read_plan(target, action)
                extra.update(verified=observed == expected, fingerprint=fingerprint(observed))
            except (ToolError, ValueError, TypeError):
                extra["verified"] = False
        return result


async def invoke_async(app, context, principal, arguments):
    action = arguments["action"]
    return await schema.run(app, context, principal, arguments, "update_schedules." + action, partial(save, action))
