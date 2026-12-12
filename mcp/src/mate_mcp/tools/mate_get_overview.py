"""Read the selected vehicle without touching the browser picker."""
import json
from datetime import datetime, timezone

import db_reader as mate
import demo
from mcp import types

from ..catalog import CATALOG
from ..results import Error, ToolError
from ..vehicles import Vehicles


def definition(name, description):
    tool = CATALOG[name]
    vehicle = {"type": "string", "pattern": "^v_[a-f0-9]{32}$"}
    view = {"enum": list(tool.actions)}
    properties = {"view": view, "vehicle_id": vehicle}
    inputs = {"type": "object", "properties": properties, "required": list(properties),
              "additionalProperties": False}
    if "tyre_history" in tool.actions:
        properties["days"] = {"type": "integer", "enum": [30, 90]}
        inputs["if"] = {"required": ["days"]}
        inputs["then"] = {"properties": {"view": {"const": "tyre_history"}}}
    outputs = {
        "view": view, "vehicle_id": vehicle, "outcome": {"const": "done"},
        "as_of": {"type": "string", "format": "date-time"},
        "membership_verified_at": {"type": "string", "format": "date-time"},
        "source": {"enum": ["cache", "cloud", "demo"]},
        "frame_age_s": {"type": ["integer", "null"]},
        "timezone": {"type": "string"}, "units": {"type": "object"},
        "data": {"type": ["object", "null"]},
    }
    return types.Tool(name=name, description=description, inputSchema=inputs,
                      outputSchema={"type": "object", "properties": outputs, "required": list(outputs),
                                    "additionalProperties": False},
                      annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                                        openWorldHint=tool.open_world))


DEFINITION = definition("mate_get_overview", "Read stored vehicle status, live sessions, tyres, power and poll health.")


def select(row, fields):
    return {key: row.get(key) for key in fields.split()} if row else None


def read_vehicle(app, args, reader):
    vehicles = Vehicles(app.store)
    view = args["view"]

    def read(target):
        status = mate.get_latest_status()
        data, content = reader(target, status, vehicles)
        cloud = view in {"fresh_signals", "picture"}
        payload = dict(view=view, vehicle_id=target.public_id, outcome="done",
                       membership_verified_at=target.verified_at, as_of=datetime.now(timezone.utc).isoformat(),
                       source="demo" if demo.is_demo() else "cloud" if cloud else "cache",
                       frame_age_s=None if cloud else mate._frame_age_s((status or {}).get("frame_ts")),
                       timezone=str(mate._local_tz()), data=data,
                       units={"temperature": "°C", "pressure": "bar", "soc": "%", "distance": "km",
                              "energy": "kWh", "power": "kW", "speed": "km/h"})
        if view == "v2l":
            payload["units"].update(energy="Wh", power="W")
        encoded = json.dumps(payload, allow_nan=False, default=datetime.isoformat)
        if len(encoded) + len(getattr(content, "data", "")) > 1_990_000:
            raise ToolError(Error.INVALID_ARGUMENT)
        return json.loads(encoded), content or f"Vehicle {view} from {payload['source']}"

    return vehicles.with_local(args["vehicle_id"], read)


def invoke(app, scope, principal, arguments):
    view = arguments["view"]

    def read(target, status, vehicles):
        if view == "link":
            link = mate.data_link(status)
            link.pop("reason", None)
            cloud = link["cloud"]
            failure = cloud.pop("last_bad_what", None)
            cloud["last_failure"] = failure.partition(":")[0] if failure else None
            if cloud["session"] not in {"ok", "failed", "refused"}:
                cloud["session"] = "unknown"
            return link, None
        if view == "polling":
            return mate.polling_summary(vehicle_id=target.local_id), None
        if view == "v2l":
            return mate.get_v2l_status(), None
        if view == "tyres":
            return select(status, "tire_fl_bar tire_fr_bar tire_rl_bar tire_rr_bar "
                                  "tire_fl_alarm tire_fr_alarm tire_rl_alarm tire_rr_alarm"), None
        if view == "live_trip":
            trip = mate.open_trip()
            if trip:
                samples = trip.pop("points")
                socs = [p["soc"] for p in samples if p["soc"] is not None]
                odo, start = (status or {}).get("odometer_km"), trip["start_odometer_km"]
                trip.update(soc_now=socs[-1] if socs else None,
                            distance_km=odo - start if odo and start and odo >= start else None,
                            sample_count=len(samples))
            return trip, None
        if view == "live_charge":
            charge = mate.open_charge()
            if charge:
                charge.pop("location_type", None)
                charge["ac_energy_kwh"] = mate.open_charge_session_energy()
            readings = select(status, "soc charging plug_connected charge_completed "
                                      "charge_current_a charge_voltage_v charge_power_kw")
            if readings and (readings["charge_current_a"] is None or readings["charge_voltage_v"] is None):
                readings["charge_power_kw"] = None
            return {"session": charge, "readings": readings}, None
        fields = ("recorded_at last_seen_s soc range_km range_stale odometer_km speed_kmh gear ready "
                  "driving_stale charging charge_completed plug_connected is_locked outside_temp inside_temp "
                  "battery_min_temp climate_on climate_target_temp windows_open trunk_open fuel_pct fuel_liters")
        if "location" in principal.scopes:
            fields += " latitude longitude position_stale position_age_s"
        return select(status, fields), None

    return read_vehicle(app, arguments, read)
