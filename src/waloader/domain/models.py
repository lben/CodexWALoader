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
