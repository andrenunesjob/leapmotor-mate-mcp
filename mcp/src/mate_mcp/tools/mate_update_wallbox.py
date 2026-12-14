"""Write the shared wallbox configuration and restore named snapshots."""
import json

import db_reader as mate
import demo
import ha_client as ha

from .. import confirm
from ..results import Error, ToolError
from .mate_update_settings import (
    ENABLED, SECRET, STRING, URL, Change, action, apply, connection_test, definition, destination,
    number, obj, saved, text,
)


_PROFILE = {"profile_id": text(8, r"^[a-f0-9]{8}$")}
_ENTITIES = {role: text(256, r"^number\.[a-z0-9_]+$" if role == "max_current" else r"^sensor\.[a-z0-9_]+$")
             for role in ha.WB_ROLES}

DEFINITION = definition(
    "mate_update_wallbox",
    "Configure the shared wallbox. set_entities replaces all mappings. Connection and profile load require admin. "
    "Omit ha_token to retain the current credential.",
    {
        "set_connection": action({"ha_url": URL}, {"ha_token": SECRET}),
        "set_entities": action({"entities": obj(_ENTITIES, [])},
                               {"max_power_static": number(0, 100000), "max_power_static_unit": {"enum": ["kW", "A"]}}),
        "set_keywords": action({"keywords": text(1024)}),
        "save_profile": action({"name": text(100, r"\S")}),
        "load_profile": action(_PROFILE),
        "delete_profile": action(_PROFILE),
        "test_connection": action({}),
        "set_enabled": action(ENABLED),
    },
    {"profile_id": STRING},
)


def _connection_preview(url, source):
    return (confirm.Value("host", destination(url) if url else "No endpoint", "public"),
            confirm.Value("credential", source, "public"))


def _wallbox(args, car, principal, vehicles):
    from main import _delete_wallbox_profile, _get_wallbox_profiles, _load_wallbox_profile, _save_wallbox_profile

    key = args["action"]
    if key == "set_enabled":
        return Change(lambda: mate.set_setting("wallbox_enabled", str(int(args["enabled"]))))
    if key == "test_connection":
        return Change(connection_test(lambda: ha.test_connection()["ok"]), saved("ha_url", "ha_token"))
    if key == "set_connection":
        url = args["ha_url"].rstrip("/")
        old = saved("ha_url", "ha_token")
        source = "new HA token" if "ha_token" in args else "saved HA token" if old["ha_token"] else "none"

        def connect():
            mate.save_ha_connection(url, args.get("ha_token"))
            result = {"configured": bool(mate.get_setting("ha_token"))}
            if not demo.is_demo():
                result["connected"] = ha.test_connection()["ok"]
            return result
        return Change(connect, old, _connection_preview(url, source))
    if key in ("set_entities", "set_keywords"):
        if key == "set_entities":
            values = {"wallbox_entities": json.dumps(args["entities"]),
                      "wb_max_power_static": str(args.get("max_power_static", "")),
                      "wb_max_power_unit": args.get("max_power_static_unit", "kW")}
        else:
            values = {"wb_keywords": args["keywords"].strip()}

        def write():
            mate.save_integration_settings({**values, "wallbox_active_profile": ""})
        return Change(write, saved(*values))

    profiles = _get_wallbox_profiles()
    if key == "save_profile":
        name = args["name"].strip()
        if any(p["name"].strip().lower() == name.lower() for p in profiles):
            raise ToolError(Error.CONFLICT)
        state = saved("ha_url", "ha_token", "wb_keywords", "wallbox_entities", "wallbox_enabled",
                      "wallbox_auto_home", *mate.PRICE_KEYS.values())
        return Change(lambda: {"profile_id": _save_wallbox_profile(profiles, name)}, state)

    profile = next((p for p in profiles if p["id"] == args["profile_id"]), None)
    if not profile:
        raise ToolError(Error.NOT_FOUND)
    if key == "delete_profile":
        def remove():
            _delete_wallbox_profile(profile["id"])
        return Change(remove, profile)
    if mate._get().execute("SELECT 1 FROM charges WHERE ended_at IS NULL LIMIT 1").fetchone():
        raise ToolError(Error.CONFLICT)
    current_token = mate.get_setting("ha_token")
    source = "profile HA token" if profile.get("ha_token") else "saved HA token" if current_token else "none"
    return Change(lambda: _load_wallbox_profile(profile), [profile, current_token],
                  _connection_preview(profile.get("ha_url", ""), source))


async def invoke_async(app, context, principal, arguments):
    return await apply(app, context, DEFINITION.name, arguments, _wallbox)
