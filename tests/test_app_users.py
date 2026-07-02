from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from waloader_sdk.auth import authenticate_app_user
from waloader_sdk.context import RuntimeContext

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.services.app_users import AppUserError, AppUserService
from waloader.services.apps import AppService, AppServiceError
from waloader.services.auth import PasswordService
from waloader.services.authorization import AuthorizationError, Principal
from waloader_sdk import auth as sdk_auth


def setup(
    tmp_path: Path,
) -> tuple[
    Database,
    object,
    Principal,
    Principal,
    int,
    AppUserService,
    RuntimeContext,
]:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    users = UserRepository(database)
    owner = users.create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="platform",
    )
    other = users.create(
        username="other",
        email="other@example.test",
        role=Role.APP_OWNER,
        password_hash="platform",
    )
    app = AppRepository(database).create(
        owner_id=owner.id,
        name="Sample",
        slug="sample",
        authentication_required=True,
    )
    source = tmp_path / "source"
    source.mkdir()
    entrypoint = source / "app.py"
    entrypoint.write_text("pass\n", encoding="utf-8")
    context = RuntimeContext(
        app_id=app.id,
        app_slug=app.slug,
        version=1,
        source_dir=source,
        entrypoint=entrypoint,
        database_path=database.path,
        authentication_required=True,
        login_attempts=2,
        login_window_minutes=15,
    )
    passwords = PasswordService(
        PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
    )
    service = AppUserService(database, config, passwords=passwords)
    return (
        database,
        config,
        Principal(owner.id, Role.APP_OWNER),
        Principal(other.id, Role.APP_OWNER),
        app.id,
        service,
        context,
    )


def test_lifecycle_password_reset_scope_and_soft_delete(tmp_path: Path) -> None:
    database, _config, owner, other, app_id, service, context = setup(tmp_path)
    created = service.create(
        principal=owner,
        app_id=app_id,
        username="alice",
        email="alice@example.test",
        password="initial password",
        observations="Initial observation",
    )
    assert created.active
    authenticated = authenticate_app_user(context, "ALICE", "initial password")
    assert authenticated is not None
    session = {
        "id": authenticated.id,
        "auth_version": authenticated.auth_version,
    }
    assert sdk_auth._session_is_current(context, session)
    with pytest.raises(AppUserError, match="already used"):
        service.create(
            principal=owner,
            app_id=app_id,
            username="Alice",
            email="another@example.test",
            password="another password",
        )
    with pytest.raises(AuthorizationError):
        service.list(principal=other, app_id=app_id)

    updated = service.update(
        principal=owner,
        app_id=app_id,
        app_user_id=created.id,
        username="alice2",
        email="alice2@example.test",
        observations="Updated",
    )
    assert updated.observations == "Updated"
    service.reset_password(
        principal=owner,
        app_id=app_id,
        app_user_id=created.id,
        new_password="replacement password",
    )
    assert authenticate_app_user(context, "alice2", "initial password") is None
    assert authenticate_app_user(context, "alice2", "replacement password") is not None

    service.set_active(
        principal=owner,
        app_id=app_id,
        app_user_id=created.id,
        active=False,
    )
    assert authenticate_app_user(context, "alice2", "replacement password") is None
    assert not sdk_auth._session_is_current(context, session)
    service.set_active(
        principal=owner,
        app_id=app_id,
        app_user_id=created.id,
        active=True,
    )
    assert authenticate_app_user(context, "alice2", "replacement password") is not None
    with pytest.raises(AppUserError, match="confirmation"):
        service.delete(
            principal=owner,
            app_id=app_id,
            app_user_id=created.id,
            confirmed=False,
        )
    service.delete(
        principal=owner,
        app_id=app_id,
        app_user_id=created.id,
        confirmed=True,
    )
    assert authenticate_app_user(context, "alice2", "replacement password") is None
    assert service.list(principal=owner, app_id=app_id) == ()
    assert (
        service.list(
            principal=owner,
            app_id=app_id,
            include_deleted=True,
        )[0].deleted_at
        is not None
    )
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT active FROM app_users WHERE id = ?",
                (created.id,),
            ).fetchone()[0]
            == 0
        )


def test_child_login_throttle_resets_after_window(tmp_path: Path) -> None:
    database, _config, owner, _other, app_id, service, context = setup(tmp_path)
    user = service.create(
        principal=owner,
        app_id=app_id,
        username="alice",
        email="alice@example.test",
        password="correct password",
    )
    now = datetime(2026, 1, 1, tzinfo=UTC)
    assert authenticate_app_user(context, "alice", "wrong", now=now) is None
    assert authenticate_app_user(context, "alice", "wrong", now=now) is None
    assert authenticate_app_user(context, "alice", "correct password", now=now) is None
    later = now + timedelta(minutes=16)
    assert (
        authenticate_app_user(
            context,
            "alice",
            "correct password",
            now=later,
        )
        is not None
    )
    with database.connect() as connection:
        failures = connection.execute(
            "SELECT failed_login_count FROM app_users WHERE id = ?",
            (user.id,),
        ).fetchone()[0]
    assert failures == 0


def test_attachment_bytes_metadata_paths_and_confirmed_delete(tmp_path: Path) -> None:
    _database, config, owner, _other, app_id, service, _context = setup(tmp_path)
    user = service.create(
        principal=owner,
        app_id=app_id,
        username="alice",
        email="alice@example.test",
        password="correct password",
    )
    with pytest.raises(AppUserError, match="unsafe"):
        service.add_attachment(
            principal=owner,
            app_id=app_id,
            app_user_id=user.id,
            upload_name="../evidence.txt",
            content=b"secret evidence",
        )
    attachment = service.add_attachment(
        principal=owner,
        app_id=app_id,
        app_user_id=user.id,
        upload_name="evidence.txt",
        content=b"evidence",
        content_type="text/plain",
    )
    assert attachment.upload_name == "evidence.txt"
    path = service.attachment_path(
        principal=owner,
        app_id=app_id,
        attachment_id=attachment.id,
    )
    assert path.read_bytes() == b"evidence"
    assert config.paths.data_dir.resolve() in path.parents
    assert service.list_attachments(
        principal=owner,
        app_id=app_id,
        app_user_id=user.id,
    ) == (attachment,)
    with pytest.raises(AppUserError, match="confirmation"):
        service.delete_attachment(
            principal=owner,
            app_id=app_id,
            attachment_id=attachment.id,
            confirmed=False,
        )
    service.delete_attachment(
        principal=owner,
        app_id=app_id,
        attachment_id=attachment.id,
        confirmed=True,
    )
    assert not path.exists()
    assert any((config.paths.attachments_dir / ".deleted").iterdir())


def test_authentication_setting_requires_stopped_app(tmp_path: Path) -> None:
    database, _config, owner, _other, app_id, _service, _context = setup(tmp_path)
    apps = AppService(database)
    disabled = apps.set_authentication_required(
        principal=owner,
        app_id=app_id,
        required=False,
    )
    assert not disabled.authentication_required
    with database.transaction(immediate=True) as connection:
        connection.execute(
            "UPDATE apps SET observed_state = 'running' WHERE id = ?",
            (app_id,),
        )
    with pytest.raises(AppServiceError, match="stop the app"):
        apps.set_authentication_required(
            principal=owner,
            app_id=app_id,
            required=True,
        )
