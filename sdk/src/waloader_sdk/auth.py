"""Mandatory child-app authentication gate and compatibility helpers."""

from __future__ import annotations

import runpy
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from filelock import FileLock

from waloader_sdk.context import RuntimeContext

_SESSION_KEY = "_waloader_authenticated_app_id"
_USER_KEY = "_waloader_app_user"
_PASSWORDS = PasswordHasher()
_DUMMY_HASH = _PASSWORDS.hash("waloader timing equalization value")


@dataclass(frozen=True, slots=True)
class AppUser:
    id: int
    username: str
    email: str
    auth_version: int


def authenticate_app_user(
    context: RuntimeContext,
    username: str,
    password: str,
    *,
    now: datetime | None = None,
) -> AppUser | None:
    """Authenticate only inside the app selected by immutable runtime context."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    with _connect(context, writable=False) as connection:
        row = connection.execute(
            """
            SELECT id, username, email, password_hash, active, deleted_at,
                   auth_version, failed_login_count,
                   failed_login_window_started_at
            FROM app_users
            WHERE app_id = ? AND username = ? COLLATE NOCASE
            """,
            (context.app_id, username),
        ).fetchone()
    if row is None or not bool(row["active"]) or row["deleted_at"] is not None:
        _verify(_DUMMY_HASH, password)
        return None

    user_id = int(row["id"])
    window_started = _parse_time(row["failed_login_window_started_at"])
    window = timedelta(minutes=context.login_window_minutes)
    failures = int(row["failed_login_count"])
    if (
        window_started is not None
        and current - window_started < window
        and failures >= context.login_attempts
    ):
        _verify(_DUMMY_HASH, password)
        return None
    if not _verify(str(row["password_hash"]), password):
        _record_failure(context, user_id, current, window_started)
        return None
    with (
        FileLock(context.database_path.parent / "maintenance.lock"),
        _connect(context, writable=True) as connection,
    ):
        cursor = connection.execute(
            """
                UPDATE app_users
                SET failed_login_count = 0,
                    failed_login_window_started_at = NULL,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ? AND app_id = ? AND active = 1 AND deleted_at IS NULL
                  AND auth_version = ?
                """,
            (user_id, context.app_id, int(row["auth_version"])),
        )
        if cursor.rowcount != 1:
            return None
        _touch_state(connection)
        connection.commit()
    return AppUser(
        id=user_id,
        username=str(row["username"]),
        email=str(row["email"]),
        auth_version=int(row["auth_version"]),
    )


def run_gated_app() -> None:
    """Render the mandatory gate, then execute the trusted child entrypoint."""
    import streamlit as st

    context = RuntimeContext.from_environment()
    if context.authentication_required:
        session_user = st.session_state.get(_USER_KEY)
        if not _session_is_current(context, session_user):
            st.session_state.pop(_SESSION_KEY, None)
            st.session_state.pop(_USER_KEY, None)
            st.title("Sign in")
            st.caption(f"Access to {context.app_slug}")
            with st.form("waloader-child-login"):
                username = st.text_input("Username")
                password = st.text_input("Password", type="password")
                submitted = st.form_submit_button("Sign in")
            if submitted:
                user = authenticate_app_user(context, username, password)
                if user is None:
                    st.error("Invalid username or password.")
                else:
                    st.session_state[_SESSION_KEY] = context.app_id
                    st.session_state[_USER_KEY] = {
                        "id": user.id,
                        "username": user.username,
                        "email": user.email,
                        "auth_version": user.auth_version,
                    }
                    st.rerun()
            st.stop()
    runpy.run_path(str(context.entrypoint), run_name="__main__")


def require_login(*, app_slug: str | None = None) -> dict[str, object]:
    """Compatibility helper for child code after the mandatory gate."""
    import streamlit as st

    context = RuntimeContext.from_environment()
    if app_slug is not None and app_slug != context.app_slug:
        raise ValueError("app_slug does not match the launcher context")
    value = st.session_state.get(_USER_KEY)
    if context.authentication_required and not _session_is_current(context, value):
        st.session_state.pop(_SESSION_KEY, None)
        st.session_state.pop(_USER_KEY, None)
        st.error("Authentication is required by the WALoader launcher.")
        st.stop()
    return dict(value) if isinstance(value, dict) else {}


def change_password(current_password: str, new_password: str) -> bool:
    """Change the signed-in child user's password and revoke other sessions."""
    import streamlit as st

    context = RuntimeContext.from_environment()
    value = st.session_state.get(_USER_KEY)
    if not _session_is_current(context, value) or not isinstance(value, dict):
        return False
    if len(new_password) < 12 or new_password.isspace():
        raise ValueError("new password must contain at least 12 characters")
    user_id = int(value["id"])
    with _connect(context, writable=False) as connection:
        row = connection.execute(
            """
            SELECT password_hash, auth_version FROM app_users
            WHERE id = ? AND app_id = ? AND active = 1 AND deleted_at IS NULL
            """,
            (user_id, context.app_id),
        ).fetchone()
    if row is None or not _verify(str(row["password_hash"]), current_password):
        return False
    encoded = _PASSWORDS.hash(new_password)
    with (
        FileLock(context.database_path.parent / "maintenance.lock"),
        _connect(context, writable=True) as connection,
    ):
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            """
                UPDATE app_users
                SET password_hash = ?, auth_version = auth_version + 1,
                    failed_login_count = 0,
                    failed_login_window_started_at = NULL,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ? AND app_id = ? AND active = 1 AND deleted_at IS NULL
                  AND auth_version = ?
                """,
            (encoded, user_id, context.app_id, int(row["auth_version"])),
        )
        if cursor.rowcount != 1:
            connection.rollback()
            return False
        row = connection.execute(
            "SELECT auth_version FROM app_users WHERE id = ?",
            (user_id,),
        ).fetchone()
        _touch_state(connection)
        connection.commit()
    if row is None:
        return False
    value["auth_version"] = int(row["auth_version"])
    st.session_state[_USER_KEY] = value
    return True


