"""Admin-managed dependency-name approvals."""

from __future__ import annotations

from packaging.utils import canonicalize_name

from waloader.db import AuditRepository, Database
from waloader.services.authorization import AuthorizationService, Principal


class DependencyApprovalService:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.authorization = AuthorizationService(database)
        self.audit = AuditRepository(database)

    def approve(self, principal: Principal, name: str) -> str:
        self.authorization.require_admin(principal)
        normalized = canonicalize_name(name.strip())
        if not normalized:
            raise ValueError("dependency name is required")
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO dependency_approvals(normalized_name, approved_by)
                VALUES (?, ?)
                ON CONFLICT(normalized_name) DO UPDATE SET
                    approved_by = excluded.approved_by,
                    approved_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (normalized, principal.user_id),
            )
            Database.touch_state(connection)
        self.audit.record(
            actor_id=principal.user_id,
            action="dependency.approve",
            target_type="dependency",
            target_id=normalized,
            outcome="success",
        )
        return normalized

    def approved_names(self) -> frozenset[str]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT normalized_name FROM dependency_approvals"
            ).fetchall()
        return frozenset(str(row["normalized_name"]) for row in rows)
