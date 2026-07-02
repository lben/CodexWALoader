"""Central service-layer authorization checks."""

from __future__ import annotations

from dataclasses import dataclass

from waloader.db import Database
from waloader.domain import Role


class AuthorizationError(PermissionError):
    """Raised when a principal cannot perform an operation."""


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: int
    role: Role


class AuthorizationService:
    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def require_admin(principal: Principal | None) -> Principal:
        if principal is None or principal.role is not Role.ADMIN:
            raise AuthorizationError("administrator access is required")
        return principal

    @staticmethod
    def require_authenticated(principal: Principal | None) -> Principal:
        if principal is None:
            raise AuthorizationError("authentication is required")
        return principal

    def require_app_owner(
        self,
        principal: Principal | None,
        app_id: int,
    ) -> Principal:
        authenticated = self.require_authenticated(principal)
        if authenticated.role is Role.ADMIN:
            return authenticated
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT owner_id, deleted_at FROM apps WHERE id = ?",
                (app_id,),
            ).fetchone()
        if (
            row is None
            or row["deleted_at"] is not None
            or int(row["owner_id"]) != authenticated.user_id
        ):
            raise AuthorizationError("app-owner access is required")
        return authenticated
