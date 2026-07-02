"""Password, login-throttling, and hashed-session services."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from waloader.config import SecurityConfig
from waloader.db import (
    AuditRepository,
    Database,
    FirstAdminExistsError,
    UserRepository,
)
from waloader.domain import Role, UserRecord
from waloader.services.authorization import Principal


class AuthenticationError(ValueError):
    """Generic authentication failure safe for user display."""


class PasswordPolicyError(ValueError):
    """Raised when a new password does not meet the local policy."""


class PasswordService:
    """Argon2 password hashing with an intentionally small local policy."""

    def __init__(self, hasher: PasswordHasher | None = None) -> None:
        self.hasher = hasher or PasswordHasher()
        self._dummy_hash = self.hasher.hash(secrets.token_urlsafe(24))

    @staticmethod
    def validate(password: str) -> None:
        if len(password) < 12:
            raise PasswordPolicyError("password must contain at least 12 characters")
        if password.isspace():
            raise PasswordPolicyError("password may not contain only whitespace")

    def hash(self, password: str) -> str:
        self.validate(password)
        return self.hasher.hash(password)

    def verify(self, encoded: str, password: str) -> bool:
        try:
            return self.hasher.verify(encoded, password)
        except (VerifyMismatchError, InvalidHashError):
            return False

    def consume_dummy_verify(self, password: str) -> None:
        """Spend comparable work when no account exists."""
        self.verify(self._dummy_hash, password)


@dataclass(frozen=True, slots=True)
class Session:
    token: str
    principal: Principal
    expires_at: datetime


class AuthenticationService:
    """Authenticate WALoader users without exposing stored credentials."""

    def __init__(
        self,
        database: Database,
        security: SecurityConfig,
        *,
        passwords: PasswordService | None = None,
    ) -> None:
        self.database = database
        self.security = security
        self.passwords = passwords or PasswordService()
        self.users = UserRepository(database)
        self.audit = AuditRepository(database)

    def bootstrap_admin(
        self,
        *,
        username: str,
        email: str,
        password: str,
    ) -> UserRecord:
        """Create the first admin and refuse an ambiguous second bootstrap."""
        try:
            user = self.users.create_first_admin(
                username=_identity_text(username, "username"),
                email=_identity_text(email, "email"),
                password_hash=self.passwords.hash(password),
            )
        except FirstAdminExistsError as exc:
            raise AuthenticationError(str(exc)) from exc
        self.audit.record(
            actor_id=user.id,
            action="admin.bootstrap",
            target_type="user",
            target_id=str(user.id),
            outcome="success",
        )
        return user

    def authenticate(
        self,
        username: str,
        password: str,
        *,
        now: datetime | None = None,
    ) -> Session:
        """Validate credentials, enforce throttling, and create a hashed session."""
        current = (now or datetime.now(UTC)).astimezone(UTC)
        row = self.users.get_auth_record(username)
        if row is None:
            self.passwords.consume_dummy_verify(password)
            self.audit.record(action="auth.login", outcome="failure")
            raise AuthenticationError("invalid username or password")

        user_id = int(row["id"])
        if not bool(row["active"]):
            self.passwords.consume_dummy_verify(password)
            self.audit.record(
                actor_id=user_id,
                action="auth.login",
                target_type="user",
                target_id=str(user_id),
                outcome="failure",
                details={"reason": "inactive"},
            )
            raise AuthenticationError("invalid username or password")

        window_started = _parse_time(row["failed_login_window_started_at"])
        window = timedelta(minutes=self.security.login_window_minutes)
        failures = int(row["failed_login_count"])
        throttled = (
            window_started is not None
            and current - window_started < window
            and failures >= self.security.login_attempts
        )
        if throttled:
            self.passwords.consume_dummy_verify(password)
            self.audit.record(
                actor_id=user_id,
                action="auth.login",
                target_type="user",
                target_id=str(user_id),
                outcome="throttled",
            )
            raise AuthenticationError("invalid username or password")

        if not self.passwords.verify(str(row["password_hash"]), password):
            self._record_failure(
                user_id=user_id,
                current=current,
                window_started=window_started,
            )
            self.audit.record(
                actor_id=user_id,
                action="auth.login",
                target_type="user",
                target_id=str(user_id),
                outcome="failure",
            )
            raise AuthenticationError("invalid username or password")

        token = secrets.token_urlsafe(32)
        expires_at = current + timedelta(hours=self.security.session_hours)
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE users
                SET failed_login_count = 0,
                    failed_login_window_started_at = NULL,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (user_id,),
            )
            connection.execute(
                """
                INSERT INTO sessions(id, user_id, token_hash, expires_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    secrets.token_hex(16),
                    user_id,
                    _token_hash(token),
                    _format_time(expires_at),
                ),
            )
            Database.touch_state(connection)
        principal = Principal(user_id=user_id, role=Role(str(row["role"])))
        self.audit.record(
            actor_id=user_id,
            action="auth.login",
            target_type="user",
            target_id=str(user_id),
            outcome="success",
        )
        return Session(token=token, principal=principal, expires_at=expires_at)

    def validate_session(
        self,
        token: str,
        *,
        now: datetime | None = None,
    ) -> Principal | None:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT s.expires_at, s.revoked_at, u.id, u.role, u.active
                FROM sessions AS s
                JOIN users AS u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (_token_hash(token),),
            ).fetchone()
        if (
            row is None
            or row["revoked_at"] is not None
            or not bool(row["active"])
            or (_parse_time(row["expires_at"]) or current) <= current
        ):
            return None
        return Principal(user_id=int(row["id"]), role=Role(str(row["role"])))

    def revoke_session(self, token: str, *, actor_id: int | None = None) -> None:
        with self.database.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE sessions
                SET revoked_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE token_hash = ? AND revoked_at IS NULL
                """,
                (_token_hash(token),),
            )
            if cursor.rowcount:
                Database.touch_state(connection)
        self.audit.record(
            actor_id=actor_id,
            action="auth.logout",
            outcome="success",
        )

    def change_password(
        self,
        *,
        user_id: int,
        current_password: str,
        new_password: str,
    ) -> None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT password_hash, active FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        if (
            row is None
            or not bool(row["active"])
            or not self.passwords.verify(str(row["password_hash"]), current_password)
        ):
            raise AuthenticationError("current password is incorrect")
        encoded = self.passwords.hash(new_password)
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE users
                SET password_hash = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (encoded, user_id),
            )
            connection.execute(
                """
                UPDATE sessions
                SET revoked_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE user_id = ? AND revoked_at IS NULL
                """,
                (user_id,),
            )
            Database.touch_state(connection)
        self.audit.record(
            actor_id=user_id,
            action="auth.password_change",
            target_type="user",
            target_id=str(user_id),
            outcome="success",
        )

    def _record_failure(
        self,
        *,
        user_id: int,
        current: datetime,
        window_started: datetime | None,
    ) -> None:
        window = timedelta(minutes=self.security.login_window_minutes)
        reset = window_started is None or current - window_started >= window
        with self.database.transaction(immediate=True) as connection:
            if reset:
                connection.execute(
                    """
                    UPDATE users
                    SET failed_login_count = 1,
                        failed_login_window_started_at = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (_format_time(current), user_id),
                )
            else:
                connection.execute(
                    """
                    UPDATE users
                    SET failed_login_count = failed_login_count + 1,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (user_id,),
                )
            Database.touch_state(connection)


def _identity_text(value: str, name: str) -> str:
    result = value.strip()
    if not result:
        raise AuthenticationError(f"{name} is required")
    if len(result) > 254:
        raise AuthenticationError(f"{name} is too long")
    return result


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _format_time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
