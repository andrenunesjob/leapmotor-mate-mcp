import base64
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest


def test_token_cli_rotates_revokes_and_never_lists_secrets(tmp_path):
    from mate_mcp.store import Store
    from mate_mcp.tokens import authenticate

    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "MATE_MCP_DIR": str(tmp_path), "PYTHONPATH": str(root / "src")}

    def cli(*args):
        return subprocess.check_output([sys.executable, "-m", "mate_mcp.tokens", *args], env=env, text=True).strip()

    first = cli("create", "--agent", "fixture", "--scopes", "read,edit", "--elicitation-only",
                "--expires-at", "2099-01-01T00:00:00Z")
    assert len(base64.urlsafe_b64decode(first + "=")) == 32
    store = Store(tmp_path)
    principal = authenticate(store, first)
    assert principal.agent == "fixture" and principal.scopes == {"read", "edit"} and principal.elicitation_only
    listing = cli("list")
    assert first not in listing and json.loads(listing)[0]["id"] == principal.id
    second = cli("rotate", principal.id)
    assert second != first and authenticate(store, first) is None
    assert authenticate(store, second).id == principal.id
    cli("revoke", principal.id)
    assert authenticate(store, second) is None
    assert first.encode() not in store.path.read_bytes() and second.encode() not in store.path.read_bytes()


def test_expiry_is_checked_at_authentication(tmp_path):
    from mate_mcp.store import Store
    from mate_mcp.tokens import authenticate, create_token

    store = Store(tmp_path)
    _, secret = create_token(store, "fixture", {"read"}, expires_at=100)
    assert authenticate(store, secret, now=99) is not None
    assert authenticate(store, secret, now=100) is None


def test_migration_is_ordered_atomic_and_repeatable(tmp_path):
    from mate_mcp.store import migrate

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "01_first.sql").write_text("CREATE TABLE fixture (value INTEGER);")
    (scripts / "02_second.sql").write_text("INSERT INTO fixture VALUES (7); INSERT INTO missing VALUES (8);")
    path = tmp_path / "mcp.db"
    with pytest.raises(sqlite3.OperationalError):
        migrate(path, scripts)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT version FROM schema_migrations").fetchall() == [(1,)]
        assert db.execute("SELECT * FROM fixture").fetchall() == []
    (scripts / "02_second.sql").write_text("INSERT INTO fixture VALUES (7);")
    migrate(path, scripts)
    migrate(path, scripts)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM fixture").fetchall() == [(7,)]


def test_audit_records_safe_metadata_in_mcp_storage_only(tmp_path):
    from mate_mcp.audit import audit_auth_failure, audit_operation
    from mate_mcp.results import Outcome
    from mate_mcp.store import Store
    from mate_mcp.tokens import authenticate, create_token

    mate_path = tmp_path / "mate.db"
    mate_path.write_bytes(b"not touched")
    store = Store(tmp_path / "mcp")
    _, secret = create_token(store, "fixture", {"read"})
    audit_auth_failure(store, "127.0.0.1")
    audit_operation(store, authenticate(store, secret), "list_vehicles", Outcome.DONE, mate_log_id=7)
    with store.connect() as db:
        rows = db.execute("SELECT agent, source_ip, operation, summary, outcome, mate_log_id FROM audit ORDER BY id").fetchall()
    assert [tuple(row) for row in rows] == [
        (None, "127.0.0.1", None, "bearer authentication failed", "unauthorized", None),
        ("fixture", None, "list_vehicles", "list_vehicles", "done", 7),
    ]
    assert mate_path.read_bytes() == b"not touched"
