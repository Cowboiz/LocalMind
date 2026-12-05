"""SQLite connections and numbered schema migrations."""

import sqlite3
from contextlib import closing
from pathlib import Path

MIGRATIONS = Path(__file__).with_name("migrations")


def connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        # Keep executescript inside the transaction that owns the migration version.
        connection.autocommit = True
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
        current = connection.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] or 0
        for migration in sorted(MIGRATIONS.glob("[0-9]*_*.sql")):
            version = int(migration.name.split("_", 1)[0])
            if version > current:
                connection.executescript(migration.read_text(encoding="utf-8"))
                connection.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
                current = version
        connection.execute("COMMIT")
