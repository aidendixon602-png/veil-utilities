from contextlib import closing
import sqlite3

import pytest

from scripts.backup_database import snapshot


def test_backup_and_restore_active_wal_database(tmp_path):
    source, backup, restored = [tmp_path / name for name in ('live.db', 'backup.db', 'restored.db')]
    with closing(sqlite3.connect(source)) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('CREATE TABLE test (value TEXT)')
        conn.execute("INSERT INTO test VALUES ('saved')")
        conn.commit()
        snapshot(source, backup)
        conn.execute("INSERT INTO test VALUES ('after backup')")
        conn.commit()
        snapshot(backup, restored)
    with closing(sqlite3.connect(restored)) as conn:
        assert conn.execute('SELECT value FROM test').fetchall() == [('saved',)]
        assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert backup.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        snapshot(source, backup)
    with pytest.raises(FileExistsError):
        snapshot(source, source)
