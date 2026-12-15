from ..catalog import CATALOG
from . import _controls

NAME = "mate_send_command"
UNAVAILABLE_ACTIONS = {"battery_preheat_off", "sentry_on", "sentry_off", "charge_start", "charge_stop",
                       "start_charging", "stop_charging"}
DEFINITION = _controls.definition(NAME, "Send one named vehicle command. Climate actions never toggle off.",
                                  dict.fromkeys(CATALOG[NAME].actions, {}))


async def invoke_async(app, context, principal, arguments):
    return await _controls.invoke(NAME, app, context, principal, arguments)
