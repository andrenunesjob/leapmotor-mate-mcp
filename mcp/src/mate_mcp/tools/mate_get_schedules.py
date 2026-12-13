"""VIN-specific stored settings. Partial observations never authorize replacement."""
import re
from datetime import datetime, timezone

import db_reader as mate
import demo
from mcp import types

from ..catalog import CATALOG
from ..fingerprint import fingerprint
from ..results import Error, ToolError
from ..vehicles import Vehicles


_NAME = "mate_get_schedules"
_VIEW = {"enum": list(CATALOG[_NAME].actions)}
_ID = {"type": "string", "pattern": "^v_[a-f0-9]{32}$"}
_TIME = {"type": "string", "format": "date-time"}
_OUTPUT = {
    "outcome": {"const": "done"}, "view": _VIEW, "vehicle_id": _ID, "as_of": _TIME,
    "membership_verified_at": _TIME, "timezone": {"type": "string"},
    "source": {"enum": ["cache", "demo"]}, "demo": {"type": "boolean"},
    "observed_at": {"type": "null"}, "complete": {"type": "boolean"},
    "data": {"type": "object"},
}
DEFINITION = types.Tool(
    name=_NAME,
    description="Read local Ready rules or partial stored charge settings of unknown age. "
                "Native climate and Prepare car lists are unavailable.",
    annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
    inputSchema={"type": "object", "properties": {"vehicle_id": _ID, "view": _VIEW},
                 "required": ["vehicle_id", "view"], "additionalProperties": False},
    outputSchema={"type": "object", "properties": {**_OUTPUT, "fingerprint": {"type": "string"}},
                  "required": list(_OUTPUT), "additionalProperties": False},
)


def _charge(view, vin):
    suffix = vin.lower()
    if view == "charge_plan":
        value = mate.get_setting(f"charge_limit_percent_{suffix}")
        if not re.fullmatch(r"(?:[1-9][0-9]?|100)", value or ""):
            raise ToolError(Error.NOT_READY)
        return {"target_percent": int(value)}
    enabled = mate.get_setting(f"charge_sched_enabled_{suffix}")
    if enabled not in ("0", "1"):
        raise ToolError(Error.NOT_READY)
    window = {"enabled": enabled == "1"}
    for field in ("start", "end"):
        value = mate.get_setting(f"charge_sched_{field}_{suffix}")
        window[field] = value if re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value or "") else None
    return window


def invoke(app, scope, principal, arguments):
    view = arguments["view"]

    def read(target):
        if view in ("climate_schedule", "prepare_car"):
            raise ToolError(Error.UNSUPPORTED_CAPABILITY)
        ready = view == "ready_automation"
        data = mate.get_ready_automation_config() if ready else _charge(view, target.vin)
        simulated = demo.is_demo()
        result = dict(outcome="done", view=view, vehicle_id=target.public_id, data=data,
                      membership_verified_at=target.verified_at, as_of=datetime.now(timezone.utc).isoformat(),
                      observed_at=None, timezone=mate.display_tz_name(), complete=ready,
                      source="demo" if simulated else "cache", demo=simulated)
        if ready:
            result["fingerprint"] = fingerprint(data)
        return result, "Stored Ready automation" if ready else "Partial charge settings of unknown age"

    return Vehicles(app.store).with_local(arguments["vehicle_id"], read)
