"""Portable domain models with no UI or operating-system dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class Role(StrEnum):
    ADMIN = "admin"
    APP_OWNER = "app_owner"
    APP_USER = "app_user"


class RuntimeState(StrEnum):
    CREATED = "created"
    STAGING = "staging"
    INSTALLING = "installing"
    TESTING = "testing"
    DEPLOYING = "deploying"
    RUNNING = "running"
    STOPPED = "stopped"
    DEPLOYMENT_FAILED = "deployment_failed"
    FAILED = "failed"
    ROLLBACK_FAILED = "rollback_failed"
    DELETED = "deleted"
    PENDING_DELETE = "pending_delete"


class DesiredState(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"
    DELETED = "deleted"


class ArchiveScope(StrEnum):
    """Logical state categories captured by one portable archive."""

    FULL = "full"
    PLATFORM = "platform"
    APPS = "apps"
    APPS_WITH_DATA = "apps-with-data"


class ArchivePurpose(StrEnum):
    """Why an archive was created."""

    MANUAL = "manual"
    MIGRATION = "migration"
    PRE_RESTORE = "pre-restore"
    FACTORY_RESET = "factory-reset"


class ArchiveImportMode(StrEnum):
    """How verified archive state is applied to a target installation."""

    FULL_REPLACE = "full-replace"
    PLATFORM_REPLACE = "platform-replace"
    APP_MERGE = "app-merge"


@dataclass(frozen=True, slots=True)
class ArchiveSelection:
    """Validated archive scope and optional child-app selection."""

    scope: ArchiveScope
    app_slugs: tuple[str, ...] = ()
    all_apps: bool = False

    def __post_init__(self) -> None:
        normalized = tuple(item.strip() for item in self.app_slugs)
        if normalized != self.app_slugs or any(not item for item in normalized):
            raise ValueError("archive app slugs must be nonempty and trimmed")
        if len({item.casefold() for item in normalized}) != len(normalized):
            raise ValueError("archive app slugs must be unique")
        app_scope = self.scope in {
            ArchiveScope.APPS,
            ArchiveScope.APPS_WITH_DATA,
        }
        if app_scope and self.all_apps == bool(normalized):
            raise ValueError(
                "app archive scope requires either selected apps or all apps"
            )
        if not app_scope and (normalized or self.all_apps):
            raise ValueError("full and platform archive scopes do not select apps")

    @property
    def includes_platform(self) -> bool:
        return self.scope in {ArchiveScope.FULL, ArchiveScope.PLATFORM}

    @property
    def includes_apps(self) -> bool:
        return self.scope is not ArchiveScope.PLATFORM

    @property
    def includes_app_data(self) -> bool:
        return self.scope in {
            ArchiveScope.FULL,
            ArchiveScope.APPS_WITH_DATA,
        }


@dataclass(frozen=True, slots=True)
class ArchiveConflict:
    """One deterministic conflict discovered while planning an import."""

    kind: str
    source_value: str
    target_value: str
    resolution_required: str


@dataclass(frozen=True, slots=True)
class ArchiveImportPlan:
    """Read-only plan produced before a portable archive mutates a target."""

    archive_id: str
    archive_name: str
    manifest_sha256: str
    mode: ArchiveImportMode
    selection: ArchiveSelection
    source_apps: tuple[str, ...]
    required_bytes: int
    replaced_items: tuple[str, ...]
    conflicts: tuple[ArchiveConflict, ...]
    external_prerequisites: tuple[str, ...]
    included_categories: tuple[str, ...] = ()
    target_paths: tuple[str, ...] = ()
    id_remapping: tuple[str, ...] = ()
    unsupported_dependencies: tuple[str, ...] = ()

    @property
    def applicable(self) -> bool:
        return not self.conflicts


@dataclass(frozen=True, slots=True)
class UserRecord:
    id: int
    username: str
    email: str
    role: Role
    active: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AppRecord:
    id: int
    owner_id: int
    name: str
    slug: str
    description: str
    authentication_required: bool
    current_version: int | None
    desired_state: DesiredState
    observed_state: RuntimeState
    allocated_port: int | None
    deleted_at: datetime | None
    hard_delete_after: datetime | None
    created_at: datetime
    updated_at: datetime
