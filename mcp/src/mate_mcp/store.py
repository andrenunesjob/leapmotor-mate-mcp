import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path


_MIGRATIONS = Path(__file__).with_name("migrations")
_SCRIPT = re.compile(r"([0-9]+)_[a-z0-9_]+\.sql\Z")


def _statements(sql):
    start = 0
    for end, char in enumerate(sql, 1):
        if char == ";" and sqlite3.complete_statement(sql[start:end]):
            yield sql[start:end]
            start = end
    if any(line.strip() and not line.lstrip().startswith("--") for line in sql[start:].splitlines()):
        raise ValueError("incomplete migration statement")


@contextmanager
def _connect(path):
    db = sqlite3.connect(path, timeout=2)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            yield db
    finally:
        db.close()


def migrate(path: Path, directory: Path = _MIGRATIONS) -> None:
    scripts = []
    for script in directory.glob("*.sql"):
        match = _SCRIPT.fullmatch(script.name)
        if match is None:
            raise ValueError("invalid migration filename")
        scripts.append((int(match[1]), script))
    scripts.sort()
    versions = [v for v, _ in scripts]
    if not versions or versions[0] < 1 or len(versions) != len(set(versions)):
        raise ValueError("invalid migration versions")
    with _connect(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        applied = [tuple(row) for row in db.execute("SELECT version, name FROM schema_migrations ORDER BY version")]
        if applied != [(version, script.name) for version, script in scripts[:len(applied)]]:
            raise ValueError("incompatible migration history")
    for version, script in scripts[len(applied):]:
        with _connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM schema_migrations WHERE version = ?", (version,)).fetchone():
                continue
            for statement in _statements(script.read_text(encoding="utf-8")):
                db.execute(statement)
            db.execute("INSERT INTO schema_migrations VALUES (?, ?)", (version, script.name))


class Store:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / "mcp.db"
        self.path.touch(mode=0o600, exist_ok=True)
        migrate(self.path)

    def connect(self):
        return _connect(self.path)
