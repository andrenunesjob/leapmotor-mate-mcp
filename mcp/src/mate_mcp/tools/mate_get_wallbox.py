"""Shared Home Assistant measurements and verified Mate charge observations."""
import json
import math
import re
from datetime import datetime, timezone

import db_reader as mate
import demo
import ha_client as ha
from mcp import types

from ..catalog import CATALOG
from ..results import Error, ToolError
from ..vehicles import Vehicles
from .mate_get_settings import require_existing_key, supervisor_configured


_NAME = "mate_get_wallbox"
_VIEW = {"enum": list(CATALOG[_NAME].actions)}
_TARGET = {"enum": ["instance", "vehicle"]}
_ID = {"type": "string", "pattern": "^v_[a-f0-9]{32}$"}
_TIME = {"type": "string", "format": "date-time"}
_ROW_ID = {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}
_LIMIT = {"type": "integer", "minimum": 1, "maximum": 200}
_OUTPUT = {"outcome": {"const": "done"}, "view": _VIEW, "target": _TARGET,
           "as_of": _TIME, "demo": {"type": "boolean"}, "timezone": {"type": "string"},
           "source": {"enum": ["cache", "demo", "home_assistant", "mixed"]}, "data": {"type": "object"}}
DEFINITION = types.Tool(
    name=_NAME, description="Read the shared meter, verified session history or configuration. Compare requires "
                            "a vehicle ID. Omit charge_id for a live comparison, supply it for stored curves.",
    annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True),
    inputSchema={"type": "object", "properties": {
        "view": _VIEW, "target": _TARGET, "vehicle_id": _ID, "charge_id": _ROW_ID,
        "month": {"type": "string", "pattern": "^[0-9]{4}-(0[1-9]|1[0-2])$"},
        "day": {"type": "integer", "minimum": 1, "maximum": 31},
        "before_time": _TIME, "before_id": _ROW_ID, "limit": _LIMIT},
        "required": ["view", "target"], "additionalProperties": False,
        "dependentRequired": {"day": ["month"], "before_time": ["before_id"], "before_id": ["before_time"]},
        "oneOf": [
            {"properties": {"view": {"const": "compare"}, "target": {"const": "vehicle"}},
             "required": ["vehicle_id"], "maxProperties": 4,
             "propertyNames": {"enum": ["view", "target", "vehicle_id", "charge_id"]}},
            {"properties": {"view": {"const": "sessions"}, "target": {"const": "instance"}},
             "propertyNames": {"enum": ["view", "target", "month", "day", "before_time", "before_id", "limit"]}},
            {"properties": {"view": {"enum": ["status", "profiles", "live", "entities"]},
                            "target": {"const": "instance"}}, "maxProperties": 2}]},
    outputSchema={"type": "object", "properties": {**_OUTPUT, "vehicle_id": _ID, "membership_verified_at": _TIME},
                  "required": list(_OUTPUT), "additionalProperties": False},
)


def _profiles(scopes):
    from main import _get_wallbox_profiles

    active = mate.get_setting("wallbox_active_profile")
    profiles = []
    for row in _get_wallbox_profiles():
        if not isinstance(row, dict) or not re.fullmatch("[a-f0-9]{8}", str(row.get("id"))):
            continue
        item = {"id": row["id"], "active": row["id"] == active, "enabled": row.get("wallbox_enabled") == "1"}
        if {"location", "record_text"} <= scopes and isinstance(row.get("name"), str):
            item["name"] = row["name"][:100]
        profiles.append(item)
    return {"profiles": profiles}


def _entities(scopes):
    if demo.is_demo():
        if "location" not in scopes:
            return {"candidate_counts": {role: 1 for role in demo._WB_MAPPING}}
        return {"candidates": {role: [eid] for role, eid in demo._WB_MAPPING.items()}}
    rows = ha.list_entities(strict=True)
    mapping = {**ha.auto_map(rows), **ha.get_mapping()}
    candidates = ha.filter_device_entities(rows, mapping)
    result = {}
    for role in ha.WB_ROLES:
        choices = ha.entities_for_role(role, candidates, mapping.get(role))
        ids = [row["entity_id"] for row in choices
               if re.fullmatch(r"(?:sensor|number|input_number)\.[a-z0-9_]{1,240}", row["entity_id"])]
        if len(ids) > 200:
            raise ToolError(Error.INVALID_ARGUMENT)
        result[role] = ids if "location" in scopes else len(ids)
    return {"candidates" if "location" in scopes else "candidate_counts": result}


def _live():
    wb = demo._WB_LIVE if demo.is_demo() else ha.get_live()
    if not wb.get("configured"):
        raise ToolError(Error.INTEGRATION_UNAVAILABLE)
    meter = {}
    for key in ("power_kw", "energy_kwh", "max_current_a", "speed", "max_power"):
        value = wb.get(key)
        meter[key] = value if type(value) in (float, int) and math.isfinite(value) else None
    meter["meter_energy_kwh"] = meter.pop("energy_kwh")
    meter["charging"] = wb.get("charging") if meter["power_kw"] is not None else None
    for key in ("speed_unit", "max_power_unit"):
        meter[key] = wb.get(key) if wb.get(key) in ("km/h", "mi/h", "mph", "kW", "W", "A") else None
    return meter


