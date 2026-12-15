"""One native submission per command. History observes native settlements without polling."""
import hashlib
import sqlite3
import uuid
from datetime import datetime, timezone

import api_v2_bridge
import db_reader
import demo

from .catalog import OPERATIONS
from .config import require_scope, state_dir
from .confirm import CommandResult, NoWrite
from .membership import account_binding
from .native_proof import current_proof
from .results import Error, Outcome, ToolError, receipt_result
from .store import Store
from .vehicles import Vehicles


_LOG_OUTCOME = {
    'confirmed': Outcome.CONFIRMED, 'car_state_confirmed': Outcome.CONFIRMED,
    'accepted_unconfirmed': Outcome.ACCEPTED_UNCONFIRMED, 'timeout_car': Outcome.ACCEPTED_UNCONFIRMED,
    'car_state_not_seen': Outcome.ACCEPTED_UNCONFIRMED, 'rejected': Outcome.REFUSED,
}
_BROWSER_ACTIONS = {
    'set_charge_limit': 'update_schedules.charge_limit',
    'save_charge_schedule': 'update_schedules.charge_schedule',
    'save_climate_schedule': 'update_schedules.climate_schedule',
    'set_windows': 'set_comfort.windows', 'seat_comfort': 'set_comfort.seat',
    'send_destination': 'send_destination', 'prepare_car_now': 'prepare_car.now',
    '_send_ac_on': 'set_climate', 'set_climate_temp': 'set_climate.temperature',
}


def _binding(username, user_id):
    return account_binding(hashlib.sha256(username.encode()).hexdigest(), user_id)


def _log(vin, log_id):
    if log_id is None:
        return None
    try:
        return db_reader._get().execute(
            'SELECT ts, action, outcome FROM command_log WHERE id=? AND vin=?', (log_id, vin)).fetchone()
    except sqlite3.OperationalError:
        return None


def _begin(store, target, operation, agent):
    command_id = 'c_' + uuid.uuid4().hex
    with store.connect() as db:
        db.execute("""INSERT INTO commands(command_id,at,agent,vehicle_id,local_id,operation,outcome)
                      VALUES (?,?,?,?,?,?,'unknown')""",
                   (command_id, datetime.now(timezone.utc).isoformat(), agent, target.public_id, target.local_id,
                    operation))
    return command_id


def _finish(store, target, result):
    row = _log(target.vin, result.mate_log_id)
    with store.connect() as db:
        db.execute("""UPDATE commands SET outcome=?, reason=?, retry_in=?, refusal_code=?,
                      mate_log_id=?, mate_timestamp=?, mate_action=? WHERE command_id=?""",
                   (result.outcome.value, result.reason, result.retry_in, result.code, result.mate_log_id,
                    row['ts'] if row else None, row['action'] if row else None, result.command_id))
    return result


def observe_browser(call):
    """Only native rows witnessed under this account can be shown to an MCP client."""
    username, user_id = call.account
    if not username or user_id is None or demo.is_demo():
        return
    binding = _binding(username, user_id)
    if current_proof().binding != binding:
        return
    store = Store(state_dir())
    vehicles = Vehicles(store)
    _, members = vehicles._members(binding)
    if call.vin not in members:
        return
    target = vehicles._target(binding, members[call.vin])
    operation = 'send_command.' + call.action
    if operation not in OPERATIONS:
        operation = _BROWSER_ACTIONS.get(call.action, 'browser_command')
    log = _log(call.vin, call.log_id)
    if log is None or log['action'] != call.action:
        return
    command_id = _begin(store, target, operation, None)
    _finish(store, target, CommandResult(command_id, target.public_id, operation,
                                         _LOG_OUTCOME.get(log['outcome'], Outcome.UNKNOWN),
                                         mate_log_id=call.log_id))


