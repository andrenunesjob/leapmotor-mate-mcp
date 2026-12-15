"""Mate-side administrative operations. No native response body or exception is forwarded."""
from collections import Counter
import hashlib
import re

import auth
import command_client
import db_reader as mate
import demo
import research

from .. import confirm, operations
from ..results import Error, ToolError


def validate(action, args, scopes):
    if action == "set_web_password" and auth.env_password_wins():
        raise ToolError(Error.FORBIDDEN)
    if action == "demo_mode" and (args["enabled"] == demo.is_demo() or
                                  args["enabled"] and mate.is_setup_complete()):
        raise ToolError(Error.INVALID_ARGUMENT)
    if action == "charger_locator_backfill" and "location" not in scopes:
        raise ToolError(Error.FORBIDDEN)
    if action.startswith("research_"):
        if not research.research_enabled():
            raise ToolError(Error.UNSUPPORTED_CAPABILITY)
        if action != "research_consent":
            if mate.get_setting("research_consent") != "1" or "record_text" not in scopes:
                raise ToolError(Error.FORBIDDEN)


def link(store, args):
    user, password, pin = (args[key].strip() for key in ("user", "password", "pin"))
    detected = command_client.detect_vehicle(user, password, pin)
    cars = detected.get("vehicles") or []
    if not cars or any(not car.get("vin") for car in cars):
        raise confirm.NoWrite(Error.INTEGRATION_UNAVAILABLE)
    from main import apply_setup_vehicles, logout_account

    operations.invalidate(store)
    with mate.record_transaction():
        logout_account()
        mate.set_setting("leapmotor_user", user)
        mate.set_secret("leapmotor_pass", password)
        capacity = args.get("battery_kwh", 65)
        reev = "1" if args.get("is_reev") else "0"
        mate.set_setting("battery_capacity_kwh", str(capacity))
        mate.set_setting("is_reev", reev)
        apply_setup_vehicles([dict(car, pin=pin, battery=capacity, is_reev=reev) for car in cars])
        mate.set_setting("setup_complete", "1")
    return {"configured": len(cars)}


def diagnostics(target):
    import diagnostics as native
    import main
    import update_check

    latest = mate.get_setting("update_latest", "")
    if not re.fullmatch(r"v?[0-9]+(?:\.[0-9]+){1,3}", latest):
        latest = None
    data = {"version": main.MATE_VERSION, "latest": latest,
            "update_available": bool(latest and update_check._ver_tuple(latest) > update_check._ver_tuple(main.MATE_VERSION)),
            "setup_complete": mate.is_setup_complete(), "account_configured": bool(mate.get_setting("leapmotor_user")),
            "certificate_configured": command_client.certs_present(), "web_password_configured": auth.enabled(),
            "research_enabled": research.research_enabled(), "consent": mate.get_setting("research_consent") == "1",
            "logs": {}}
    for service in ("poller", "web"):
        levels = Counter(re.findall(r"\b(?:WARNING|ERROR|CRITICAL)\b", native.read_log_tail(service) or ""))
        data["logs"][service] = dict(levels)
    if target:
        status = mate.get_latest_status() or {}
        data["signals"] = {k: status[k] for k in ("soc", "odometer_km", "speed_kmh", "battery_temp")
                           if isinstance(status.get(k), (int, float))}
    return data


def restart(store, action, args, blob, exchange):
    import main

    key = operations.begin(store, action, args.get("enabled"))
    try:
        if action == "restore":
            mate.restore_database(blob)
        elif action == "factory_reset":
            main.mark_factory_reset()
        else:
            demo.set_flag(args["enabled"])
    except Exception:
        operations.finish(store, key, "failed")
        return {"operation_id": key, "status": "failed", "restart": False}
    operations.invalidate(store)
    exchange.after_response = main._restart_container
    return {"operation_id": key, "status": "pending", "restart": True, "check_after_seconds": 5}


