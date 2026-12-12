"""Read the exact native session proof without invoking the normal login path."""
import base64
import hashlib
import json
import math
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import api_v2_bridge as bridge
import crypto
import db_reader
from cryptography.fernet import Fernet, InvalidToken

from .results import Error, ToolError


_LIST = "/app/app-global-service/v1/vehicle/list"


@dataclass(frozen=True)
class Proof:
    binding: str
    generation: str
    proof_id: str
    expires_at: float
    saved: dict = field(repr=False, compare=False)


def current_proof() -> Proof:
    path = Path(db_reader.DB_PATH).resolve()
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            settings = dict(db.execute("SELECT key, value FROM settings WHERE key IN (?, ?, ?, ?)",
                                       ("setup_complete", "leapmotor_user", bridge.SESSION_KEY, "factory_reset_pending")))
        # An absent DB setting may use the install environment. An explicit empty setting is logout.
        username = settings.get("leapmotor_user", os.environ.get("LEAPMOTOR_USER", ""))
        raw = settings.get(bridge.SESSION_KEY)
        if settings.get("setup_complete") != "1" or settings.get("factory_reset_pending") == "1" or not username:
            raise ValueError
        if not crypto.is_encrypted(raw):
            raise ValueError
        env_key = os.environ.get("MATE_SECRET_KEY")
        key = crypto._derive_key(env_key) if env_key else (path.parent / "secret.key").read_bytes().strip()
        saved = json.loads(Fernet(key).decrypt(raw.removeprefix("enc:v1:").encode()))
        user_hash = hashlib.sha256(username.encode()).hexdigest()
        expiry = saved["expires_at"]
        user_id = saved["user_id"]
        if (saved["username_hash"] != user_hash or type(user_id) not in (int, str) or not str(user_id)
                or type(expiry) not in (int, float) or not math.isfinite(expiry) or expiry <= 0):
            raise ValueError
        for key_name in ("token", "device_id", "key", "cert", "private_key"):
            if not isinstance(saved[key_name], str) or not saved[key_name]:
                raise ValueError
        if len(base64.b64decode(saved["key"], validate=True)) != 32:
            raise ValueError
        binding = hashlib.sha256(f"{user_hash}\n{user_id}".encode()).hexdigest()
        return Proof(binding, hashlib.sha256(raw.encode()).hexdigest(),
                     hashlib.sha256(saved["token"].encode()).hexdigest(), expiry, saved)
    except (OSError, sqlite3.Error, InvalidToken, KeyError, TypeError, ValueError, OverflowError):
        raise ToolError(Error.NOT_READY) from None


_READS = frozenset({
    _LIST, bridge.GET_APPOINTMENT_PATH,
    "/app/app-global-service/v1/vehicle/getCarRoute",
    "/app/app-signal-service/signal/info/query",
    "/carownerservice/oversea/vehicle/v1/carpicture/key",
})


class ProofRejected(Exception):
    pass


class ReadOnlyBridge(bridge.NewAPIClient):
    def __init__(self, proof: Proof, recheck, reject):
        # NewAPIClient.__init__ may persist a device ID. Only initialize the wire fields
        # _apply_session/read need; never create a native client or load a password.
        self.language = "en-US"
        self._routes = {}
        self._recheck = recheck
        self._reject = reject
        self._transport = bridge.UrllibTransport(
            Path(bridge.__file__).with_name("leapmotor-appsubca-public.pem"), bridge.ALLOWED_HOSTS)
        self._apply_session(proof.saved)

    def login(self):
        raise ToolError(Error.INTEGRATION_UNAVAILABLE)

    def _audit(self, *args):
        return None

    def _invalidate_session(self, rejected_token):
        self._reject()
        raise ProofRejected

    def read(self, path, body, *, origin=bridge.CENTER_ORIGIN, method="POST", form=False, cartype="B10"):
        if path not in _READS and not (path.startswith(bridge.OLD_STATUS_PATH) and bridge._read_allowed(path)):
            raise ToolError(Error.INTEGRATION_UNAVAILABLE)
        if self._recheck().expires_at <= time.time():
            raise ToolError(Error.INTEGRATION_UNAVAILABLE)
        return self._wire(origin, path, body, method=method, form=form, cartype=cartype)[0]

    def membership(self) -> frozenset[str]:
        data = self.read(_LIST, {}, origin=bridge.GLOBAL_ORIGIN, method="GET").get("data")
        if not isinstance(data, dict):
            raise ValueError("membership unavailable")
        vehicles = {}
        for name in ("bindcars", "sharedcars"):
            rows = data.get(name)
            if not isinstance(rows, list):
                raise ValueError("membership incomplete")
            for row in rows:
                vin = row.get("vin") if isinstance(row, dict) else None
                if not isinstance(vin, str) or not vin or vin != vin.strip():
                    raise ValueError("membership incomplete")
                model = row.get("carType") or ""
                vehicles[vin] = bridge.Vehicle(vin, model if isinstance(model, str) else "", name == "sharedcars")
        self._members = vehicles
        return frozenset(vehicles)

    def live_readings(self, vin):
        # The full native status method refreshes and persists command rights.
        # Only the telemetry request is needed for the Vehicle page.
        vehicle = self._members[vin]
        data, _ = self._live_readings(vehicle, self.route(vin))
        return data

    def picture_package(self, vin):
        # The normal download path calls login(). Keep the same binary request and
        # key validation, but use the verified session without attempting a login.
        meta = self.get_car_picture(self._members[vin])
        key = (meta.get("data") or {}).get("key")
        if not isinstance(key, str) or not key or len(key) > 4096:
            raise ValueError("invalid picture key")
        if self._recheck().expires_at <= time.time():
            raise ToolError(Error.INTEGRATION_UNAVAILABLE)
        _, response = self._wire(self._picture_origin, "/carownerservice/oversea/vehicle/v1/carpicture/package",
                                 {"key": key}, form=True, binary=True)
        return response.body
