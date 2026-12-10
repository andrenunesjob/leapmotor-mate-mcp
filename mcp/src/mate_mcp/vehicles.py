import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import command_client
import db_reader
import demo
from api_v2_bridge import LeapmotorApiError

from .native_proof import Proof, ProofRejected, ReadOnlyBridge, current_proof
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

    def _replace(self, binding, vins, *, check=lambda: None):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            check()
            db.execute("""
                INSERT INTO membership_refresh VALUES (?, ?) ON CONFLICT(binding)
                DO UPDATE SET verified_at = excluded.verified_at
            """, (binding, datetime.now(timezone.utc).isoformat()))
            db.execute("DELETE FROM vehicle_membership WHERE binding = ?", (binding,))
            for vin in sorted(vins):
                db.execute("INSERT OR IGNORE INTO vehicle_ids VALUES (?, ?, ?)", (binding, vin, "v_" + uuid.uuid4().hex))
                db.execute("INSERT INTO vehicle_membership VALUES (?, ?)", (binding, vin))

    def _refresh(self, proof, *, target: Target | None = None):
        recheck = lambda: self._proof(proof)

        def reject():
            with self.store.connect() as db:
                db.execute("INSERT OR IGNORE INTO rejected_proofs VALUES (?, ?)", (proof.binding, proof.proof_id))

        def membership():
            nonlocal reader
            recheck()
            reader = ReadOnlyBridge(proof, recheck, reject)
            vins = reader.membership()
            # Recheck native binding before opening the MCP write transaction and avoid
            # opening a second MCP connection once that transaction owns the lock.
            recheck()
            self._replace(proof.binding, vins, check=lambda: self._check_generation(proof))
            return vins

        def read(vin):
            self._current_row(target)
            return reader.get_climate_schedule(vin)

        reader = None
        try:
            if target is None:
                # No VIN is ever selected in the membership-only case. Share the same
                # lock as strict reads so an older response cannot replace a newer list.
                command_client._session.read_verified_vin(None, verify_membership=membership, read=lambda _: None)
                recheck()
                return None
            self._current_row(target)
            found, schedule = command_client._session.read_verified_vin(
                target.vin, verify_membership=membership, read=read)
            recheck()
            if not found:
                raise ToolError(Error.NOT_FOUND)
            self._current_row(target)
            if not isinstance(schedule, list) or not all(isinstance(item, dict) for item in schedule):
                raise ValueError
            return schedule
        except ProofRejected:
            raise ToolError(Error.NOT_READY) from None
        except (OSError, LeapmotorApiError, ValueError, KeyError, TypeError):
            recheck()
            raise ToolError(Error.INTEGRATION_UNAVAILABLE) from None

    @staticmethod
    def _check_generation(expected):
        if current_proof() != expected:
            raise ToolError(Error.NOT_READY)

    def _members(self, binding):
        with self.store.connect() as db:
            verified = db.execute("SELECT verified_at FROM membership_refresh WHERE binding = ?", (binding,)).fetchone()
            if verified is None:
                raise ToolError(Error.NOT_READY)
            rows = db.execute("""
                SELECT vehicle_ids.vin, public_id FROM vehicle_membership
                JOIN vehicle_ids USING (binding, vin) WHERE binding = ?
            """, (binding,)).fetchall()
        return verified[0], {row["vin"]: row["public_id"] for row in rows}

    def list(self):
        local = db_reader.get_vehicles()
        if demo.is_demo():
            self._replace(_DEMO, (row["vin"] for row in local))
            binding, source, check = _DEMO, "demo", lambda: None
        else:
            proof = self._proof()
            binding, source, check = proof.binding, "cache", lambda: self._proof(proof)
            if proof.expires_at > time.time():
                try:
                    self._refresh(proof)
                except ToolError as error:
                    if error.details["code"] != Error.INTEGRATION_UNAVAILABLE:
                        raise
                    # Preserve the last successful observation. A missing prior proof
                    # is not an authoritative empty list.
                else:
                    source = "cloud"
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

    def read_climate_schedule(self, vehicle_id):
        if demo.is_demo():
            raise ToolError(Error.INTEGRATION_UNAVAILABLE)
        proof = self._proof()
        if proof.expires_at <= time.time():
            raise ToolError(Error.INTEGRATION_UNAVAILABLE)
        return self._refresh(proof, target=self._target(proof.binding, vehicle_id))