def history(store, target, command_id=None):
    query = 'SELECT * FROM commands WHERE vehicle_id=? AND local_id=?'
    args = [target.public_id, target.local_id]
    if command_id is not None:
        query += ' AND command_id=?'
        args.append(command_id)
    with store.connect() as db:
        rows = db.execute(query + ' ORDER BY at DESC, command_id DESC LIMIT 20', args).fetchall()
    if command_id is not None and not rows:
        raise ToolError(Error.NOT_FOUND)
    items = []
    for row in rows:
        outcome = Outcome(row['outcome'])
        log = _log(target.vin, row['mate_log_id'])
        if (log and log['ts'] == row['mate_timestamp'] and log['action'] == row['mate_action']
                and outcome != Outcome.NOT_SENT):
            outcome = _LOG_OUTCOME.get(log['outcome'], Outcome.UNKNOWN)
        receipt = CommandResult(row['command_id'], target.public_id, row['operation'], outcome,
                                row['reason'], row['retry_in'], row['refusal_code'], row['mate_log_id'],
                                target.binding == 'demo')
        items.append({**receipt.payload(), 'at': row['at'], 'source': 'browser' if row['agent'] is None else 'mcp'})
    return items


def dispatch(app, scope, principal, operation, vehicle_id, *, native=None, capability=None, demo_apply=None, satisfied=False):
    """Run inside confirm.run's synchronous work callback after approving this exact operation."""
    import main

    op = OPERATIONS.get(operation)
    if not op or op.scope != 'control':
        raise NoWrite(Error.INVALID_ARGUMENT)
    standard = op.tool.name == 'mate_send_command'
    if standard:
        native = native or main._COMMANDS[op.action]
        capability = capability or op.action
    if not callable(native):
        raise NoWrite(Error.INVALID_ARGUMENT)
    vehicles = Vehicles(app.store)

    def authorize():
        config, current = app.authorize_context(scope)
        if current != principal or config.probe:
            raise ToolError(Error.FORBIDDEN)
        require_scope(config, current.scopes, op.scope)

    def check(target):
        authorize()
        vehicle, _ = db_reader.get_vehicle()
        if not vehicle or (vehicle['id'], vehicle['vin']) != (target.local_id, target.vin):
            raise ToolError(Error.NOT_FOUND)
        if capability and not main.command_supported(vehicle, capability):
            raise ToolError(Error.UNSUPPORTED_CAPABILITY)
        return target, vehicle

    try:
        target, vehicle = vehicles.with_local(vehicle_id, check)
    except ToolError as exc:
        raise NoWrite(Error(exc.details['code'])) from None

    def guard(api, vin):
        try:
            if vin != target.vin or _binding(api.username, api.user_id) != target.binding:
                raise ToolError(Error.NOT_FOUND)
            live, _ = vehicles.with_local(vehicle_id, check)
            if live.local_id != target.local_id or live.vin != vin or live.binding != target.binding:
                raise ToolError(Error.NOT_FOUND)
        except (ToolError, AttributeError):
            raise api_v2_bridge.CommandBlocked('Command target no longer available') from None

    command_id = _begin(app.store, target, operation, principal.agent)

    def complete(outcome, **fields):
        result = CommandResult(command_id, vehicle_id, operation, outcome, **fields)
        return _finish(app.store, target, result)

    with db_reader.vehicle_scope(target.local_id):
        if standard:
            if main._blocked_while_driving(op.action, db_reader.get_latest_status() or {}, lambda key: key):
                return complete(Outcome.NOT_SENT, reason='driving')
            wait, _ = main.reserve_command()
            if wait:
                return complete(Outcome.NOT_SENT, reason='cooldown', retry_in=wait)
        if target.binding == 'demo':
            if demo_apply:
                demo_apply(target.vin)
            return complete(Outcome.CONFIRMED, demo=True)
        if satisfied:
            return complete(Outcome.CONFIRMED)
        if not db_reader.get_operate_pin(target.vin):
            return complete(Outcome.NOT_SENT, reason='no_pin')
        try:
            _, _, call = main.send_to_vehicle(vehicle, native, guard=guard)
        except Exception:
            return complete(Outcome.UNKNOWN)
        if call.blocked:
            return complete(Outcome.NOT_SENT, reason=call.blocked, mate_log_id=call.log_id)
        result = receipt_result(call.receipt)
        if call.refusal and capability:
            main.remember_command_refusal(capability, call.refusal, call.account)
        return complete(Outcome(result['outcome']), code=result.get('code'), mate_log_id=call.log_id)
