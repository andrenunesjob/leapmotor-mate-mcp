from . import _controls

NAME = "mate_set_comfort"
DEFINITION = _controls.definition(NAME, "Set a front seat level or move all windows to a supported stop.", {
    "seat": {"function": {"enum": ["heat", "vent"]}, "side": {"enum": ["driver", "passenger"]},
             "level": {"type": "integer", "minimum": 0, "maximum": 3}},
    "windows_open": {"percent": {"type": "integer", "minimum": 1, "maximum": 100}},
    "windows_close": {},
})


async def invoke_async(app, context, principal, arguments):
    return await _controls.invoke(NAME, app, context, principal, arguments)
