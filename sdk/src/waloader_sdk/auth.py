"""Mandatory child-app authentication gate and compatibility helpers."""

from __future__ import annotations

import runpy
import sqlite3
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from waloader_sdk.context import RuntimeContext

_SESSION_KEY = "_waloader_authenticated_app_id"


@dataclass(frozen=True, slots=True)
class AppUser:
    id: int
    username: str
    email: str


def authenticate_app_user(
    context: RuntimeContext,
    username: str,
    password: str,
) -> AppUser | None:
    """Authenticate only inside the app selected by immutable runtime context."""
    connection = sqlite3.connect(
        f"file:{context.database_path.as_posix()}?mode=ro",
        uri=True,
    )
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            """
            SELECT id, username, email, password_hash, active, deleted_at
            FROM app_users
            WHERE app_id = ? AND username = ? COLLATE NOCASE
            """,
            (context.app_id, username),
        ).fetchone()
    finally:
        connection.close()
    if row is None or not bool(row["active"]) or row["deleted_at"] is not None:
        return None
    try:
        PasswordHasher().verify(str(row["password_hash"]), password)
    except (VerifyMismatchError, InvalidHashError):
        return None
    return AppUser(
        id=int(row["id"]), username=str(row["username"]), email=str(row["email"])
    )


def run_gated_app() -> None:
    """Render the mandatory gate, then execute the trusted child entrypoint."""
    import streamlit as st

    context = RuntimeContext.from_environment()
    if context.authentication_required:
        authenticated_app = st.session_state.get(_SESSION_KEY)
        if authenticated_app != context.app_id:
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
                    st.session_state["_waloader_app_user"] = {
                        "id": user.id,
                        "username": user.username,
                        "email": user.email,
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
    if (
        context.authentication_required
        and st.session_state.get(_SESSION_KEY) != context.app_id
    ):
        st.error("Authentication is required by the WALoader launcher.")
        st.stop()
    value = st.session_state.get("_waloader_app_user", {})
    return dict(value) if isinstance(value, dict) else {}
