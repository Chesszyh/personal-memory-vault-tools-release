"""Consistent backups for existing SQLite files before schema upgrades."""
from contextlib import closing
from datetime import datetime, UTC
from pathlib import Path
import sqlite3


def backup_before_upgrade(database, path, version):
    if database.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
        raise sqlite3.DatabaseError('database integrity check failed before migration')
    if database.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise sqlite3.DatabaseError('database foreign key check failed before migration')
    stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')
    backup = Path(path).with_name(f'{Path(path).name}.v{version}-{stamp}.backup')
    with closing(sqlite3.connect(backup)) as target:
        database.backup(target)
    backup.chmod(0o600)
    return backup