def effect(store, action, args, target):
    facts = [demo.is_demo(), mate.get_setting("leapmotor_user"), mate.is_setup_complete()]
    if target:
        facts.extend([target.binding, target.local_id, target.vin])
    if action == "restore":
        facts.append(operations.read_backup(store, args["name"]))
    elif action == "missed_charges":
        facts.append(mate.scan_missed_charges())
    elif action == "charger_locator_backfill":
        import charger_locator
        facts.append(mate.get_labelled_charges_missing_url(charger_locator._BACKFILL_LIMIT))
    elif action == "factory_reset":
        facts.append(sorted(v["vin"] for v in mate.get_vehicles()))
    return facts


def logbook(store, target, note=None, limit=200):
    # The native browser logbook is installation-wide. On a multi-car install
    # only expose notes with positive evidence of ownership.
    if note is not None:
        with mate.record_transaction() as db:
            mate.add_logbook_note(note)
            row = db.execute("SELECT id,ts,note FROM research_logbook WHERE id=last_insert_rowid()").fetchone()
            with store.connect() as policy:
                policy.execute("INSERT OR REPLACE INTO research_notes VALUES(?,?,?,?)",
                               (row["id"], target.public_id, row["ts"], hashlib.sha256(row["note"].encode()).hexdigest()))
    single = len(mate.get_vehicles()) == 1
    with store.connect() as db:
        links = {r["row_id"]: r for r in db.execute("SELECT * FROM research_notes")}
    entries = []
    for row in mate._get().execute("SELECT id,ts,note FROM research_logbook ORDER BY ts DESC,id DESC"):
        link = links.get(row["id"])
        if link is None:
            if not single:
                continue
        elif (link["vehicle_id"] != target.public_id or link["stamp"] != row["ts"]
              or link["digest"] != hashlib.sha256(row["note"].encode()).hexdigest()):
            continue
        entries.append({"ts": row["ts"], "note": row["note"]})
        if len(entries) >= limit:
            break
    return entries


def apply(store, action, args, target, facts, exchange, files):
    import main

    if action == "operation_status":
        return {"status": operations.status(store, args["operation_id"]), "operation_id": args["operation_id"]}
    if action == "diagnostics":
        data = diagnostics(target)
        if args.get("bundle"):
            import json
            files.append(("diagnostics.json", "application/json", json.dumps(data, indent=2).encode()))
        return {"diagnostics": data}
    if demo.is_demo() and action != "demo_mode":
        return {}
    if action in ("demo_mode", "factory_reset", "restore"):
        blob = None
        if action == "restore":
            blob = operations.read_backup(store, args["name"], content=True)
            if hashlib.sha256(blob).hexdigest() != facts[-1]:
                raise confirm.NoWrite(Error.CONFLICT)
        return restart(store, action, args, blob, exchange)
    if action == "account_link":
        return link(store, args)
    if action == "logout":
        main.logout_account()
        operations.invalidate(store)
    elif action == "set_pin":
        mate.set_operate_pin(args["pin"].strip(), target.vin)
        mate.mark_vehicle_configured(target.vin)
        command_client._session._reset()
    elif action == "set_web_password":
        if args["password"] is None:
            auth.clear_password()
        elif not auth.set_password(args["password"]):
            raise confirm.NoWrite(Error.INVALID_ARGUMENT)
    elif action == "backup":
        return {"backup": operations.backup(store)}
    elif action == "list_backups":
        return {"backups": operations.backups(store)}
    elif action == "missed_charges":
        return {"count": len(mate.scan_missed_charges(apply=True))}
    elif action == "charger_locator_backfill":
        import charger_locator
        return {"count": charger_locator.backfill_urls_now()}
    elif action == "research_consent":
        mate.set_setting("research_consent", "1" if args["accepted"] else "0")
    elif action == "research_logbook":
        return {"entries": logbook(store, target, args.get("note"))}
    elif action == "research_bundle":
        response = main._build_research_export(local_only=True, logbook=logbook(store, target, limit=1_000_000))
        if response.status_code != 200:
            raise confirm.NoWrite(Error.NOT_READY)
        files.append(("research.matebeta", "application/octet-stream", response.body))
    else:
        raise confirm.NoWrite(Error.INVALID_ARGUMENT)
    return {}
