"""Typed settings cards and the confirmation boundary shared by configuration writes."""
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit
from zoneinfo import available_timezones

import charger_locator
import crypto
import db_reader as mate
import demo
import mqtt_check
import units
from mcp import types

from .. import confirm
from ..catalog import CATALOG
from ..config import host_name
from ..fingerprint import fingerprint
from ..results import Error, Outcome, ToolError
from ..vehicles import Vehicles
from .mate_get_prices import BOOL, STRING, VEHICLE, obj


def number(low, high, kind="number"):
    return {"type": kind, "minimum": low, "maximum": high}


def integer(low, high):
    return number(low, high, "integer")


def text(size, pattern=None):
    return {"type": "string", "maxLength": size, **({"pattern": pattern} if pattern else {})}


SECRET = {**text(4096, r"^(?!enc:v1:)\S(?:.*\S)?$"), "writeOnly": True}
URL = text(500, r"^https?://[^\s]+$")
ENABLED = {"enabled": BOOL}


def action(required, optional=None, *, vehicle=False):
    target = {"target": {"const": "vehicle" if vehicle else "instance"}}
    if vehicle:
        target.update(VEHICLE)
    return target | required, optional or {}


def definition(name, description, actions, results=None):
    tool = CATALOG[name]
    if set(tool.actions) != actions.keys():
        raise ValueError(f"Incomplete action catalog for {name}")
    inputs = []
    for key, (fields, extra) in actions.items():
        required = {"action": {"const": key}, **fields}
        inputs.append(obj({**required, **extra, "confirmation_token": text(43)}, required))
    props = {
        "outcome": {"enum": [o.value for o in Outcome]}, "demo": BOOL,
        "as_of": {"type": "string", "format": "date-time"}, "source": {"enum": ["mate", "demo"]}, **VEHICLE,
        "summary": STRING, "target": STRING, "preview": {"type": "object"},
        "confirmation_token": STRING, "configured": BOOL, "connected": BOOL, **(results or {}),
    }
    return types.Tool(name=name, description=description,
                      inputSchema={"type": "object", "oneOf": inputs},
                      outputSchema=obj(props, ["outcome"]),
                      annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True))


@dataclass(frozen=True)
class Change:
    write: Callable
    state: object = None
    preview: tuple = ()


def destination(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or parts.query or parts.fragment or "\\" in url or any(c.isspace() for c in url)
                or parts.port == 0):
            raise ValueError
        host_name(parts.hostname)
        return parts.netloc
    except ValueError:
        raise ToolError(Error.INVALID_ARGUMENT) from None


def connection_test(test):
    def run():
        if demo.is_demo():
            return {}
        try:
            ok = test()
        except Exception:
            ok = False
        if not ok:
            raise confirm.NoWrite(Error.INTEGRATION_UNAVAILABLE)
        return {"connected": True}
    return run


def saved(*keys):
    return {key: mate.get_setting(key) for key in keys}


def _preview_values(args, scopes):
    for key, value in args.items():
        if key in ("action", "target", "vehicle_id", "ha_url", "ntfy_server", "mqtt_broker"):
            continue
        if key in ("token", "password", "key", "ocm_key", "tomtom_key", "ha_token", "topic", "username"):
            yield confirm.Value(key, value, "secret")
        elif key in ("name", "keywords", "prefix", "entity", "entities"):
            if "location" in scopes:
                yield confirm.Value(key, json.dumps(value, sort_keys=True), "record_text")
        elif key in ("latitude", "longitude"):
            yield confirm.Value(key, value, "location")
        else:
            yield confirm.Value(key, json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else value, "public")


async def apply(app, context, tool, arguments, build):
    args = dict(arguments)
    options = {k: args.pop(k) for k in ("confirmation_token",) if k in args}
    operation = tool.removeprefix("mate_") + "." + args["action"]
    target = args.get("vehicle_id", "instance")
    vehicles = Vehicles(app.store)
    result = {}
    current = None

    def scoped(fn):
        return vehicles.with_local(target, fn) if "vehicle_id" in args else fn(None)

    def identity(car):
        return (car.binding, car.local_id, car.vin) if car else None

    def resolve(principal):
        nonlocal current
        current = scoped(lambda car: (identity(car), build(args, car, principal, vehicles)))
        binding, change = current
        values = (*_preview_values(args, principal.scopes), *change.preview)
        return confirm.Preview(operation.replace("_", " "), values, target,
                               fingerprint([args, binding, change.state, demo.is_demo()]))

    def enter(effect):
        binding, change = current

        def write(car):
            if identity(car) != binding:
                raise confirm.NoWrite(Error.CONFLICT)
            data = change.write()
            simulated = demo.is_demo()
            result.update(data or {}, demo=simulated, target=args["target"],
                          source="demo" if simulated else "mate", as_of=datetime.now(timezone.utc).isoformat())
            if car:
                result["vehicle_id"] = car.public_id
            return Outcome.DONE
        return lambda: scoped(write)

    response = await confirm.run(app, context, operation, target, args, resolve, enter, **options)
    if response.structuredContent.get("outcome") == "done":
        response.structuredContent.update(result)
    return response


