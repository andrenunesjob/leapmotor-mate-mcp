"""Address only the configured wallbox number, with its own advertised range."""
from decimal import Decimal, InvalidOperation

import anyio
import demo
import ha_client

from .. import confirm
from ..results import Error, Outcome, ToolError
from . import _actions

DEFINITION = _actions.definition("mate_set_wallbox_current", "Set the mapped wallbox current in amperes.",
                                 {None: {"amps": {"type": "number", "exclusiveMinimum": 0}}}, instance=True)


def mapping():
    entity = ha_client.get_mapping().get("max_current")
    if not entity or not entity.startswith("number."):
        raise ToolError(Error.NOT_READY)
    base = ha_client._creds()[0]
    if not base and not demo.is_demo():
        raise ToolError(Error.NOT_READY)
    return entity, base, demo.is_demo()


def limits(entity):
    if demo.is_demo():
        return (Decimal(6), Decimal(32), Decimal(1))
    state = ha_client.get_state(entity)
    if not state or state.get("entity_id") != entity:
        raise ToolError(Error.INTEGRATION_UNAVAILABLE)
    attrs = state.get("attributes") or {}
    try:
        values = tuple(Decimal(str(attrs[k])) for k in ("min", "max", "step"))
    except (InvalidOperation, KeyError):
        raise ToolError(Error.NOT_READY) from None
    if not all(v.is_finite() for v in values) or values[2] <= 0 or attrs.get("unit_of_measurement") != "A":
        raise ToolError(Error.NOT_READY)
    return values


async def invoke_async(app, context, principal, arguments):
    def inspect():
        entity, base, simulated = mapping()
        low, high, step = limits(entity)
        current = Decimal(str(arguments["amps"]))
        if not current.is_finite() or not low <= current <= high or (current - low) % step:
            raise ToolError(Error.INVALID_ARGUMENT)
        return [entity, base, simulated, str(low), str(high), str(step)]

    expected = await anyio.to_thread.run_sync(inspect)

    def apply(args, extra, reauthorize):
        if inspect() != expected or list(mapping()) != expected[:3]:
            raise confirm.NoWrite(Error.CONFLICT)
        reauthorize()
        if expected[2]:
            extra["demo"] = True
            return Outcome.DONE
        ok = ha_client.call_service("number", "set_value", {"entity_id": expected[0], "value": args["amps"]},
                                    expected_base=expected[1])
        return Outcome.DONE if ok else Outcome.UNKNOWN

    return await _actions.run(app, context, principal, arguments, "set_wallbox_current", apply,
                              binding=lambda: expected)
