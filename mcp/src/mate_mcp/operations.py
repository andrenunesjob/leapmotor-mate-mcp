"""The web process records boots. The native poller owns the reset marker."""
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from uuid import uuid4

import db_reader as mate
import demo

from .results import Error, ToolError

NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,180}\.db(?:\.gz)?"


def now():
    return datetime.now(timezone.utc).isoformat()


def boot(store):
    with store.connect() as db:
        db.execute("INSERT INTO boots(started_at,demo) VALUES(?,?)", (now(), demo.is_demo()))


def invalidate(store):
    with store.connect() as db:
        db.execute("DELETE FROM pending_confirmations")
        db.execute("DELETE FROM membership_refresh")
        db.execute("DELETE FROM rejected_proofs")


def begin(store, action, enabled=None):
    key = "op_" + uuid4().hex
    with store.connect() as db:
        db.execute("""INSERT INTO operations SELECT ?,?,coalesce(max(id),0),?,?,'pending' FROM boots""",
                   (key, action, now(), enabled))
    return key


def finish(store, key, status):
    with store.connect() as db:
        db.execute("UPDATE operations SET status=? WHERE id=? AND status='pending'", (status, key))


def status(store, key):
    with store.connect() as db:
        row = db.execute("SELECT * FROM operations WHERE id=?", (key,)).fetchone()
        if not row:
            raise ToolError(Error.NOT_FOUND)
        if row["status"] != "pending":
            return row["status"]
        newer = db.execute("SELECT demo FROM boots WHERE id>? ORDER BY id LIMIT 1", (row["boot"],)).fetchone()
    if not newer or row["action"] == "factory_reset" and mate.get_setting("factory_reset_pending", "0") != "0":
        return "pending"
    result = "failed" if row["action"] == "demo_mode" and newer["demo"] != row["requested_demo"] else "complete"
    finish(store, key, result)
    return result


def directory(store):
    path = store.path.parent / "backups"
    if path.is_symlink():
        raise ToolError(Error.NOT_READY)
    return path


def backups(store):
    folder = directory(store)
    if not folder.exists():
        return []
    entries = []
    for path in folder.iterdir():
        if not re.fullmatch(NAME, path.name):
            continue
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            entries.append(dict(name=path.name, size=info.st_size,
                                time=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()))
    return sorted(entries, key=lambda row: (row["time"], row["name"]), reverse=True)


def backup(store):
    folder = directory(store)
    folder.mkdir(mode=0o700, exist_ok=True)
    name = datetime.now(timezone.utc).strftime("mate-%Y%m%dT%H%M%S-%f.db.gz")
    with TemporaryDirectory(dir=folder) as temp:
        snapshot = str(Path(temp) / "snapshot")
        mate._db_snapshot(snapshot)
        staged = Path(temp) / name
        with staged.open("xb") as out:
            os.fchmod(out.fileno(), 0o600)
            for chunk in mate.gzip_db_stream(snapshot):
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(staged, folder / name)
    rows = backups(store)
    for old in rows[10:]:
        (folder / old["name"]).unlink()
    return next(row for row in rows if row["name"] == name)


def read_backup(store, name, *, content=False):
    if not re.fullmatch(NAME, name):
        raise ToolError(Error.INVALID_ARGUMENT)
    try:
        path = directory(store) / name
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if info.st_nlink != 1 or not stat.S_ISREG(info.st_mode):
                raise ToolError(Error.INVALID_ARGUMENT)
            if content:
                return stream.read()
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        raise ToolError(Error.NOT_FOUND) from None
