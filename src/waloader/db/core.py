"""SQLite lifecycle with explicit transactions and ordered migrations."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from filelock import FileLock


class DatabaseError(RuntimeError):
    """Raised for migration and persistence contract failures."""


@dataclass(frozen=True, slots=True)
class MigrationStatus:
    applied: tuple[str, ...]
    pending: tuple[str, ...]


class Database:
    """Connection factory and migration manager for one SQLite database."""

    def __init__(self, path: Path, *, busy_timeout_ms: int = 5000) -> None:
        self.path = path
        self.busy_timeout_ms = busy_timeout_ms
        self._maintenance_lock = FileLock(path.parent / "maintenance.lock")

    def connect(self) -> sqlite3.Connection:
        """Open one configured SQLite connection."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            self.path,
            timeout=self.busy_timeout_ms / 1000,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        return connection

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """Commit a unit of work or roll it back on any exception."""
        with self.maintenance():
            connection = self.connect()
            try:
                connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.close()

    @contextmanager
    def maintenance(self) -> Iterator[None]:
        """Block WALoader state mutations across processes for maintenance."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._maintenance_lock:
            yield

    @staticmethod
    def _migration_scripts() -> tuple[tuple[str, str], ...]:
        root = files("waloader.db").joinpath("migrations")
        scripts: list[tuple[str, str]] = []
        for item in root.iterdir():
            if item.name.endswith(".sql"):
                scripts.append((item.name, item.read_text(encoding="utf-8")))
        return tuple(sorted(scripts))

    @classmethod
    def available_migrations(cls) -> tuple[str, ...]:
        """Return migrations supported by this WALoader build."""
        return tuple(name for name, _script in cls._migration_scripts())

    def migration_status(self) -> MigrationStatus:
        """Return applied and pending migration filenames."""
        scripts = tuple(name for name, _ in self._migration_scripts())
        with self.connect() as connection:
            exists = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'schema_migrations'
                """
            ).fetchone()
            if exists is None:
                applied: tuple[str, ...] = ()
            else:
                applied = tuple(
                    row["name"]
                    for row in connection.execute(
                        "SELECT name FROM schema_migrations ORDER BY name"
                    )
                )
        return MigrationStatus(
            applied=applied,
            pending=tuple(name for name in scripts if name not in applied),
        )

    def migrate(self) -> MigrationStatus:
        """Apply every pending migration exactly once."""
        scripts = self._migration_scripts()
        with self.maintenance(), self.connect() as connection:
            connection.execute(
                """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        name TEXT PRIMARY KEY,
                        applied_at TEXT NOT NULL
                    )
                    """
            )
            applied = {
                row["name"]
                for row in connection.execute("SELECT name FROM schema_migrations")
            }
            for name, script in scripts:
                if name in applied:
                    continue
                quoted_name = name.replace("'", "''")
                transaction_script = (
                    "BEGIN IMMEDIATE;\n"
                    f"{script}\n"
                    "INSERT INTO schema_migrations(name, applied_at) "
                    f"VALUES ('{quoted_name}', "
                    "strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));\n"
                    "COMMIT;\n"
                )
                try:
                    connection.executescript(transaction_script)
                except sqlite3.Error as exc:
                    if connection.in_transaction:
                        connection.rollback()
                    raise DatabaseError(f"migration {name} failed: {exc}") from exc
        return self.migration_status()

    @staticmethod
    def touch_state(connection: sqlite3.Connection) -> int:
        """Increment and return the stable mutable-state generation."""
        connection.execute(
            "UPDATE state_meta SET value = value + 1 WHERE key = 'generation'"
        )
        row = connection.execute(
            "SELECT value FROM state_meta WHERE key = 'generation'"
        ).fetchone()
        if row is None:
            raise DatabaseError("state generation row is missing")
        return int(row["value"])

    def integrity_check(self) -> str:
        """Return SQLite's integrity result."""
        with self.connect() as connection:
            row = connection.execute("PRAGMA integrity_check").fetchone()
        if row is None:
            raise DatabaseError("SQLite returned no integrity result")
        return str(row[0])
