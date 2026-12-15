"""Saved rates, per-car places, and Mate's native pricing cascade."""
import anyio
import db_reader as mate
import demo

from .. import confirm
from ..results import Error, ToolError
from ..vehicles import Vehicles
from .mate_get_prices import ID, NUMBER, STRING, VEHICLE, obj
from .mate_update_settings import ENABLED, Change, action, apply, definition, integer, number, saved, text


_RATE = number(0, 100000)
_RATES = {**obj(dict.fromkeys(mate.PRICE_KEYS, _RATE), []), "minProperties": 1}
_MODE = {key: {"enum": [m for m in mate._COST_MODES if mate._mode_allowed(key, m)]} for key in mate.PRICE_KEYS}
_CLOCK = text(5, r"^(?:(?:[01]\d|2[0-3]):[0-5]\d|24:00)$")
_BAND = obj({"start": _CLOCK, "end": _CLOCK, "prices": _RATES,
             "days": {"type": "array", "uniqueItems": True, "items": integer(0, 6)}}, ["start", "end", "prices"])
_SENSOR = {"charge_type": {"enum": list(mate.PRICE_KEYS)}, "entity": text(256, r"^(?:(?:sensor|input_number)\.[a-z0-9_]+)?$")}
_PLACE = {"name": text(80, r"\S"), "latitude": number(-90, 90), "longitude": number(-180, 180),
          "radius_m": number(25, 500), "rate": number(0, 100),
          "charge_type": {"enum": [*mate.PRICE_KEYS, "FREE"]}, **ENABLED}
_DIFF = obj({**VEHICLE, "charge_id": ID, "old_cost": NUMBER, "new_cost": NUMBER})

DEFINITION = definition(
    "mate_update_prices",
    "Configure shared prices or a verified vehicle's named place. Enabling either Home toggle applies Mate's "
    "pricing to eligible records on verified cars and reports all changed costs including merged pieces.",
    {
        "set_flat": action({"rates": _RATES}),
        "set_mode": action({"modes": {**obj(_MODE, []), "minProperties": 1}}),
        "set_tou_bands": action({"method": {"enum": ["start", "split"]},
                                 "bands": {"type": "array", "maxItems": 100, "items": _BAND}}),
        "set_dynamic_sensor": action(_SENSOR),
        "set_custom_kwh_sensor": action(_SENSOR),
        "save_charging_place": action(_PLACE, {"id": ID}, vehicle=True),
        "set_home_default": action(ENABLED),
        "set_auto_home": action(ENABLED),
    },
    {"currency": STRING, "changed": {"type": "array", "items": _DIFF},
     "priced": {"type": "integer"}, "total": NUMBER},
)


def _sweep(db, vehicles, auto):
    if not auto and not mate.get_charge_prices().get("price_home_kwh"):
        return []
    if demo.is_demo():
        ids = vehicles._members("demo")[1].values()
    else:
        ids = [row["vehicle_id"] for row in vehicles.list()[0]]
    groups = []
    size = 0

    def candidates(car):
        pending = [row["id"] for row in mate.pending_home_charges(db, car.local_id, auto=auto)]
        affected = set(pending)
        for cid in pending:
            affected.update(mate._merged_piece_ids(db, cid))
        rows = []
        for cid in sorted(affected):
            row = db.execute("SELECT * FROM charges WHERE id=? AND vehicle_id=?", (cid, car.local_id)).fetchone()
            if row is None:
                raise ToolError(Error.CONFLICT)
            rows.append(dict(row))
        return pending, rows

    for public_id in ids:
        pending, rows = vehicles.with_local(public_id, candidates)
        size += len(rows)
        if size > 10000:
            raise ToolError(Error.INVALID_ARGUMENT)
        if pending:
            groups.append((public_id, pending, rows))
    return groups


def _home(args, vehicles):
    auto = args["action"] == "set_auto_home"
    setting = "wallbox_auto_home" if auto else "home_charges_default"
    if not args["enabled"]:
        return Change(lambda: mate.set_setting(setting, "0"))
    planned = _sweep(mate._get(), vehicles, auto)

    def write():
        changed = []
        with mate._conn_rw() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if _sweep(db, vehicles, auto) != planned:
                    raise ToolError(Error.CONFLICT)
            except ToolError as error:
                raise confirm.NoWrite(Error(error.details["code"])) from None
            db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?, '1')", (setting,))
            for public_id, pending, before in planned:
                def price(car):
                    for cid in pending:
                        mate._update_charge_type(db, cid, "HOME")
                    for row in before:
                        cost = db.execute("SELECT cost FROM charges WHERE id=?", (row["id"],)).fetchone()[0]
                        if cost != row["cost"]:
                            changed.append({"vehicle_id": car.public_id, "charge_id": row["id"],
                                            "old_cost": row["cost"], "new_cost": cost})
                vehicles.with_local(public_id, price)
        return {"changed": changed, "priced": sum(len(ids) for _, ids, _ in planned),
                "total": round(sum(row["new_cost"] or 0 for row in changed), 2), "currency": mate.get_currency_code()}

    state = [planned, mate.get_charge_prices(), mate.get_cost_config(), saved("dynamic_price_entities", "custom_kwh_entities")]
    return Change(write, state, (confirm.Value("affected_charges", sum(len(rows) for _, _, rows in planned), "public"),))


def _prices(args, car, principal, vehicles):
    from main import _save_prices

    key = args["action"]
    if key == "set_flat":
        rates = {mate.PRICE_KEYS[k]: str(v) for k, v in args["rates"].items()}
        return Change(lambda: _save_prices(rates), saved(*rates, "wallbox_active_profile"))
    if key == "set_mode":
        modes = mate.get_cost_config()["modes"] | args["modes"]
        return Change(lambda: mate.save_cost_modes(modes), modes)
    if key == "set_tou_bands":
        cfg = mate.get_cost_config()
        return Change(lambda: mate.save_cost_config(cfg["mode"], args["method"], args["bands"]), cfg)
    if key in ("set_dynamic_sensor", "set_custom_kwh_sensor"):
        save = mate.save_dynamic_price_entity_for if key == "set_dynamic_sensor" else mate.save_custom_kwh_entity_for
        return Change(lambda: save(args["charge_type"], args["entity"]))
    if key == "save_charging_place":
        if "location" not in principal.scopes:
            raise ToolError(Error.FORBIDDEN)
        if args["latitude"] == args["longitude"] == 0:
            raise ToolError(Error.INVALID_ARGUMENT)
        state = None
        if "id" in args:
            row = mate._get().execute("SELECT * FROM charging_places WHERE id=? AND vehicle_id=?",
                                      (args["id"], car.local_id)).fetchone()
            if row is None:
                raise ToolError(Error.NOT_FOUND)
            state = dict(row)
        form = {**args, "vehicle_id": car.local_id, "enabled": "on" if args["enabled"] else ""}
        return Change(lambda: mate.save_charging_place(form), state)
    return _home(args, vehicles)


async def invoke_async(app, context, principal, arguments):
    if demo.is_demo() and arguments["action"] in ("set_auto_home", "set_home_default"):
        await anyio.to_thread.run_sync(Vehicles(app.store).list)
    return await apply(app, context, DEFINITION.name, arguments, _prices)
