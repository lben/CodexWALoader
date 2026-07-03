"""App creation and ownership-safe metadata services."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from waloader.db import AppRepository, AuditRepository, Database
from waloader.domain import AppRecord, Role, RuntimeState
from waloader.services.authorization import (
    AuthorizationError,
    AuthorizationService,
    Principal,
)
from waloader.services.slugs import SlugError, generate_slug


class AppServiceError(ValueError):
    """Raised for user-correctable app metadata errors."""


@dataclass(frozen=True, slots=True)
class SlugPreview:
    slug: str
    available: bool


class AppService:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.apps = AppRepository(database)
        self.audit = AuditRepository(database)
        self.authorization = AuthorizationService(database)

    def create(
        self,
        *,
        principal: Principal,
        name: str,
        description: str = "",
        authentication_required: bool = False,
    ) -> AppRecord:
        if principal.role not in {Role.ADMIN, Role.APP_OWNER}:
            raise AuthorizationError("app-owner access is required")
        clean_name = name.strip()
        if not clean_name:
            raise AppServiceError("app name is required")
        try:
            slug = generate_slug(clean_name)
        except SlugError as exc:
            raise AppServiceError(str(exc)) from exc
        try:
            app = self.apps.create(
                owner_id=principal.user_id,
                name=clean_name,
                slug=slug,
                description=description.strip(),
                authentication_required=authentication_required,
            )
        except sqlite3.IntegrityError as exc:
            raise AppServiceError("app name or slug is already taken") from exc
        self.audit.record(
            actor_id=principal.user_id,
            action="app.create",
            target_type="app",
            target_id=str(app.id),
            outcome="success",
            details={"slug": slug},
        )
        return app

    def preview_slug(self, principal: Principal, name: str) -> SlugPreview:
        """Return the deterministic slug and current database availability."""
        if principal.role not in {Role.ADMIN, Role.APP_OWNER}:
            raise AuthorizationError("app-owner access is required")
        clean_name = name.strip()
        if not clean_name:
            raise AppServiceError("app name is required")
        try:
            slug = generate_slug(clean_name)
        except SlugError as exc:
            raise AppServiceError(str(exc)) from exc
        with self.database.connect() as connection:
            collision = connection.execute(
                """
                SELECT 1 FROM apps
                WHERE name = ? COLLATE NOCASE OR slug = ? COLLATE NOCASE
                LIMIT 1
                """,
                (clean_name, slug),
            ).fetchone()
        return SlugPreview(slug=slug, available=collision is None)

    def set_authentication_required(
        self,
        *,
        principal: Principal,
        app_id: int,
        required: bool,
    ) -> AppRecord:
        """Change the mandatory gate only while no child listener is running."""
        self.authorization.require_app_owner(principal, app_id)
        app = self.apps.get(app_id)
        if app is None:
            raise AppServiceError("app does not exist")
        if app.observed_state in {
            RuntimeState.STAGING,
            RuntimeState.INSTALLING,
            RuntimeState.TESTING,
            RuntimeState.DEPLOYING,
            RuntimeState.RUNNING,
        }:
            raise AppServiceError(
                "stop the app before changing its authentication requirement"
            )
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE apps
                SET authentication_required = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (required, app_id),
            )
            Database.touch_state(connection)
        self.audit.record(
            actor_id=principal.user_id,
            action="app.authentication_change",
            target_type="app",
            target_id=str(app_id),
            outcome="success",
            details={"authentication_required": required},
        )
        result = self.apps.get(app_id)
        assert result is not None
        return result
