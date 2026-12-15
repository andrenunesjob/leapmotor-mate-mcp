"""Passive command history for one verified vehicle."""
from datetime import datetime, timezone

import demo
from mcp import types

from ..commands import history
from ..results import Outcome
from ..vehicles import Vehicles

_VEHICLE = {'type': 'string', 'pattern': '^v_[a-f0-9]{32}$'}
_COMMAND = {'type': 'string', 'pattern': '^c_[a-f0-9]{32}$'}
_TIME = {'type': 'string', 'format': 'date-time'}
_FIELDS = {
    'command_id': _COMMAND, 'at': _TIME, 'vehicle_id': _VEHICLE, 'operation': {'type': 'string'},
    'source': {'enum': ['browser', 'mcp']},
    'outcome': {'enum': [o.value for o in (Outcome.CONFIRMED, Outcome.ACCEPTED_UNCONFIRMED, Outcome.REFUSED,
                                           Outcome.NOT_SENT, Outcome.UNKNOWN)]},
    'reason': {'enum': ['driving', 'cooldown', 'contract', 'no_pin']},
    'retry_in': {'type': 'integer'}, 'code': {'type': 'integer'},
    'mate_log_id': {'type': 'integer'}, 'demo': {'type': 'boolean'},
}
_OUTPUT = {
    'outcome': {'const': 'done'}, 'as_of': _TIME, 'source': {'enum': ['cache', 'demo']},
    'membership_verified_at': _TIME, 'vehicle_id': _VEHICLE,
    'items': {'type': 'array', 'maxItems': 20, 'items': {
        'type': 'object', 'properties': _FIELDS, 'additionalProperties': False,
        'required': ['command_id', 'at', 'vehicle_id', 'operation', 'source', 'outcome']}},
}
DEFINITION = types.Tool(
    name='mate_get_command_status',
    description='Read one command or the newest 20 recorded commands. Never contacts the car.',
    annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
    inputSchema={'type': 'object', 'properties': {'vehicle_id': _VEHICLE, 'command_id': _COMMAND},
                 'required': ['vehicle_id'], 'additionalProperties': False},
    outputSchema={'type': 'object', 'properties': _OUTPUT, 'required': list(_OUTPUT), 'additionalProperties': False},
)


def invoke(app, scope, principal, arguments):
    def read(target):
        items = history(app.store, target, arguments.get('command_id'))
        return dict(outcome='done', vehicle_id=target.public_id, source='demo' if demo.is_demo() else 'cache',
                    as_of=datetime.now(timezone.utc).isoformat(), membership_verified_at=target.verified_at,
                    items=items), f'Command history ({len(items)} entries)'

    return Vehicles(app.store).with_local(arguments['vehicle_id'], read)
