"""Explicit, non-secret settings projections. No connection tests or key creation."""
import os
import re
from datetime import datetime, timezone

import crypto
import db_reader as mate
import demo
import units
from mcp import types

from ..catalog import CATALOG
from ..vehicles import Vehicles
from ..results import Error, ToolError


_NAME = "mate_get_settings"
_VIEW = {"enum": list(CATALOG[_NAME].actions)}
_TARGET = {"enum": ["instance", "vehicle"]}
_ID = {"type": "string", "pattern": "^v_[a-f0-9]{32}$"}
_TIME = {"type": "string", "format": "date-time"}
_OUTPUT = {"outcome": {"const": "done"}, "view": _VIEW, "target": _TARGET, "data": {"type": "object"},
           "source": {"enum": ["cache", "demo"]}, "demo": {"type": "boolean"}, "as_of": _TIME}
DEFINITION = types.Tool(
    name=_NAME, description="Read saved preferences and integration configuration flags. No live connectivity checks.",
    annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
    inputSchema={"type": "object", "properties": {"vehicle_id": _ID, "view": _VIEW, "target": _TARGET},
                 "required": ["target", "view"], "additionalProperties": False,
                 "if": {"properties": {"target": {"const": "vehicle"}}},
                 "then": {"required": ["vehicle_id"]}, "else": {"not": {"required": ["vehicle_id"]}}},
    outputSchema={"type": "object", "properties": {**_OUTPUT, "vehicle_id": _ID, "membership_verified_at": _TIME},
                  "required": list(_OUTPUT), "additionalProperties": False},
)


def supervisor_configured():
    return bool(os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HASSIO_TOKEN"))


def require_existing_key(*settings):
    if os.environ.get("MATE_SECRET_KEY") or crypto._key_path().is_file():
        return
    if any(crypto.is_encrypted(mate.get_setting(key)) for key in settings):
        raise ToolError(Error.INTEGRATION_UNAVAILABLE)


def _number(key, default):
    value = mate.get_setting(key, str(default))
    return int(value) if re.fullmatch("[0-9]{1,9}", value or "") else None


def _preferences():
    from main import _ADVANCED_DEFAULTS

    advanced = {}
    for key, (default, low, high) in {**_ADVANCED_DEFAULTS, "charge_detect_min_a": (2.0, 0.5, 16)}.items():
        try:
            value = float(mate.get_setting(key, str(default)))
        except (ValueError, TypeError):
            value = None
        advanced[key] = value if value is not None and low <= value <= high else None
    mode = mate.get_setting("default_drive_mode")
    return {
        "advanced": advanced,
        "trip_defaults": {"drive_mode": mode if mode in mate.DRIVE_MODES else None,
                          "one_pedal": {"1": True, "0": False}.get(mate.get_setting("default_one_pedal"))},
        "map": {"station_min_sessions": _number("map_station_min_sessions", 1),
                "station_top_n": _number("map_station_top_n", 15),
                "trips_shown": _number("map_trips_shown", 0)},
        "elevation_enabled": mate.get_setting("elevation_enabled", "1") == "1",
        "outside_temp_enabled": mate.get_setting("outside_temp_enabled") == "1",
    }


def _instance(all_settings):
    from cloud_import_policy import import_from, trips_enabled

    db = mate._get()
    month = import_from(db)
    data = {"cloud_import": {"enabled": trips_enabled(db), "from": "%04d-%02d" % month if month else None}}
    for service, keys in {"mqtt": ("mqtt_broker",), "ntfy": ("ntfy_topic",), "wallbox": ("ha_url", "ha_token")}.items():
        data[service] = {"enabled": mate.get_setting(service + "_enabled") == "1",
                         "settings_present": all(bool(mate.get_setting(k)) for k in keys)}
    if supervisor_configured():
        data["wallbox"]["settings_present"] = True
    provider = mate.get_setting("geocoder_provider")
    data["geocoder"] = {"provider": provider if provider in ("geoapify", "tomtom", "locationiq") else None,
                        "key_stored": bool(mate.get_setting("geocoder_key"))}
    data["charger_locator"] = {"automatic_lookup": mate.get_setting("charger_locator") == "1",
                               "ocm_key_stored": bool(mate.get_setting("ocm_key")),
                               "tomtom_key_stored": bool(mate.get_setting("tomtom_key"))}
    data["mqtt"].update(tls=mate.get_setting("mqtt_tls") == "1",
                        discovery=mate.get_setting("mqtt_discovery", "1") == "1",
                        password_stored=bool(mate.get_setting("mqtt_pass")))
    data["ntfy"]["token_stored"] = bool(mate.get_setting("ntfy_token"))
    data["wallbox"]["auto_home"] = mate.get_setting("wallbox_auto_home") == "1"
    if all_settings:
        data.update(_preferences())
        language = mate.get_language()
        data.update(language=language if re.fullmatch("[a-z]{2}(?:[-_][a-zA-Z]{2})?", language) else None,
                    timezone=mate.display_tz_name(), currency=mate.get_currency_code(), units=units.get_unit_system(),
                    retention_days=_number("positions_retention_days", 0),
                    poll_parked_s=_number("poll_parked", mate.POLL_PARKED_DEFAULT_S),
                    poll_driving_s=_number("poll_driving", mate.POLL_DRIVING_DEFAULT_S))
    return data


def invoke(app, scope, principal, arguments):
    def read(target=None):
        simulated = demo.is_demo()
        result = dict(outcome="done", view=arguments["view"], target=arguments["target"],
                      as_of=datetime.now(timezone.utc).isoformat(), demo=simulated,
                      source="demo" if simulated else "cache")
        full = arguments["view"] == "all"
        if target:
            token = bool(mate.get_setting("abrp_token_" + target.vin.lower()))
            if not token and len(mate.get_vehicles()) == 1:
                token = bool(mate.get_setting("abrp_token"))
            data = {"abrp": {"enabled": mate.get_setting("abrp_enabled") == "1", "token_stored": token}}
            if full:
                data.update(reev=mate.is_reev_car(), battery_capacity_kwh=mate.get_battery_capacity_kwh())
            result.update(vehicle_id=target.public_id, membership_verified_at=target.verified_at, data=data)
        else:
            result["data"] = _instance(full)
        return result, "Saved configuration only"

    if arguments["target"] == "instance":
        return read()
    return Vehicles(app.store).with_local(arguments["vehicle_id"], read)
