"""Location-scoped lookups using Mate's geocoders and combined charging directory."""
import json
from datetime import datetime, timezone

import charger_locator
import db_reader as mate
import demo
import geocode
from mcp import types

from ..catalog import CATALOG
from ..results import Error, ToolError
from ..vehicles import Vehicles
from .mate_get_settings import require_existing_key


_NAME = "mate_get_navigation"
_ID = {"type": "string", "pattern": "^v_[a-f0-9]{32}$"}
_TIME = {"type": "string", "format": "date-time"}
_VIEW = {"enum": list(CATALOG[_NAME].actions)}
_OUTPUT = {"outcome": {"const": "done"}, "view": _VIEW, "as_of": _TIME,
           "target": {"enum": ["instance", "vehicle"]}, "demo": {"type": "boolean"},
           "source": {"enum": ["geocoder", "charger_locator"]}, "data": {"type": "object"}}


def _inputs(view, fields, required=()):
    vehicle = view != "geocode"
    props = {"view": {"const": view}, "target": {"const": "vehicle" if vehicle else "instance"}}
    if vehicle:
        props["vehicle_id"] = _ID
    return {"type": "object", "properties": {**props, **fields}, "additionalProperties": False,
            "required": [*props, *required]}


DEFINITION = types.Tool(
    name=_NAME, description="Requires location. Geocode a typed address or look up a verified car's recent "
                            "stored position using Mate's external geocoders or charging directories.",
    annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True),
    inputSchema={"type": "object", "properties": {"view": _VIEW}, "oneOf": [
        _inputs("geocode", {"address": {"type": "string", "maxLength": 300, "pattern": r"\S"},
                            "city": {"type": "string", "maxLength": 100}}, ["address"]),
        _inputs("reverse_geocode", {}), _inputs("current_address", {}),
        _inputs("nearby_chargers", {"radius_m": {"type": "integer", "minimum": 250, "maximum": 10000},
                                    "limit": {"enum": [25, 50, 100]},
                                    "operator": {"type": "string", "maxLength": 40}})]},
    outputSchema={"type": "object", "properties": {**_OUTPUT, "vehicle_id": _ID,
                  "membership_verified_at": _TIME, "position_age_s": {"type": "integer"}},
                  "required": list(_OUTPUT), "additionalProperties": False},
)


def _nearby(lat, lon, args):
    require_existing_key("ocm_key", "tomtom_key")
    radius = args.get("radius_m", 2000)
    operator = args.get("operator", "").strip()
    attempts = []
    for distance in [radius] + [r for r in (2500, 5000, 10000) if r > radius and not operator]:
        coverage = {"radius_m": distance}
        rows = charger_locator.find_nearby(lat, lon, distance, 5 if attempts else args.get("limit", 25),
                                           operator, coverage=coverage)
        if rows is None:
            raise ToolError(Error.INTEGRATION_UNAVAILABLE)
        attempts.append(coverage)
        if rows:
            break
    return {"stations": [{key: row.get(key) for key in ("name", "lat", "lon", "dist_m", "info", "address")}
                         for row in rows], "attempts": attempts, "widened": len(attempts) > 1}


def _address(view, args, lat, lon):
    require_existing_key("geocoder_key")
    provider = mate.get_setting("geocoder_provider")
    key = mate.get_secret("geocoder_key") or None
    if view == "geocode":
        result = geocode.geocode(args["address"].strip(), args.get("city", "").strip(), provider, key)
        fields = ("lat", "lon", "label")
    elif view == "current_address":
        address = geocode.reverse_geocode(lat, lon, provider, key)
        result = {"display_name": address} if address else None
        fields = ("display_name",)
    else:
        result = geocode.reverse_place(lat, lon, provider, key)
        fields = ("name", "house_number", "road", "suburb", "locality", "postcode", "country_code", "display_name")
    if not result:
        raise ToolError(Error.NOT_FOUND)
    return {field: result.get(field) for field in fields}


def invoke(app, scope, principal, arguments):
    if "location" not in principal.scopes:
        raise ToolError(Error.FORBIDDEN)
    view = arguments["view"]

    def read(target=None):
        if demo.is_demo():
            raise ToolError(Error.INTEGRATION_UNAVAILABLE)
        nearby = view == "nearby_chargers"
        result = dict(outcome="done", view=view, target=arguments["target"], demo=False,
                      source="charger_locator" if nearby else "geocoder")
        lat = lon = None
        if target:
            status = mate.get_latest_status() or {}
            lat, lon = status.get("latitude"), status.get("longitude")
            age = status.get("position_age_s")
            if (not mate.has_gps_fix(lat, lon) or not (-90 <= lat <= 90 and -180 <= lon <= 180)
                    or age is None or not 0 <= age <= mate.DATA_AGE_STALE_S):
                raise ToolError(Error.NOT_READY)
            result.update(vehicle_id=target.public_id, membership_verified_at=target.verified_at, position_age_s=age)
        result["data"] = _nearby(lat, lon, arguments) if nearby else _address(view, arguments, lat, lon)
        if len(json.dumps(result["data"], allow_nan=False).encode()) > 1_990_000:
            raise ToolError(Error.INTEGRATION_UNAVAILABLE)
        result["as_of"] = datetime.now(timezone.utc).isoformat()
        return result, "Nearby charging stations" if nearby else "Address lookup"

    if view == "geocode":
        return read()
    return Vehicles(app.store).with_local(arguments["vehicle_id"], read)
