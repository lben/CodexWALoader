"""Core repositories with explicit transaction ownership."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any, cast

from waloader.db.core import Database
from waloader.domain import (
    AppRecord,
    DesiredState,
    Role,
    RuntimeState,
    UserRecord,
)


class FirstAdminExistsError(RuntimeError):
    """Raised when the one-time bootstrap has already been consumed."""


def _datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _user(row: sqlite3.Row) -> UserRecord:
    created = _datetime(row["created_at"])
    updated = _datetime(row["updated_at"])
    assert created is not None
    assert updated is not None
    return UserRecord(
        id=int(row["id"]),
        username=str(row["username"]),
        email=str(row["email"]),
        role=Role(str(row["role"])),
        active=bool(row["active"]),
        created_at=created,
        updated_at=updated,
    )


def _app(row: sqlite3.Row) -> AppRecord:
    created = _datetime(row["created_at"])
    updated = _datetime(row["updated_at"])
    assert created is not None
    assert updated is not None
    return AppRecord(
        id=int(row["id"]),
        owner_id=int(row["owner_id"]),
        name=str(row["name"]),
        slug=str(row["slug"]),
        description=str(row["description"]),
        authentication_required=bool(row["authentication_required"]),
        current_version=(
            int(row["current_version"]) if row["current_version"] is not None else None
        ),
        desired_state=DesiredState(str(row["desired_state"])),
        observed_state=RuntimeState(str(row["observed_state"])),
        allocated_port=(
            int(row["allocated_port"]) if row["allocated_port"] is not None else None
        ),
        deleted_at=_datetime(row["deleted_at"]),
        hard_delete_after=_datetime(row["hard_delete_after"]),
        created_at=created,
        updated_at=updated,
    )


class UserRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create(
        self,
        *,
        username: str,
        email: str,
        role: Role,
        password_hash: str,
    ) -> UserRecord:
        with self.database.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                INSERT INTO users(username, email, role, password_hash)
                VALUES (?, ?, ?, ?)
                """,
                (username, email, role.value, password_hash),
            )
            Database.touch_state(connection)
            row = connection.execute(
                "SELECT * FROM users WHERE id = ?",
                (cursor.lastrowid,),
            ).fetchone()
        assert row is not None
        return _user(row)

    def create_first_admin(
        self,
        *,
        username: str,
        email: str,
        password_hash: str,
    ) -> UserRecord:
        """Atomically create an admin only when no administrator exists."""
        with self.database.transaction(immediate=True) as connection:
            count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM users WHERE role = 'admin'"
                ).fetchone()[0]
            )
            if count:
                raise FirstAdminExistsError("an administrator already exists")
            cursor = connection.execute(
                """
                INSERT INTO users(username, email, role, password_hash)
                VALUES (?, ?, 'admin', ?)
                """,
                (username, email, password_hash),
            )
            Database.touch_state(connection)
            row = connection.execute(
                "SELECT * FROM users WHERE id = ?",
                (cursor.lastrowid,),
            ).fetchone()
        assert row is not None
        return _user(row)

    def get(self, user_id: int) -> UserRecord | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        return _user(row) if row is not None else None

    def get_auth_record(self, username: str) -> sqlite3.Row | None:
        """Return the internal authentication row for the auth service only."""
        with self.database.connect() as connection:
            return cast(
                sqlite3.Row | None,
                connection.execute(
                    "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                    (username,),
                ).fetchone(),
            )

    def list_all(self) -> tuple[UserRecord, ...]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM users ORDER BY username COLLATE NOCASE"
            ).fetchall()
        return tuple(_user(row) for row in rows)


class AppRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create(
        self,
        *,
        owner_id: int,
        name: str,
        slug: str,
        description: str = "",
        authentication_required: bool = False,
    ) -> AppRecord:
        with self.database.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                INSERT INTO apps(
                    owner_id, name, slug, description, authentication_required
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (owner_id, name, slug, description, authentication_required),
            )
            Database.touch_state(connection)
            row = connection.execute(
                "SELECT * FROM apps WHERE id = ?",
                (cursor.lastrowid,),
            ).fetchone()
        assert row is not None
        return _app(row)

    def get_by_slug(
        self, slug: str, *, include_deleted: bool = False
    ) -> AppRecord | None:
        query = "SELECT * FROM apps WHERE slug = ?"
        if not include_deleted:
            query += " AND deleted_at IS NULL"
        with self.database.connect() as connection:
            row = connection.execute(query, (slug,)).fetchone()
        return _app(row) if row is not None else None

    def get(self, app_id: int, *, include_deleted: bool = False) -> AppRecord | None:
        query = "SELECT * FROM apps WHERE id = ?"
        if not include_deleted:
            query += " AND deleted_at IS NULL"
        with self.database.connect() as connection:
            row = connection.execute(query, (app_id,)).fetchone()
        return _app(row) if row is not None else None

    def list_for_owner(self, owner_id: int) -> tuple[AppRecord, ...]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM apps
                WHERE owner_id = ? AND deleted_at IS NULL
                ORDER BY name COLLATE NOCASE
                """,
                (owner_id,),
            ).fetchall()
        return tuple(_app(row) for row in rows)


class SettingsRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def set(self, key: str, value: object, *, actor_id: int | None) -> None:
        encoded = json.dumps(value, separators=(",", ":"), sort_keys=True)
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO settings(key, value_json, updated_by)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_by = excluded.updated_by,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (key, encoded, actor_id),
            )
            Database.touch_state(connection)

    def all(self) -> dict[str, Any]:
        with self.database.connect() as connection:
            rows = connection.execute("SELECT key, value_json FROM settings").fetchall()
        return {str(row["key"]): json.loads(row["value_json"]) for row in rows}

    def delete(self, key: str) -> bool:
        with self.database.transaction(immediate=True) as connection:
            cursor = connection.execute("DELETE FROM settings WHERE key = ?", (key,))
            if cursor.rowcount:
                Database.touch_state(connection)
        return bool(cursor.rowcount)


class AuditRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def record(
        self,
        *,
        action: str,
        outcome: str,
        actor_id: int | None = None,
        target_type: str = "",
        target_id: str = "",
        details: dict[str, object] | None = None,
    ) -> int:
        encoded = json.dumps(details or {}, separators=(",", ":"), sort_keys=True)
        with self.database.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                INSERT INTO audit_events(
                    actor_id, action, target_type, target_id, outcome, details_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (actor_id, action, target_type, target_id, outcome, encoded),
            )
            Database.touch_state(connection)
            audit_id = cursor.lastrowid
        assert audit_id is not None
        return int(audit_id)