def logout() -> None:
    """Clear the child-app session and rerun its mandatory gate."""
    import streamlit as st

    st.session_state.pop(_SESSION_KEY, None)
    st.session_state.pop(_USER_KEY, None)
    st.rerun()


def _connect(
    context: RuntimeContext,
    *,
    writable: bool,
) -> sqlite3.Connection:
    mode = "rw" if writable else "ro"
    uri = f"{context.database_path.resolve(strict=False).as_uri()}?mode={mode}"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def _session_is_current(context: RuntimeContext, value: object) -> bool:
    if not isinstance(value, dict):
        return False
    try:
        user_id = int(value["id"])
        auth_version = int(value["auth_version"])
    except (KeyError, TypeError, ValueError):
        return False
    with _connect(context, writable=False) as connection:
        row = connection.execute(
            """
            SELECT auth_version FROM app_users
            WHERE id = ? AND app_id = ? AND active = 1 AND deleted_at IS NULL
            """,
            (user_id, context.app_id),
        ).fetchone()
    return row is not None and int(row["auth_version"]) == auth_version


def _record_failure(
    context: RuntimeContext,
    user_id: int,
    current: datetime,
    window_started: datetime | None,
) -> None:
    reset = window_started is None or current - window_started >= timedelta(
        minutes=context.login_window_minutes
    )
    with (
        FileLock(context.database_path.parent / "maintenance.lock"),
        _connect(context, writable=True) as connection,
    ):
        connection.execute("BEGIN IMMEDIATE")
        if reset:
            connection.execute(
                """
                    UPDATE app_users
                    SET failed_login_count = 1,
                        failed_login_window_started_at = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ? AND app_id = ? AND active = 1
                      AND deleted_at IS NULL
                    """,
                (_time(current), user_id, context.app_id),
            )
        else:
            connection.execute(
                """
                    UPDATE app_users
                    SET failed_login_count = failed_login_count + 1,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ? AND app_id = ? AND active = 1
                      AND deleted_at IS NULL
                    """,
                (user_id, context.app_id),
            )
        _touch_state(connection)
        connection.commit()


def _verify(encoded: str, password: str) -> bool:
    try:
        return _PASSWORDS.verify(encoded, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def _touch_state(connection: sqlite3.Connection) -> None:
    connection.execute(
        "UPDATE state_meta SET value = value + 1 WHERE key = 'generation'"
    )


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
