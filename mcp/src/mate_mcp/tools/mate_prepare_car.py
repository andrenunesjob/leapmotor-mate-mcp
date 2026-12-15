from functools import partial

from .. import confirm
from ..results import Error, Outcome, ToolError
from . import _actions

DEFINITION = _actions.definition("mate_prepare_car", "Start preparation or stop each comfort function once.",
                                 {"now": {"bundle": _actions.BUNDLE}, "off": {}})


def prepare(target, args, extra, dispatch, check_target):
    import command_client

    if "bundle" in args:
        try:
            bundle = _actions.bundle(args["bundle"])
        except ToolError:
            raise confirm.NoWrite(Error.INVALID_ARGUMENT) from None
        return dispatch(partial(command_client.prepare_car_now, bundle), "prepare_car")

    steps = extra["steps"] = []
    for name, fn in command_client.prepare_off_steps():
        try:
            result = dispatch(fn, "prepare_car")
            steps.append({"step": name, **result.payload()})
        except confirm.NoWrite as exc:
            steps.append({"step": name, "outcome": "not_sent", "reason": exc.details["code"]})
        except Exception:
            steps.append({"step": name, "outcome": "unknown"})
    if target.binding == "demo":
        extra["demo"] = True
    outcomes = {step["outcome"] for step in steps}
    return Outcome(outcomes.pop()) if len(outcomes) == 1 else Outcome.UNKNOWN


async def invoke_async(app, context, principal, arguments):
    return await _actions.run(app, context, principal, arguments, "prepare_car." + arguments["action"], prepare)
