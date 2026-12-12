"""Publish complete native account lists. No SDK, browser or provider dependencies."""
import hashlib
import uuid
from datetime import timezone

from .config import state_dir
from .store import Store


def account_binding(username_hash, user_id):
    return hashlib.sha256(f"{username_hash}\n{user_id}".encode()).hexdigest()


def replace_members(store, binding, vins, verified_at):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute("""
            INSERT INTO membership_refresh VALUES (?, ?) ON CONFLICT(binding)
            DO UPDATE SET verified_at = excluded.verified_at
            WHERE excluded.verified_at > membership_refresh.verified_at
        """, (binding, verified_at))
        if not changed.rowcount:
            return
        db.execute("DELETE FROM vehicle_membership WHERE binding = ?", (binding,))
        for vin in sorted(set(vins)):
            db.execute("INSERT OR IGNORE INTO vehicle_ids VALUES (?, ?, ?)", (binding, vin, "v_" + uuid.uuid4().hex))
            db.execute("INSERT INTO vehicle_membership VALUES (?, ?)", (binding, vin))


def observe_list(username, user_id, data, observed_at):
    if (not isinstance(username, str) or not username.strip() or type(user_id) not in (str, int)
            or not str(user_id).strip() or not isinstance(data, dict)):
        return
    vins = set()
    for bucket in ("bindcars", "sharedcars"):
        rows = data.get(bucket)
        if not isinstance(rows, list):
            return
        for row in rows:
            vin = row.get("vin") if isinstance(row, dict) else None
            if not isinstance(vin, str) or not vin or vin != vin.strip():
                return
            vins.add(vin)
    binding = account_binding(hashlib.sha256(username.encode()).hexdigest(), user_id)
    replace_members(Store(state_dir()), binding, vins, observed_at.astimezone(timezone.utc).isoformat(timespec='microseconds'))


def register_observer():
    """Called only by fork entry points, after Mate configures its runtime."""
    import api_v2_bridge
    api_v2_bridge.vehicle_list_observer = observe_list
