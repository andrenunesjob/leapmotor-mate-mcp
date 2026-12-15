import re
from dataclasses import dataclass
from datetime import datetime, timezone

import db_reader
import demo

from .membership import replace_members
from .native_proof import Proof, current_proof
from .results import Error, ToolError
from .store import Store


_DEMO = "demo"
_ID = re.compile(r"v_[a-f0-9]{32}\Z")
_MODEL = re.compile(r"[A-Z][A-Z0-9-]{0,7}\Z")


@dataclass(frozen=True)
class Target:
    binding: str
    public_id: str
    local_id: int
    vin: str
    verified_at: str


class Vehicles:
    def __init__(self, store: Store):
        self.store = store

    def _proof(self, expected: Proof | None = None):
        proof = current_proof()
        with self.store.connect() as db:
            denied = db.execute("SELECT 1 FROM rejected_proofs WHERE binding=? AND proof_id=?",
                                (proof.binding, proof.proof_id)).fetchone()
        if denied or (expected is not None and proof != expected):
            raise ToolError(Error.NOT_READY)
        return proof

    def _members(self, binding):
        with self.store.connect() as db:
            rows = db.execute("""
                SELECT refresh.verified_at, ids.vin, ids.public_id FROM membership_refresh AS refresh
                LEFT JOIN vehicle_membership AS members ON members.binding = refresh.binding
                LEFT JOIN vehicle_ids AS ids ON ids.binding = members.binding AND ids.vin = members.vin
                WHERE refresh.binding = ?
            """, (binding,)).fetchall()
        if not rows:
            raise ToolError(Error.NOT_READY)
        return rows[0]["verified_at"], {row["vin"]: row["public_id"] for row in rows if row["vin"] is not None}

    def list(self):
        if demo.is_demo():
            local = db_reader.get_vehicles()
            replace_members(self.store, _DEMO, (row["vin"] for row in local), datetime.now(timezone.utc).isoformat())
            binding, source, check = _DEMO, "demo", lambda: None
        else:
            with self.store.connect() as db:
                reset = db.execute("SELECT 1 FROM operations WHERE action='factory_reset' AND status!='failed' LIMIT 1").fetchone()
            if reset and not db_reader.is_setup_complete():
                return [], "cache"
            proof = self._proof()
            binding, source, check = proof.binding, "cache", lambda: self._proof(proof)
            local = db_reader.get_vehicles()
        verified, ids = self._members(binding)
        rows = []
        for row in local:
            if row["vin"] in ids:
                model = (row["car_type"] or "").upper()
                rows.append({"vehicle_id": ids[row["vin"]], "model": model if _MODEL.fullmatch(model) else None,
                             "membership_verified_at": verified})
        check()
        return rows, source

    def _target(self, binding, vehicle_id):
        if not isinstance(vehicle_id, str) or not _ID.fullmatch(vehicle_id):
            raise ToolError(Error.INVALID_ARGUMENT)
        verified, ids = self._members(binding)
        for row in db_reader.get_vehicles():
            if ids.get(row["vin"]) == vehicle_id:
                return Target(binding, vehicle_id, row["id"], row["vin"], verified)
        raise ToolError(Error.NOT_FOUND)

    @staticmethod
    def _current_row(target):
        if not any(row["id"] == target.local_id and row["vin"] == target.vin for row in db_reader.get_vehicles()):
            raise ToolError(Error.NOT_FOUND)

    def with_local(self, vehicle_id, read):
        proof = None if demo.is_demo() else self._proof()
        binding = proof.binding if proof else _DEMO
        target = self._target(binding, vehicle_id)
        if proof:
            self._proof(proof)
        with db_reader.vehicle_scope(target.local_id):
            self._current_row(target)
            result = read(target)
            self._current_row(target)
            confirmed = self._target(binding, vehicle_id)
            if (confirmed.local_id, confirmed.vin) != (target.local_id, target.vin):
                raise ToolError(Error.NOT_FOUND)
            if proof:
                self._proof(proof)
            return result
