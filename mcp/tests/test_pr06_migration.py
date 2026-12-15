import shutil
import sqlite3

import pytest

from mate_mcp.store import Store, _MIGRATIONS, migrate


def test_upgrade_preserves_foundation_and_rolls_back_partial_script(tmp_path):
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    for name in ('01_policy.sql', '02_membership.sql'):
        shutil.copy(_MIGRATIONS / name, scripts)
    path = tmp_path / 'mcp.db'
    migrate(path, scripts)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO tokens VALUES ('id', x'01', 'agent', 'read', 1, NULL, 0, NULL)")
        db.execute("INSERT INTO audit (at, summary, outcome, source_ip) VALUES (1, 'failure', 'unauthorized', '::1')")
        db.execute("INSERT INTO audit (at, summary, outcome, operation) VALUES (2, 'old', 'done', 'list_vehicles')")
    script = _MIGRATIONS / '06_confirmation.sql'
    assert script.exists()
    (scripts / script.name).write_text(script.read_text() + '\nINSERT INTO missing VALUES (1);')
    with pytest.raises(sqlite3.OperationalError, match='missing'):
        migrate(path, scripts)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT max(version) FROM schema_migrations').fetchone() == (2,)
        assert 'event' not in {row[1] for row in db.execute('PRAGMA table_info(audit)')}
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='pending_confirmations'").fetchone()
    Store(tmp_path)
    with Store(tmp_path).connect() as db:
        assert tuple(db.execute('SELECT id, digest FROM tokens').fetchone()) == ('id', b'\x01')
        assert list(map(tuple, db.execute('SELECT summary, source_ip, event FROM audit ORDER BY id'))) == [
            ('failure', '::1', 'operation'), ('old', None, 'operation')]
        assert db.execute('SELECT count(*) FROM pending_confirmations').fetchone()[0] == 0


def test_clean_install_rejects_unknown_events(tmp_path):
    with Store(tmp_path).connect() as db:
        assert db.execute('SELECT name FROM schema_migrations WHERE version=6').fetchone()[0] == '06_confirmation.sql'
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO audit (at, event, summary, outcome) VALUES (1, 'text', 'x', 'done')")