def _advanced_fields():
    from main import _ADVANCED_DEFAULTS
    return {key: number(low, high) for key, (_, low, high) in _ADVANCED_DEFAULTS.items()}


def _actions():
    from main import _ntfy_push

    return {
        "language": action({"language": {"enum": ["en", "it", "fr", "de", "pl", "pt-PT", "nl", "es", "cs", "hr"]}}),
        "currency": action({"currency": {"enum": list(mate.CURRENCIES)}}),
        "units": action({"unit_system": {"enum": list(units.UNIT_SYSTEMS)}}),
        "timezone": action({"timezone": text(100)}),
        "poll_cadence": action({"poll_parked": integer(*mate.POLL_PARKED_RANGE_S),
                                "poll_driving": integer(*mate.POLL_DRIVING_RANGE_S)}),
        "trip_defaults": action({"drive_mode": {"enum": [*mate.DRIVE_MODES, None]}, "one_pedal": {"type": ["boolean", "null"]}}),
        "outside_temp": action(ENABLED),
        "elevation": action(ENABLED),
        "cloud_import": action({**ENABLED, "from_month": text(7, r"^(?:\d{4}-(?:0[1-9]|1[0-2]))?$")}),
        "charge_detect": action({"charge_detect_min_a": number(0.5, 16)}),
        "capacity": action({"battery_capacity_kwh": number(10, 200)}, {"battery_nominal_kwh": number(10, 200)}, vehicle=True),
        "retention": action({"positions_retention_days": integer(0, 999999)}),
        "advanced": action({}, {"reset": BOOL, **_advanced_fields()}),
        "map_display": action({}, {"map_station_min_sessions": integer(1, 10), "map_station_top_n": integer(0, 999),
                                   "map_trips_shown": integer(0, 9999)}),
        "abrp": action(ENABLED, {"token": SECRET}, vehicle=True),
        "ntfy": action({**ENABLED, "topic": text(64), "groups": {"type": "array", "uniqueItems": True,
                        "items": {"enum": list(_ntfy_push().GROUPS)}}}, {"token": SECRET}),
        "ntfy_test": action({}),
        "mqtt": action(ENABLED, {"discovery": BOOL, "tls": BOOL, "tls_insecure": BOOL,
                                  "username": text(256), "password": SECRET, "prefix": text(256)}),
        "mqtt_test": action({}),
        "geocoder": action({"provider": {"enum": ["", "tomtom", "geoapify", "locationiq"]}},
                           {"key": SECRET, "place_lookup": BOOL}),
        "charger_locator": action(ENABLED, {"tomtom_key": SECRET, "ocm_key": SECRET}),
        "charger_locator_test": action({}),
        "integration_destination": action({}, {"mqtt_broker": text(253, r"^[a-zA-Z0-9._:-]+$"),
                                                "mqtt_port": integer(1, 65535), "ntfy_server": URL}),
    }


DEFINITION = definition("mate_update_settings",
                        "Change one Settings card. Capacity and ABRP require a verified car. "
                        "Use integration_destination with admin scope to change a broker or notification server. "
                        "Omit credentials to keep them. Tests use saved settings.", _actions())


def _save(values, secrets=None):
    fields = {k: str(int(v)) if isinstance(v, bool) else str(v) for k, v in values.items()}
    if secrets or any(k in fields for k in ("mqtt_broker", "ntfy_server", "api_v2_import_cloud_trips")):
        fields.update({key: crypto.encrypt(value) for key, value in (secrets or {}).items() if value is not None})
        mate.save_integration_settings(fields)
        if secrets:
            return {"configured": any(bool(mate.get_setting(k)) for k in secrets)}
    else:
        for key, value in fields.items():
            mate.set_setting(key, value)


def _destination(args):
    if set(args) == {"ntfy_server"}:
        url = args["ntfy_server"].rstrip("/")
        host = destination(url)
        state = saved("ntfy_server", "ntfy_token", "ntfy_topic")
        credential = "saved ntfy token and topic" if state["ntfy_token"] else "saved ntfy topic"
        values = {"ntfy_server": url}
    elif set(args) == {"mqtt_broker", "mqtt_port"}:
        try:
            host = host_name(args["mqtt_broker"])
        except ValueError:
            raise ToolError(Error.INVALID_ARGUMENT) from None
        state = saved("mqtt_broker", "mqtt_port", "mqtt_user", "mqtt_pass", "mqtt_tls", "mqtt_tls_insecure")
        credential = "saved MQTT credentials and telemetry" if state["mqtt_pass"] else "MQTT telemetry"
        values = {**args, "mqtt_port": int(args["mqtt_port"])}
    else:
        raise ToolError(Error.INVALID_ARGUMENT)
    return Change(lambda: _save(values), state, (confirm.Value("host", host, "public"),
                                                 confirm.Value("credential", credential, "public")))


