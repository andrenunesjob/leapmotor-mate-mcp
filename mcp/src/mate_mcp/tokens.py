import argparse
from contextlib import nullcontext
import hashlib
import json
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime

from .catalog import SCOPES
from .config import state_dir
from .store import Store


_AGENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_BEARER = re.compile(r"[A-Za-z0-9_-]{43}\Z")


@dataclass(frozen=True)
class Principal:
    id: str
    agent: str
    scopes: frozenset[str]
    elicitation_only: bool
    expires_at: int | None = None


def token_digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("ascii")).digest()


def authenticate(store: Store, secret: str, *, now: float | None = None) -> Principal | None:
    if not _BEARER.fullmatch(secret):
        return None
    return authenticate_digest(store, token_digest(secret), now=now)


def authenticate_digest(store: Store, digest: bytes, *, db=None, now: float | None = None) -> Principal | None:
    now = time.time() if now is None else now
    with (store.connect() if db is None else nullcontext(db)) as db:
        row = db.execute("""
            SELECT id, agent, scopes, elicitation_only, expires_at FROM tokens
            WHERE digest = ? AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > ?)
        """, (digest, now)).fetchone()
    if row is None:
        return None
    return Principal(row["id"], row["agent"], frozenset(row["scopes"].split(",")), bool(row["elicitation_only"]),
                     row["expires_at"])


def create_token(store: Store, agent: str, scopes: set[str], *, expires_at: int | None = None,
                 elicitation_only: bool = False) -> tuple[str, str]:
    if not _AGENT_NAME.fullmatch(agent):
        raise ValueError("agent must be a non-private label using letters, numbers, period, underscore or hyphen")
    if not scopes or not scopes <= SCOPES:
        raise ValueError("invalid scopes")
    token_id, secret = uuid.uuid4().hex, secrets.token_urlsafe(32)
    with store.connect() as db:
        db.execute("""
            INSERT INTO tokens (id, digest, agent, scopes, created_at, expires_at, elicitation_only)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (token_id, token_digest(secret), agent, ",".join(sorted(scopes)), int(time.time()),
              expires_at, int(elicitation_only)))
    return token_id, secret


def rotate_token(store: Store, token_id: str) -> str:
    secret = secrets.token_urlsafe(32)
    with store.connect() as db:
        result = db.execute("""
            UPDATE tokens SET digest = ? WHERE id = ? AND revoked_at IS NULL
                AND (expires_at IS NULL OR expires_at > ?)
        """, (token_digest(secret), token_id, time.time()))
        if result.rowcount != 1:
            raise ValueError("no active token with that ID")
    return secret


def revoke_token(store: Store, token_id: str) -> None:
    with store.connect() as db:
        result = db.execute("UPDATE tokens SET revoked_at = coalesce(revoked_at, ?) WHERE id = ?",
                            (int(time.time()), token_id))
        if result.rowcount != 1:
            raise ValueError("no token with that ID")


def list_tokens(store: Store) -> list[dict]:
    with store.connect() as db:
        return [dict(row) for row in db.execute("""
            SELECT id, agent, scopes, created_at, expires_at, elicitation_only, revoked_at
            FROM tokens ORDER BY created_at, id
        """)]


def _expiry(value: str) -> int:
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            raise ValueError
        expiry = int(parsed.timestamp())
        if expiry <= time.time():
            raise ValueError
        return expiry
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError("expiry must be a future ISO 8601 timestamp with timezone") from None


def main():
    parser = argparse.ArgumentParser(description="Manage MCP bearer tokens in MATE_MCP_DIR")
    subs = parser.add_subparsers(dest="action", required=True)
    create = subs.add_parser("create")
    create.add_argument("--agent", required=True, help="stable non-private audit label")
    create.add_argument("--scopes", required=True, help="comma-separated scopes")
    create.add_argument("--expires-at", type=_expiry)
    create.add_argument("--elicitation-only", action="store_true")
    subs.add_parser("list")
    for action in ("rotate", "revoke"):
        subs.add_parser(action).add_argument("id")
    args = parser.parse_args()
    store = Store(state_dir())
    try:
        if args.action == "create":
            _, secret = create_token(store, args.agent, set(args.scopes.split(",")),
                                     expires_at=args.expires_at, elicitation_only=args.elicitation_only)
            print(secret)
        elif args.action == "rotate":
            print(rotate_token(store, args.id))
        elif args.action == "revoke":
            revoke_token(store, args.id)
        else:
            print(json.dumps(list_tokens(store)))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
