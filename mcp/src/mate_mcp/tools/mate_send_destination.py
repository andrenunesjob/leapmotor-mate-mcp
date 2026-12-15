from functools import partial

from . import _actions

DEFINITION = _actions.definition("mate_send_destination", "Send one navigation destination to the selected car.",
                                 {None: _actions.DESTINATION})


def send(target, args, extra, dispatch, check_target):
    import command_client
    return dispatch(partial(command_client.send_destination, **args), "navigation")


async def invoke_async(app, context, principal, arguments):
    return await _actions.run(app, context, principal, arguments, "send_destination", send)
