import re
from datetime import datetime, timezone

import capability_profile
import db_reader as mate

from ..results import Error, ToolError
from .mate_get_overview import definition, read_vehicle, select


DEFINITION = definition("mate_get_vehicle", "Read stored vehicle details and signals. Pictures are unavailable.")


def invoke(app, scope, principal, arguments):
    view = arguments["view"]

    def read(target, status, vehicles):
        if view == "picture":
            raise ToolError(Error.UNSUPPORTED_CAPABILITY)
        if view == "fresh_signals":
            if not status or mate._frame_age_s(status.get("frame_ts")) is None:
                raise ToolError(Error.NOT_READY)
            signals = select(status, "soc range_km odometer_km speed_kmh outside_temp inside_temp "
                                     "tire_fl_bar tire_fr_bar tire_rl_bar tire_rr_bar")
            if all(value is None for value in signals.values()):
                raise ToolError(Error.NOT_READY)
            signals["observed_at"] = datetime.fromtimestamp(int(status["frame_ts"]) / 1000, timezone.utc)
            return signals, None
        if view == "tyre_history":
            return {"days": mate.get_tyre_pressure_days(arguments.get("days", 30))}, None
        if view == "pack":
            return {"configured_kwh": mate.get_battery_capacity_kwh(),
                    "reference_kwh": mate.get_soh_reference_kwh(),
                    "measured_kwh": mate.get_battery_health()["latest_capacity_kwh"]}, None
        row, _ = mate.get_vehicle()
        model = (row["car_type"] or "").upper()
        if view == "capabilities":
            from . import _controls
            from ..catalog import CATALOG

            available = [a for a in CATALOG["mate_send_command"].actions if _controls.supported(row, a)]
            return {"commands": available, "shown": {name: capability_profile.is_shown(target.vin, name, car_type=model)
                              for name in capability_profile.FEATURES}}, None
        return {"model": model if re.fullmatch("[A-Z][A-Z0-9-]{0,7}", model) else None,
                "reev": mate.is_reev_car()}, None

    return read_vehicle(app, arguments, read)
