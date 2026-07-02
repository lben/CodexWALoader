from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from argon2 import PasswordHasher

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.services import (
    AuthenticationError,
    AuthenticationService,
    AuthorizationError,
    AuthorizationService,
    PasswordPolicyError,
    PasswordService,
    Principal,
)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    result = Database(tmp_path / "waloader.db")
    result.migrate()
    return result


@pytest.fixture
def passwords() -> PasswordService:
    return PasswordService(PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1))


def test_password_hash_and_policy(passwords: PasswordService) -> None:
    encoded = passwords.hash("correct horse battery staple")
    assert "correct horse" not in encoded
    assert passwords.verify(encoded, "correct horse battery staple")
    assert not passwords.verify(encoded, "wrong password")
    assert not passwords.verify("not-an-argon-hash", "wrong password")
    with pytest.raises(PasswordPolicyError, match="12"):
        passwords.hash("too short")


def test_admin_bootstrap_is_single_use_and_audited(
    database: Database,
    passwords: PasswordService,
) -> None:
    service = AuthenticationService(
        database,
        load_config(environ={}).security,
        passwords=passwords,
    )
    admin = service.bootstrap_admin(
        username="admin",
        email="admin@example.test",
        password="a secure bootstrap password",
    )
    assert admin.role is Role.ADMIN
    with pytest.raises(AuthenticationError, match="already exists"):
        service.bootstrap_admin(
            username="second",
            email="second@example.test",
            password="another secure password",
        )
    with database.connect() as connection:
        row = connection.execute(
            "SELECT password_hash FROM users WHERE id = ?",
            (admin.id,),
        ).fetchone()
        audit = connection.execute(
            "SELECT action, details_json FROM audit_events WHERE action = 'admin.bootstrap'"
        ).fetchone()
    assert row is not None
    assert "a secure bootstrap password" not in row["password_hash"]
    assert audit["action"] == "admin.bootstrap"
    assert "password" not in audit["details_json"]


def test_login_session_revoke_and_expiry(
    database: Database,
    passwords: PasswordService,
) -> None:
    service = AuthenticationService(
        database,
        load_config(environ={}).security,
        passwords=passwords,
    )
    admin = service.bootstrap_admin(
        username="admin",
        email="admin@example.test",
        password="a secure bootstrap password",
    )
    now = datetime(2026, 7, 2, 12, tzinfo=UTC)
    session = service.authenticate(
        "ADMIN",
        "a secure bootstrap password",
        now=now,
    )
    assert session.principal == Principal(admin.id, Role.ADMIN)
    assert service.validate_session(session.token, now=now) == session.principal
    with database.connect() as connection:
        stored = connection.execute("SELECT token_hash FROM sessions").fetchone()[0]
    assert stored != session.token
    assert session.token not in stored
    assert (
        service.validate_session(
            session.token,
            now=now + timedelta(hours=13),
        )
        is None
    )
    service.revoke_session(session.token, actor_id=admin.id)
    assert service.validate_session(session.token, now=now) is None


def test_login_throttle_resets_after_window(
    database: Database,
    passwords: PasswordService,
) -> None:
    security = replace(
        load_config(environ={}).security,
        login_attempts=2,
        login_window_minutes=10,
    )
    service = AuthenticationService(database, security, passwords=passwords)
    service.bootstrap_admin(
        username="admin",
        email="admin@example.test",
        password="a secure bootstrap password",
    )
    now = datetime(2026, 7, 2, 12, tzinfo=UTC)
    for _ in range(2):
        with pytest.raises(AuthenticationError, match="invalid username"):
            service.authenticate("admin", "wrong password", now=now)
    with pytest.raises(AuthenticationError, match="invalid username"):
        service.authenticate("admin", "a secure bootstrap password", now=now)
    session = service.authenticate(
        "admin",
        "a secure bootstrap password",
        now=now + timedelta(minutes=11),
    )
    assert session.principal.role is Role.ADMIN


def test_missing_and_inactive_users_have_generic_failures(
    database: Database,
    passwords: PasswordService,
) -> None:
    service = AuthenticationService(
        database,
        load_config(environ={}).security,
        passwords=passwords,
    )
    service.bootstrap_admin(
        username="admin",
        email="admin@example.test",
        password="a secure bootstrap password",
    )
    with pytest.raises(AuthenticationError, match="invalid username"):
        service.authenticate("missing", "something secret")
    with database.transaction(immediate=True) as connection:
        connection.execute("UPDATE users SET active = 0 WHERE username = 'admin'")
    with pytest.raises(AuthenticationError, match="invalid username"):
        service.authenticate("admin", "a secure bootstrap password")


def test_password_change_revokes_sessions(
    database: Database,
    passwords: PasswordService,
) -> None:
    service = AuthenticationService(
        database,
        load_config(environ={}).security,
        passwords=passwords,
    )
    admin = service.bootstrap_admin(
        username="admin",
        email="admin@example.test",
        password="a secure bootstrap password",
    )
    session = service.authenticate("admin", "a secure bootstrap password")
    service.change_password(
        user_id=admin.id,
        current_password="a secure bootstrap password",
        new_password="an even better secure password",
    )
    assert service.validate_session(session.token) is None
    assert (
        service.authenticate(
            "admin", "an even better secure password"
        ).principal.user_id
        == admin.id
    )


def test_authorization_is_service_layer_enforced(
    database: Database,
    passwords: PasswordService,
) -> None:
    users = UserRepository(database)
    admin = users.create(
        username="admin",
        email="admin@example.test",
        role=Role.ADMIN,
        password_hash=passwords.hash("administrator password"),
    )
    owner = users.create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash=passwords.hash("application owner password"),
    )
    other = users.create(
        username="other",
        email="other@example.test",
        role=Role.APP_OWNER,
        password_hash=passwords.hash("another owner password"),
    )
    app = AppRepository(database).create(
        owner_id=owner.id,
        name="Owner app",
        slug="owner-app",
    )
    authorization = AuthorizationService(database)
    owner_principal = Principal(owner.id, Role.APP_OWNER)
    assert authorization.require_app_owner(owner_principal, app.id) == owner_principal
    assert (
        authorization.require_app_owner(
            Principal(admin.id, Role.ADMIN),
            app.id,
        ).user_id
        == admin.id
    )
    with pytest.raises(AuthorizationError, match="app-owner"):
        authorization.require_app_owner(
            Principal(other.id, Role.APP_OWNER),
            app.id,
        )
    with pytest.raises(AuthorizationError, match="administrator"):
        authorization.require_admin(owner_principal)
    with pytest.raises(AuthorizationError, match="authentication"):
        authorization.require_authenticated(None)
