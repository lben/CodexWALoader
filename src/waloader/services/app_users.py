"""Owner-authorized child-app users, passwords, and evidence attachments."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from waloader.config import AppConfig
from waloader.db import AppRepository, AuditRepository, Database
from waloader.services.auth import PasswordService
from waloader.services.authorization import AuthorizationService, Principal

_USERNAME = re.compile(r"^[^\s\x00-\x1f\x7f]{1,128}$")


class AppUserError(ValueError):
    """Raised for a user-correctable child-user operation."""


@dataclass(frozen=True, slots=True)
class AppUserRecord:
    id: int
    app_id: int
    username: str
    email: str
    observations: str
    active: bool
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class UserAttachment:
    id: int
    app_user_id: int
    upload_name: str
    relative_path: str
    content_type: str
    sha256: str
    size_bytes: int
    created_at: datetime


def _time(value: object) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC)


def _user(row: sqlite3.Row) -> AppUserRecord:
    created = _time(row["created_at"])
    updated = _time(row["updated_at"])
    assert created is not None
    assert updated is not None
    return AppUserRecord(
        id=int(row["id"]),
        app_id=int(row["app_id"]),
        username=str(row["username"]),
        email=str(row["email"]),
        observations=str(row["observations"]),
        active=bool(row["active"]),
        deleted_at=_time(row["deleted_at"]),
        created_at=created,
        updated_at=updated,
    )


def _attachment(row: sqlite3.Row) -> UserAttachment:
    created = _time(row["created_at"])
    assert created is not None
    return UserAttachment(
        id=int(row["id"]),
        app_user_id=int(row["app_user_id"]),
        upload_name=str(row["upload_name"]),
        relative_path=str(row["relative_path"]),
        content_type=str(row["content_type"]),
        sha256=str(row["sha256"]),
        size_bytes=int(row["size_bytes"]),
        created_at=created,
    )


class AppUserService:
    def __init__(
        self,
        database: Database,
        config: AppConfig,
        *,
        passwords: PasswordService | None = None,
    ) -> None:
        self.database = database
        self.config = config
        self.passwords = passwords or PasswordService()
        self.authorization = AuthorizationService(database)
        self.apps = AppRepository(database)
        self.audit = AuditRepository(database)

    def create(
        self,
        *,
        principal: Principal,
        app_id: int,
        username: str,
        email: str,
        password: str,
        observations: str = "",
    ) -> AppUserRecord:
        self.authorization.require_app_owner(principal, app_id)
        clean_username = _username(username)
        clean_email = _email(email)
        clean_observations = _observations(observations)
        encoded = self.passwords.hash(password)
        try:
            with self.database.transaction(immediate=True) as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO app_users(
                        app_id, username, email, password_hash, observations
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        app_id,
                        clean_username,
                        clean_email,
                        encoded,
                        clean_observations,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM app_users WHERE id = ?",
                    (cursor.lastrowid,),
                ).fetchone()
                Database.touch_state(connection)
        except sqlite3.IntegrityError as exc:
            raise AppUserError("username or email is already used by this app") from exc
        assert row is not None
        result = _user(row)
        self._audit(principal, "app_user.create", result.id, app_id)
        return result

    def list(
        self,
        *,
        principal: Principal,
        app_id: int,
        include_deleted: bool = False,
    ) -> tuple[AppUserRecord, ...]:
        self.authorization.require_app_owner(principal, app_id)
        query = "SELECT * FROM app_users WHERE app_id = ?"
        if not include_deleted:
            query += " AND deleted_at IS NULL"
        query += " ORDER BY username COLLATE NOCASE"
        with self.database.connect() as connection:
            rows = connection.execute(query, (app_id,)).fetchall()
        return tuple(_user(row) for row in rows)

    def update(
        self,
        *,
        principal: Principal,
        app_id: int,
        app_user_id: int,
        username: str,
        email: str,
        observations: str,
    ) -> AppUserRecord:
        self.authorization.require_app_owner(principal, app_id)
        try:
            with self.database.transaction(immediate=True) as connection:
                cursor = connection.execute(
                    """
                    UPDATE app_users
                    SET username = ?, email = ?, observations = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ? AND app_id = ? AND deleted_at IS NULL
                    """,
                    (
                        _username(username),
                        _email(email),
                        _observations(observations),
                        app_user_id,
                        app_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise AppUserError("app user does not exist")
                row = connection.execute(
                    "SELECT * FROM app_users WHERE id = ?",
                    (app_user_id,),
                ).fetchone()
                Database.touch_state(connection)
        except sqlite3.IntegrityError as exc:
            raise AppUserError("username or email is already used by this app") from exc
        assert row is not None
        result = _user(row)
        self._audit(principal, "app_user.update", app_user_id, app_id)
        return result

    def set_active(
        self,
        *,
        principal: Principal,
        app_id: int,
        app_user_id: int,
        active: bool,
    ) -> AppUserRecord:
        self.authorization.require_app_owner(principal, app_id)
        with self.database.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE app_users
                SET active = ?, auth_version = auth_version + 1,
                    failed_login_count = 0,
                    failed_login_window_started_at = NULL,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ? AND app_id = ? AND deleted_at IS NULL
                """,
                (active, app_user_id, app_id),
            )
            if cursor.rowcount != 1:
                raise AppUserError("app user does not exist")
            row = connection.execute(
                "SELECT * FROM app_users WHERE id = ?",
                (app_user_id,),
            ).fetchone()
            Database.touch_state(connection)
        assert row is not None
        result = _user(row)
        self._audit(
            principal,
            "app_user.reactivate" if active else "app_user.deactivate",
            app_user_id,
            app_id,
        )
        return result

    def reset_password(
        self,
        *,
        principal: Principal,
        app_id: int,
        app_user_id: int,
        new_password: str,
    ) -> None:
        self.authorization.require_app_owner(principal, app_id)
        encoded = self.passwords.hash(new_password)
        with self.database.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE app_users
                SET password_hash = ?, auth_version = auth_version + 1,
                    failed_login_count = 0,
                    failed_login_window_started_at = NULL,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ? AND app_id = ? AND deleted_at IS NULL
                """,
                (encoded, app_user_id, app_id),
            )
            if cursor.rowcount != 1:
                raise AppUserError("app user does not exist")
            Database.touch_state(connection)
        self._audit(principal, "app_user.password_reset", app_user_id, app_id)

    def delete(
        self,
        *,
        principal: Principal,
        app_id: int,
        app_user_id: int,
        confirmed: bool,
    ) -> None:
        self.authorization.require_app_owner(principal, app_id)
        if not confirmed:
            raise AppUserError("app-user deletion requires confirmation")
        with self.database.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE app_users
                SET active = 0,
                    deleted_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    auth_version = auth_version + 1,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ? AND app_id = ? AND deleted_at IS NULL
                """,
                (app_user_id, app_id),
            )
            if cursor.rowcount != 1:
                raise AppUserError("app user does not exist")
            Database.touch_state(connection)
        self._audit(principal, "app_user.delete", app_user_id, app_id)

    def add_attachment(
        self,
        *,
        principal: Principal,
        app_id: int,
        app_user_id: int,
        upload_name: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> UserAttachment:
        self.authorization.require_app_owner(principal, app_id)
        safe_name = _upload_name(upload_name)
        if len(content) > self.config.uploads.max_bundle_attachment_mb * 1024 * 1024:
            raise AppUserError("attachment exceeds configured byte limit")
        safe_type = _content_type(content_type)
        app = self.apps.get(app_id)
        assert app is not None
        extension = Path(safe_name).suffix[:20]
        token = uuid.uuid4().hex
        relative = f"attachments/apps/{app.slug}/users/{app_user_id}/{token}{extension}"
        target = self.config.paths.data_dir / relative
        temporary = self.config.paths.tmp_dir / f"user-attachment-{token}.tmp"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(content)
        try:
            with self.database.transaction(immediate=True) as connection:
                exists = connection.execute(
                    """
                    SELECT 1 FROM app_users
                    WHERE id = ? AND app_id = ? AND deleted_at IS NULL
                    """,
                    (app_user_id, app_id),
                ).fetchone()
                if exists is None:
                    raise AppUserError("app user does not exist")
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary.replace(target)
                cursor = connection.execute(
                    """
                    INSERT INTO user_attachments(
                        app_user_id, upload_name, relative_path, content_type,
                        sha256, size_bytes, uploaded_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        app_user_id,
                        safe_name,
                        relative,
                        safe_type,
                        hashlib.sha256(content).hexdigest(),
                        len(content),
                        principal.user_id,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM user_attachments WHERE id = ?",
                    (cursor.lastrowid,),
                ).fetchone()
                Database.touch_state(connection)
        except BaseException:
            temporary.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            raise
        assert row is not None
        result = _attachment(row)
        self._audit(principal, "app_user.attachment_add", app_user_id, app_id)
        return result

    def list_attachments(
        self,
        *,
        principal: Principal,
        app_id: int,
        app_user_id: int,
    ) -> tuple[UserAttachment, ...]:
        self.authorization.require_app_owner(principal, app_id)
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT ua.* FROM user_attachments AS ua
                JOIN app_users AS au ON au.id = ua.app_user_id
                WHERE ua.app_user_id = ? AND au.app_id = ?
                ORDER BY ua.created_at, ua.id
                """,
                (app_user_id, app_id),
            ).fetchall()
        return tuple(_attachment(row) for row in rows)

    def attachment_path(
        self,
        *,
        principal: Principal,
        app_id: int,
        attachment_id: int,
    ) -> Path:
        self.authorization.require_app_owner(principal, app_id)
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT ua.relative_path FROM user_attachments AS ua
                JOIN app_users AS au ON au.id = ua.app_user_id
                WHERE ua.id = ? AND au.app_id = ?
                """,
                (attachment_id, app_id),
            ).fetchone()
        if row is None:
            raise AppUserError("attachment does not exist")
        root = self.config.paths.data_dir.resolve(strict=False)
        path = (root / str(row["relative_path"])).resolve(strict=False)
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise AppUserError("attachment path escapes WALoader data") from exc
        if not path.is_file():
            raise AppUserError("attachment file is missing")
        return path

    def delete_attachment(
        self,
        *,
        principal: Principal,
        app_id: int,
        attachment_id: int,
        confirmed: bool,
    ) -> None:
        self.authorization.require_app_owner(principal, app_id)
        if not confirmed:
            raise AppUserError("attachment deletion requires confirmation")
        path = self.attachment_path(
            principal=principal,
            app_id=app_id,
            attachment_id=attachment_id,
        )
        archive = (
            self.config.paths.attachments_dir
            / ".deleted"
            / f"{attachment_id}-{uuid.uuid4().hex}{path.suffix}"
        )
        archive.parent.mkdir(parents=True, exist_ok=True)
        path.replace(archive)
        try:
            with self.database.transaction(immediate=True) as connection:
                cursor = connection.execute(
                    """
                    DELETE FROM user_attachments
                    WHERE id = ? AND app_user_id IN (
                        SELECT id FROM app_users WHERE app_id = ?
                    )
                    """,
                    (attachment_id, app_id),
                )
                if cursor.rowcount != 1:
                    raise AppUserError("attachment does not exist")
                Database.touch_state(connection)
        except BaseException:
            path.parent.mkdir(parents=True, exist_ok=True)
            archive.replace(path)
            raise
        self._audit(principal, "app_user.attachment_delete", attachment_id, app_id)

    def _audit(
        self,
        principal: Principal,
        action: str,
        target_id: int,
        app_id: int,
    ) -> None:
        self.audit.record(
            actor_id=principal.user_id,
            action=action,
            target_type="app_user",
            target_id=str(target_id),
            outcome="success",
            details={"app_id": app_id},
        )


def _username(value: str) -> str:
    result = value.strip()
    if _USERNAME.fullmatch(result) is None:
        raise AppUserError(
            "username must be 1-128 visible characters without whitespace"
        )
    return result


def _email(value: str) -> str:
    result = value.strip()
    if (
        len(result) > 254
        or result.count("@") != 1
        or any(character.isspace() for character in result)
    ):
        raise AppUserError("email address is invalid")
    local, domain = result.split("@", 1)
    if not local or not domain:
        raise AppUserError("email address is invalid")
    return result


def _observations(value: str) -> str:
    result = value.strip()
    if len(result) > 10_000:
        raise AppUserError("observations exceed 10000 characters")
    return result


def _upload_name(value: str) -> str:
    result = value.strip()
    if (
        not result
        or len(result) > 255
        or result in {".", ".."}
        or "/" in result
        or "\\" in result
        or any(ord(character) < 32 or ord(character) == 127 for character in result)
    ):
        raise AppUserError("attachment upload name is unsafe")
    return result


def _content_type(value: str) -> str:
    result = value.strip().lower()
    if (
        not result
        or len(result) > 255
        or any(ord(character) < 32 or ord(character) == 127 for character in result)
    ):
        raise AppUserError("attachment content type is invalid")
    return result