def _test(key):
    from main import _ntfy_push
    if key == "mqtt_test":
        state = saved("mqtt_broker", "mqtt_port", "mqtt_user", "mqtt_pass", "mqtt_tls", "mqtt_tls_insecure")

        def test():
            return mqtt_check.check_connection(state["mqtt_broker"], state["mqtt_port"], state["mqtt_user"],
                                               crypto.decrypt(state["mqtt_pass"]), state["mqtt_tls"] == "1",
                                               state["mqtt_tls_insecure"] == "1")[0]
    elif key == "ntfy_test":
        np = _ntfy_push()
        state = saved("ntfy_server", "ntfy_topic", "ntfy_token")
        server = state["ntfy_server"] or np.DEFAULT_SERVER
        if not np.valid_topic(state["ntfy_topic"]) or not np.valid_server(server):
            raise ToolError(Error.INTEGRATION_UNAVAILABLE)

        def notify():
            if demo.is_demo():
                return {}
            ok, _ = np.post(np.Request(server, state["ntfy_topic"], crypto.decrypt(state["ntfy_token"]),
                                       np.TITLE, "Mate notification test"))
            if not ok:
                raise RuntimeError("Notification delivery unknown")
            return {"connected": True}
        return Change(notify, state)
    else:
        state = saved("ocm_key", "tomtom_key")

        def test():
            checks = [check(crypto.decrypt(state[k]))[0] for k, check in (
                ("ocm_key", charger_locator.test_ocm_key), ("tomtom_key", charger_locator.test_tomtom_key)) if state[k]]
            return bool(checks) and all(checks)
    return Change(connection_test(test), state)


def _settings(args, car, principal, vehicles):
    from cloud_import_policy import FROM_KEY, KEY, past_months
    from main import _ADVANCED_DEFAULTS, _ntfy_push, _save_capacity

    key = args["action"]
    data = {k: v for k, v in args.items() if k not in ("action", "target", "vehicle_id")}
    if key in ("poll_cadence", "retention", "map_display"):
        data = {k: int(v) for k, v in data.items()}
    if not data and not key.endswith("_test"):
        raise ToolError(Error.INVALID_ARGUMENT)
    if key.endswith("_test"):
        return _test(key)
    if key == "integration_destination":
        return _destination(data)
    if key == "timezone":
        if data["timezone"] and data["timezone"] not in available_timezones():
            raise ToolError(Error.INVALID_ARGUMENT)
        return Change(lambda: mate.set_timezone(data["timezone"]), mate.get_timezone())
    if key == "currency":
        return Change(lambda: mate.set_currency(data["currency"]), mate.get_currency_code())
    if key == "capacity":
        nominal = data.get("battery_nominal_kwh") or mate.get_soh_reference_kwh() or mate.get_battery_capacity_kwh()
        return Change(lambda: _save_capacity(data["battery_capacity_kwh"], nominal), nominal)
    secrets = {}
    if key == "advanced":
        if data.pop("reset", False):
            if data:
                raise ToolError(Error.INVALID_ARGUMENT)
            data = {k: v[0] for k, v in _ADVANCED_DEFAULTS.items()}
        if not data:
            raise ToolError(Error.INVALID_ARGUMENT)
    elif key in ("outside_temp", "elevation"):
        data = {key + "_enabled": data["enabled"]}
    elif key == "cloud_import":
        month = data["from_month"]
        if month and month not in {f"{y:04d}-{m:02d}" for y, m in past_months(mate.today_local())}:
            raise ToolError(Error.INVALID_ARGUMENT)
        data = {KEY: data["enabled"], FROM_KEY: month}
    elif key == "trip_defaults":
        data = {"default_drive_mode": data["drive_mode"] or "",
                "default_one_pedal": "" if data["one_pedal"] is None else data["one_pedal"]}
    elif key == "abrp":
        secrets = {"abrp_token_" + car.vin.lower(): data.get("token")}
        data = {"abrp_enabled": data["enabled"]}
    elif key == "ntfy":
        if (data["enabled"] or data["topic"]) and not _ntfy_push().valid_topic(data["topic"]):
            raise ToolError(Error.INVALID_ARGUMENT)
        secrets = {"ntfy_token": data.get("token")}
        data = {"ntfy_enabled": data["enabled"], "ntfy_topic": data["topic"],
                "ntfy_groups": ",".join(data["groups"]) or "none"}
    elif key == "mqtt":
        secrets = {"mqtt_pass": data.pop("password", None)}
        if "username" in data:
            data["user"] = data.pop("username")
        data = {"mqtt_" + k: v for k, v in data.items()}
    elif key == "geocoder":
        secrets = {"geocoder_key": data.pop("key", None)}
        data["geocoder_provider"] = data.pop("provider")
    elif key == "charger_locator":
        secrets = {k: data.get(k) for k in ("tomtom_key", "ocm_key")}
        data = {"charger_locator": data["enabled"]}
    return Change(lambda: _save(data, secrets), saved(*data, *secrets))


async def invoke_async(app, context, principal, arguments):
    return await apply(app, context, DEFINITION.name, arguments, _settings)
