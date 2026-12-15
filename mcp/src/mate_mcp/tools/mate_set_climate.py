from . import _controls

NAME = "mate_set_climate"
DEFINITION = _controls.definition(NAME, "Set climate temperature, fan speed or recirculation on one car.", {
    "temperature": {"celsius": {"type": "integer", "minimum": 18, "maximum": 32}},
    "fan": {"level": {"type": "integer", "minimum": 1, "maximum": 9}},
    "recirculation": {"state": {"enum": ["on", "off"]}},
})


async def invoke_async(app, context, principal, arguments):
    return await _controls.invoke(NAME, app, context, principal, arguments)
