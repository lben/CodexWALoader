"""App creation and ownership-safe metadata services."""

from __future__ import annotations

import sqlite3

from waloader.db import AppRepository, AuditRepository, Database
from waloader.domain import AppRecord, Role
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.slugs import generate_slug


class AppServiceError(ValueError):
    """Raised for user-correctable app metadata errors."""


class AppService:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.apps = AppRepository(database)
        self.audit = AuditRepository(database)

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
        slug = generate_slug(clean_name)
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
