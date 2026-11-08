"""SQLite connection and schema migrations.

Every lab component opens the database through `connect()`, so all of them get
the same settings (WAL, busy timeout, foreign keys).
"""

import os
import sqlite3
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

DEFAULT_DB_PATH = "/data/fishbowl.db"
BUSY_TIMEOUT_MS = 5000


def db_path() -> str:
    """Database file path: $FISHBOWL_DB, or the shared data volume."""
    return os.environ.get("FISHBOWL_DB", DEFAULT_DB_PATH)


def connect(path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    """Open the lab database with the settings every component must use."""
    target = Path(path) if path is not None else Path(db_path())
    target.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None: autocommit; transactions are explicit (BEGIN IMMEDIATE).
    conn = sqlite3.connect(target, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _migration_files() -> list[tuple[int, str, str]]:
    """(version, name, sql) for every migrations/NNNN_*.sql file, in order."""
    found = []
    for entry in resources.files("lab.store.migrations").iterdir():
        if entry.name.endswith(".sql"):
            version = int(entry.name.split("_", 1)[0])
            found.append((version, entry.name, entry.read_text(encoding="utf-8")))
    found.sort()
    versions = [v for v, _, _ in found]
    if len(versions) != len(set(versions)):
        raise RuntimeError(f"duplicate migration versions: {versions}")
    return found


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Apply pending migrations. Safe to call from several processes at once.

    Returns the names of the migrations applied by this call.
    """
    applied_now = []
    conn.execute("BEGIN IMMEDIATE")  # one migrator at a time
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        done = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        for version, name, sql in _migration_files():
            if version in done:
                continue
            # Run the script statement by statement inside this transaction
            # (executescript would commit it).
            for statement in _split_sql(sql):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, datetime.now(UTC).isoformat()),
            )
            applied_now.append(name)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return applied_now


def _split_sql(script: str) -> list[str]:
    """Split a migration script into complete statements (trigger bodies included)."""
    statements, current = [], ""
    for line in script.splitlines(keepends=True):
        if line.strip().startswith("--") and not current.strip():
            continue
        current += line
        if sqlite3.complete_statement(current):
            statements.append(current.strip())
            current = ""
    if current.strip():
        raise ValueError(f"incomplete SQL statement in migration: {current.strip()[:80]}")
    return statements
