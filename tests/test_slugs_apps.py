from pathlib import Path

import pytest

from waloader.db import Database, UserRepository
from waloader.domain import Role
from waloader.services.apps import AppService, AppServiceError
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.slugs import SlugError, generate_slug


def test_slug_examples_unicode_fallback_and_length() -> None:
    assert generate_slug("Client Positions Dashboard") == "client-positions-dashboard"
    assert generate_slug("P&L Explain 2026!") == "p-l-explain-2026"
    assert generate_slug("é" * 100) == "e" * 60
    assert generate_slug("東京").startswith("app-")
    assert len(generate_slug("word " * 100)) <= 60


def test_reserved_and_empty_slugs() -> None:
    with pytest.raises(SlugError, match="reserved"):
        generate_slug("Admin")
    with pytest.raises(SlugError, match="required"):
        generate_slug(" ")


def test_app_service_enforces_role_and_uniqueness(tmp_path: Path) -> None:
    database = Database(tmp_path / "waloader.db")
    database.migrate()
    users = UserRepository(database)
    owner = users.create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    app_user = users.create(
        username="viewer",
        email="viewer@example.test",
        role=Role.APP_USER,
        password_hash="hash",
    )
    service = AppService(database)
    app = service.create(
        principal=Principal(owner.id, Role.APP_OWNER),
        name="Positions Dashboard",
        authentication_required=True,
    )
    assert app.slug == "positions-dashboard"
    assert app.authentication_required
    assert not service.preview_slug(
        Principal(owner.id, Role.APP_OWNER),
        "Positions Dashboard",
    ).available
    preview = service.preview_slug(
        Principal(owner.id, Role.APP_OWNER),
        "Client P&L",
    )
    assert (preview.slug, preview.available) == ("client-p-l", True)
    with pytest.raises(AppServiceError, match="already taken"):
        service.create(
            principal=Principal(owner.id, Role.APP_OWNER),
            name="Positions Dashboard",
        )
    with pytest.raises(AuthorizationError, match="app-owner"):
        service.create(
            principal=Principal(app_user.id, Role.APP_USER),
            name="Forbidden",
        )
    with pytest.raises(AuthorizationError, match="app-owner"):
        service.preview_slug(
            Principal(app_user.id, Role.APP_USER),
            "Forbidden",
        )
    with pytest.raises(AppServiceError, match="reserved"):
        service.create(
            principal=Principal(owner.id, Role.APP_OWNER),
            name="Admin",
        )
