"""Read the exact native session proof without invoking the normal login path."""
import base64
import hashlib
import json
import math
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import api_v2_bridge as bridge
import crypto
import db_reader
from cryptography.fernet import Fernet, InvalidToken

from .membership import account_binding
from .results import Error, ToolError


@dataclass(frozen=True)
class Proof:
    binding: str
    generation: str
    proof_id: str
    expires_at: float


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
        binding = account_binding(user_hash, user_id)
        return Proof(binding, hashlib.sha256(raw.encode()).hexdigest(),
                     hashlib.sha256(saved["token"].encode()).hexdigest(), expiry)
    except (OSError, sqlite3.Error, InvalidToken, KeyError, TypeError, ValueError, OverflowError):
        raise ToolError(Error.NOT_READY) from None
