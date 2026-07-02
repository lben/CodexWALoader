from __future__ import annotations

from pathlib import Path

from argon2 import PasswordHasher
from waloader_sdk.auth import authenticate_app_user
from waloader_sdk.context import RuntimeContext

from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role


def test_app_authentication_is_scoped_by_immutable_context(tmp_path: Path) -> None:
    database = Database(tmp_path / "waloader.db")
    database.migrate()
    users = UserRepository(database)
    owner = users.create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="platform-hash",
    )
    apps = AppRepository(database)
    first = apps.create(owner_id=owner.id, name="First", slug="first")
    second = apps.create(owner_id=owner.id, name="Second", slug="second")
    password_hash = PasswordHasher(
        time_cost=1,
        memory_cost=8192,
        parallelism=1,
    ).hash("a child user password")
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            INSERT INTO app_users(app_id, username, email, password_hash)
            VALUES (?, 'alice', 'alice@example.test', ?)
            """,
            (second.id, password_hash),
        )

    source = tmp_path / "source"
    source.mkdir()
    entrypoint = source / "app.py"
    entrypoint.write_text("pass\n", encoding="utf-8")
    first_context = RuntimeContext(
        app_id=first.id,
        app_slug=first.slug,
        version=1,
        source_dir=source,
        entrypoint=entrypoint,
        database_path=database.path,
        authentication_required=True,
    )
    second_context = RuntimeContext(
        app_id=second.id,
        app_slug=second.slug,
        version=1,
        source_dir=source,
        entrypoint=entrypoint,
        database_path=database.path,
        authentication_required=True,
    )
    assert (
        authenticate_app_user(
            first_context,
            "alice",
            "a child user password",
        )
        is None
    )
    result = authenticate_app_user(
        second_context,
        "ALICE",
        "a child user password",
    )
    assert result is not None
    assert result.username == "alice"
