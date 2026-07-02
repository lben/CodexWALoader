"""SQLite connection, migration, and repository APIs."""

from waloader.db.core import Database, DatabaseError, MigrationStatus
from waloader.db.repositories import (
    AppRepository,
    AuditRepository,
    FirstAdminExistsError,
    SettingsRepository,
    UserRepository,
)

__all__ = [
    "AppRepository",
    "AuditRepository",
    "Database",
    "DatabaseError",
    "FirstAdminExistsError",
    "MigrationStatus",
    "SettingsRepository",
    "UserRepository",
]