def _sessions(vehicles, args):
    month, day = args.get("month"), args.get("day")
    if day:
        try:
            datetime.strptime(f"{month}-{day}", "%Y-%m-%d")
        except ValueError:
            raise ToolError(Error.INVALID_ARGUMENT) from None
    cars, _ = vehicles.list()
    rows = []
    for car in cars:
        vehicle_id = car["vehicle_id"]
        charges = vehicles.with_local(vehicle_id, lambda _: mate._wallbox_home_charges_raw())
        for charge in charges:
            local = mate._local_dt(charge["started_at"])
            if month and (not local or local.strftime("%Y-%m") != month or (day and day != local.day)):
                continue
            rows.append({**charge, "vehicle_id": vehicle_id, "membership_verified_at": car["membership_verified_at"]})
    current, source = vehicles.list()
    if source == "demo":
        changed = {row["vehicle_id"] for row in cars} != {row["vehicle_id"] for row in current}
    else:
        changed = cars != current
    if changed:
        raise ToolError(Error.NOT_READY)
    totals = mate.wallbox_ac_dc_totals(rows)
    rows.sort(key=lambda row: (row["started_at"], row["id"]), reverse=True)
    if "before_id" in args:
        rows = [r for r in rows if (r["started_at"], r["id"]) < (args["before_time"], args["before_id"])]
    limit = args.get("limit", 50)
    items = [{"charge_id": row["id"], "vehicle_id": row["vehicle_id"],
              "membership_verified_at": row["membership_verified_at"],
              "started_at": row["started_at"], "ended_at": row["ended_at"],
              **mate.wallbox_session_energy(row)} for row in rows[:limit]]
    cursor = None
    if len(rows) > limit:
        cursor = dict(before_time=items[-1]["started_at"], before_id=items[-1]["charge_id"])
    return {"sessions": items, "totals": totals, "next": cursor, "units": {"ac": "kWh", "dc": "kWh", "eff": "%"}}


def _historical(target, charge_id):
    from main import _wallbox_overlay

    db = mate._get()
    if mate._charges_have_merge(db) and db.execute(
        "SELECT 1 FROM charges WHERE merged_into_id=? AND vehicle_id IS NOT ?", (charge_id, target.local_id)
    ).fetchone():
        raise ToolError(Error.NOT_FOUND)
    charge = next((r for r in mate._wallbox_home_charges_raw() if r["id"] == charge_id), None)
    if not charge:
        raise ToolError(Error.NOT_FOUND)
    curve = mate.get_charge_power_curve(charge_id)
    return {"charge_id": charge_id, "times": curve["times"], "car_power_kw": curve["power"],
            "meter_power_kw": _wallbox_overlay(curve, True), **mate.wallbox_session_energy(charge)}


def invoke(app, scope, principal, arguments):
    view = arguments["view"]
    vehicles = Vehicles(app.store)
    simulated = demo.is_demo()
    enabled = simulated or mate.get_setting("wallbox_enabled") == "1"

    def read(target=None):
        source = "cache"
        if view == "profiles":
            data = _profiles(principal.scopes)
        elif view == "sessions":
            data = _sessions(vehicles, arguments)
        elif view == "compare" and "charge_id" in arguments:
            data = _historical(target, arguments["charge_id"])
        elif view == "status":
            mapping = demo._WB_MAPPING if simulated else ha.get_mapping()
            configured = simulated or supervisor_configured() or bool(mate.get_setting("ha_url") and mate.get_setting("ha_token"))
            data = {"enabled": enabled, "settings_present": configured,
                    "mapped_roles": [role for role in ha.WB_ROLES if mapping.get(role)]}
        else:
            if not enabled:
                raise ToolError(Error.INTEGRATION_UNAVAILABLE)
            if not simulated and not supervisor_configured():
                require_existing_key("ha_token")
            source = "home_assistant"
            if view == "entities":
                data = _entities(principal.scopes)
            else:
                data = {"shared_meter": _live()}
                if target:
                    source = "mixed"
                    status = mate.get_latest_status() or {}
                    data["car"] = {"plugged": status.get("cable_connected"), "charging": status.get("charging"),
                                   "frame_age_s": mate._frame_age_s(status.get("frame_ts")),
                                   "session_energy_kwh": mate.open_charge_session_energy()}
        result = dict(outcome="done", view=view, target=arguments["target"], source="demo" if simulated else source,
                      demo=simulated, timezone=mate.display_tz_name(), as_of=datetime.now(timezone.utc).isoformat(),
                      data=data)
        if target:
            result.update(vehicle_id=target.public_id, membership_verified_at=target.verified_at)
        if len(json.dumps(result, allow_nan=False).encode()) > 1_990_000:
            raise ToolError(Error.INVALID_ARGUMENT)
        return result, f"Wallbox {view} from {result['source']}"

    if arguments["target"] == "vehicle":
        return vehicles.with_local(arguments["vehicle_id"], read)
    return read()
