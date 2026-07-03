"""Administrator-only platform users, configuration, and operator actions."""

from __future__ import annotations

import platform
import shutil
import sqlite3
import sys
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from waloader import __version__
from waloader.config import DYNAMIC_OVERRIDES, AppConfig, load_config
from waloader.db import (
    AppRepository,
    AuditRepository,
    Database,
    SettingsRepository,
    UserRepository,
)
from waloader.domain import ArchiveSelection, Role, UserRecord
from waloader.platform import PlatformAdapter
from waloader.runtime import RuntimeCommandService
from waloader.services.auth import PasswordService
from waloader.services.authorization import AuthorizationService, Principal
from waloader.services.backups import (
    BackupInfo,
    BackupService,
    RestorePlan,
    RestoreService,
)
from waloader.services.caddy import CaddyService
from waloader.services.health import HealthResult, HealthService
from waloader.services.processes import ProcessManager
from waloader.services.uv import redact_text


class AdministrationError(ValueError):
    """Raised when an administrator action is invalid or unsafe."""


@dataclass(frozen=True, slots=True)
class SettingView:
    key: str
    value: object
    overridden: bool
    restart_required: bool


@dataclass(frozen=True, slots=True)
class ControllerView:
    running: bool
    owner_id: str
    heartbeat_at: str
    expires_at: str
    pending_commands: int
    failed_commands: int


@dataclass(frozen=True, slots=True)
class AdminAppView:
    id: int
    name: str
    slug: str
    owner: str
    desired_state: str
    observed_state: str
    version: int | None
    port: int | None
    last_healthy_at: str
    last_failed_at: str
    failure_reason: str
    deleted: bool


_RESTART_REQUIRED_OVERRIDES = frozenset(
    {
        "caddy.enabled",
        "caddy.public_host",
    }
)


class PlatformUserAdminService:
    """Manage WALoader accounts without exposing password hashes."""

    def __init__(
        self,
        database: Database,
        *,
        passwords: PasswordService | None = None,
    ) -> None:
        self.database = database
        self.passwords = passwords or PasswordService()
        self.users = UserRepository(database)
        self.authorization = AuthorizationService(database)
        self.audit = AuditRepository(database)

    def list(self, principal: Principal) -> tuple[UserRecord, ...]:
        self.authorization.require_admin(principal)
        return self.users.list_all()

    def create(
        self,
        *,
        principal: Principal,
        username: str,
        email: str,
        role: Role,
        password: str,
    ) -> UserRecord:
        self.authorization.require_admin(principal)
        try:
            user = self.users.create(
                username=_identity(username, "username"),
                email=_identity(email, "email"),
                role=role,
                password_hash=self.passwords.hash(password),
            )
        except sqlite3.IntegrityError as exc:
            raise AdministrationError("username or email is already in use") from exc
        self._audit(principal, "platform_user.create", user.id, {"role": role.value})
        return user

    def update(
        self,
        *,
        principal: Principal,
        user_id: int,
        username: str,
        email: str,
        role: Role,
    ) -> UserRecord:
        self.authorization.require_admin(principal)
        current = self.users.get(user_id)
        if current is None:
            raise AdministrationError("platform user does not exist")
        if user_id == principal.user_id and role is not Role.ADMIN:
            raise AdministrationError("you cannot remove your own administrator role")
        if current.role is Role.ADMIN and role is not Role.ADMIN:
            self._require_another_active_admin(user_id)
        try:
            with self.database.transaction(immediate=True) as connection:
                connection.execute(
                    """
                    UPDATE users
                    SET username = ?, email = ?, role = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (
                        _identity(username, "username"),
                        _identity(email, "email"),
                        role.value,
                        user_id,
                    ),
                )
                if role is not current.role:
                    connection.execute(
                        """
                        UPDATE sessions
                        SET revoked_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE user_id = ? AND revoked_at IS NULL
                        """,
                        (user_id,),
                    )
                Database.touch_state(connection)
        except sqlite3.IntegrityError as exc:
            raise AdministrationError("username or email is already in use") from exc
        self._audit(principal, "platform_user.update", user_id, {"role": role.value})
        result = self.users.get(user_id)
        assert result is not None
        return result

    def set_active(
        self,
        *,
        principal: Principal,
        user_id: int,
        active: bool,
    ) -> UserRecord:
        self.authorization.require_admin(principal)
        current = self.users.get(user_id)
        if current is None:
            raise AdministrationError("platform user does not exist")
        if user_id == principal.user_id and not active:
            raise AdministrationError("you cannot deactivate your own account")
        if current.role is Role.ADMIN and not active:
            self._require_another_active_admin(user_id)
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE users SET active = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (active, user_id),
            )
            if not active:
                connection.execute(
                    """
                    UPDATE sessions
                    SET revoked_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE user_id = ? AND revoked_at IS NULL
                    """,
                    (user_id,),
                )
            Database.touch_state(connection)
        self._audit(
            principal,
            "platform_user.activate" if active else "platform_user.deactivate",
            user_id,
        )
        result = self.users.get(user_id)
        assert result is not None
        return result

    def reset_password(
        self,
        *,
        principal: Principal,
        user_id: int,
        new_password: str,
    ) -> None:
        self.authorization.require_admin(principal)
        if self.users.get(user_id) is None:
            raise AdministrationError("platform user does not exist")
        encoded = self.passwords.hash(new_password)
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE users SET password_hash = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (encoded, user_id),
            )
            connection.execute(
                """
                UPDATE sessions
                SET revoked_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE user_id = ? AND revoked_at IS NULL
                """,
                (user_id,),
            )
            Database.touch_state(connection)
        self._audit(principal, "platform_user.password_reset", user_id)

    def _require_another_active_admin(self, user_id: int) -> None:
        with self.database.connect() as connection:
            count = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM users
                    WHERE role = 'admin' AND active = 1 AND id != ?
                    """,
                    (user_id,),
                ).fetchone()[0]
            )
        if not count:
            raise AdministrationError("at least one active administrator is required")

    def _audit(
        self,
        principal: Principal,
        action: str,
        user_id: int,
        details: dict[str, object] | None = None,
    ) -> None:
        self.audit.record(
            actor_id=principal.user_id,
            action=action,
            target_type="user",
            target_id=str(user_id),
            outcome="success",
            details=details,
        )


class ConfigurationAdminService:
    """Validate and persist the allowlisted database configuration layer."""

    def __init__(self, database: Database, config_path: Path | None) -> None:
        self.database = database
        self.config_path = config_path
        self.settings = SettingsRepository(database)
        self.authorization = AuthorizationService(database)
        self.audit = AuditRepository(database)

    def list(
        self,
        principal: Principal,
        effective: AppConfig,
    ) -> tuple[SettingView, ...]:
        self.authorization.require_admin(principal)
        overrides = self.settings.all()
        safe = effective.safe_dict()
        result: list[SettingView] = []
        for key in sorted(DYNAMIC_OVERRIDES):
            section, name = key.split(".", 1)
            section_value = safe[section]
            assert isinstance(section_value, dict)
            result.append(
                SettingView(
                    key=key,
                    value=section_value[name],
                    overridden=key in overrides,
                    restart_required=key in _RESTART_REQUIRED_OVERRIDES,
                )
            )
        return tuple(result)

    def set(self, principal: Principal, key: str, value: object) -> AppConfig:
        self.authorization.require_admin(principal)
        if key not in DYNAMIC_OVERRIDES:
            raise AdministrationError("setting is not database-mutable")
        overrides = self.settings.all()
        overrides[key] = value
        validated = load_config(
            self.config_path,
            database_overrides=overrides,
        )
        self.settings.set(key, value, actor_id=principal.user_id)
        self.audit.record(
            actor_id=principal.user_id,
            action="configuration.set",
            target_type="setting",
            target_id=key,
            outcome="success",
            details={"restart_required": key in _RESTART_REQUIRED_OVERRIDES},
        )
        return validated

    def clear(self, principal: Principal, key: str) -> bool:
        self.authorization.require_admin(principal)
        if key not in DYNAMIC_OVERRIDES:
            raise AdministrationError("setting is not database-mutable")
        changed = self.settings.delete(key)
        self.audit.record(
            actor_id=principal.user_id,
            action="configuration.clear",
            target_type="setting",
            target_id=key,
            outcome="success",
        )
        return changed


class AdminOperationsService:
    """Authorization wrapper for operational status and maintenance services."""

    def __init__(
        self,
        database: Database,
        config: AppConfig,
        platform_adapter: PlatformAdapter,
        *,
        processes: ProcessManager,
        health: HealthService,
        caddy: CaddyService,
        backups: BackupService,
        restores: RestoreService,
    ) -> None:
        self.database = database
        self.config = config
        self.platform_adapter = platform_adapter
        self.processes = processes
        self.health_service = health
        self.caddy = caddy
        self.backups = backups
        self.restores = restores
        self.authorization = AuthorizationService(database)
        self.audit = AuditRepository(database)
        self.apps_repository = AppRepository(database)
        self.commands = RuntimeCommandService(database)

    def controller(self, principal: Principal) -> ControllerView:
        self.authorization.require_admin(principal)
        with self.database.connect() as connection:
            lease = connection.execute(
                """
                SELECT owner_id, heartbeat_at, expires_at
                FROM controller_leases WHERE name = 'controller'
                """
            ).fetchone()
            pending = int(
                connection.execute(
                    "SELECT COUNT(*) FROM runtime_commands WHERE status IN "
                    "('pending', 'running')"
                ).fetchone()[0]
            )
            failed = int(
                connection.execute(
                    "SELECT COUNT(*) FROM runtime_commands WHERE status = 'failed'"
                ).fetchone()[0]
            )
        expires_at = str(lease["expires_at"]) if lease is not None else ""
        expiry = _parse_time(expires_at)
        running = (
            lease is not None and expiry is not None and expiry > datetime.now(UTC)
        )
        return ControllerView(
            running=running,
            owner_id=str(lease["owner_id"]) if lease is not None else "",
            heartbeat_at=str(lease["heartbeat_at"]) if lease is not None else "",
            expires_at=expires_at,
            pending_commands=pending,
            failed_commands=failed,
        )

    def request_reconciliation(self, principal: Principal) -> int:
        self.authorization.require_admin(principal)
        command_id = self.commands.enqueue(
            idempotency_key=f"admin-reconcile-{uuid.uuid4().hex}",
            command="reconcile",
            app_id=None,
            requested_by=principal.user_id,
        )
        self._audit(principal, "controller.reconcile_request")
        return command_id

    def apps(self, principal: Principal) -> tuple[AdminAppView, ...]:
        self.authorization.require_admin(principal)
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT a.id, a.name, a.slug, u.username AS owner,
                       a.desired_state, a.observed_state, a.current_version,
                       a.allocated_port, a.deleted_at, rp.last_healthy_at,
                       rp.last_failed_at, rp.failure_reason
                FROM apps AS a
                JOIN users AS u ON u.id = a.owner_id
                LEFT JOIN runtime_processes AS rp ON rp.app_id = a.id
                ORDER BY a.deleted_at IS NOT NULL, a.name COLLATE NOCASE
                """
            ).fetchall()
        return tuple(
            AdminAppView(
                id=int(row["id"]),
                name=str(row["name"]),
                slug=str(row["slug"]),
                owner=str(row["owner"]),
                desired_state=str(row["desired_state"]),
                observed_state=str(row["observed_state"]),
                version=(
                    int(row["current_version"])
                    if row["current_version"] is not None
                    else None
                ),
                port=(
                    int(row["allocated_port"])
                    if row["allocated_port"] is not None
                    else None
                ),
                last_healthy_at=str(row["last_healthy_at"] or ""),
                last_failed_at=str(row["last_failed_at"] or ""),
                failure_reason=redact_text(str(row["failure_reason"] or "")),
                deleted=row["deleted_at"] is not None,
            )
            for row in rows
        )

    def health(self, principal: Principal, app_id: int) -> HealthResult:
        self.authorization.require_admin(principal)
        app = self.apps_repository.get(app_id)
        if app is None or app.allocated_port is None:
            return HealthResult(
                False,
                False,
                False,
                False,
                "app has no active allocated port",
            )
        base_path = f"apps/{app.slug}" if self.config.caddy.enabled else ""
        return self.health_service.check(
            app.id,
            host="127.0.0.1",
            port=app.allocated_port,
            base_url_path=base_path,
            timeout=self.config.health.timeout_seconds,
        )

    def caddy_status(self, principal: Principal) -> dict[str, object]:
        self.authorization.require_admin(principal)
        identity = self.caddy.status()
        return {
            "enabled": self.config.caddy.enabled,
            "running": identity is not None,
            "pid": identity.pid if identity is not None else None,
            "config_path": str(self.config.paths.caddy_config_path),
        }

    def caddy_render(self, principal: Principal) -> str:
        self.authorization.require_admin(principal)
        return self.caddy.render()

    def caddy_validate(self, principal: Principal) -> None:
        self.authorization.require_admin(principal)
        self.caddy.validate()
        self._audit(principal, "caddy.validate")

    def caddy_reload(self, principal: Principal) -> None:
        self.authorization.require_admin(principal)
        self.caddy.reload()
        self._audit(principal, "caddy.reload")

    def caddy_start(self, principal: Principal) -> int:
        self.authorization.require_admin(principal)
        identity = self.caddy.start()
        self._audit(principal, "caddy.start")
        return identity.pid

    def caddy_stop(self, principal: Principal) -> None:
        self.authorization.require_admin(principal)
        self.caddy.stop(timeout=self.config.runtime.stop_timeout_seconds)
        self._audit(principal, "caddy.stop")

    def backup_list(self, principal: Principal) -> tuple[BackupInfo, ...]:
        self.authorization.require_admin(principal)
        return self.backups.list()

    def backup_create(
        self,
        principal: Principal,
        *,
        selection: ArchiveSelection | None = None,
    ) -> BackupInfo:
        self.authorization.require_admin(principal)
        info = self.backups.create(selection=selection)
        self._audit(
            principal,
            "backup.create",
            target_id=info.name,
            details={
                "scope": info.scope.value,
                "selected_apps": list(info.selected_apps),
                "includes_app_data": info.includes_app_data,
            },
        )
        return info

    def backup_verify(self, principal: Principal, name: str) -> BackupInfo:
        self.authorization.require_admin(principal)
        info = self.backups.verify(name)
        self._audit(principal, "backup.verify", target_id=name)
        return info

    def restore_plan(
        self,
        principal: Principal,
        name: str,
        *,
        owner_map: Mapping[str, str] | None = None,
        slug_map: Mapping[str, str] | None = None,
        name_map: Mapping[str, str] | None = None,
    ) -> RestorePlan:
        self.authorization.require_admin(principal)
        plan = self.restores.plan(
            name,
            owner_map=owner_map,
            slug_map=slug_map,
            name_map=name_map,
        )
        self._audit(
            principal,
            "restore.plan",
            target_id=name,
            details={
                "scope": plan.backup.scope.value,
                "applicable": (
                    plan.import_plan.applicable
                    if plan.import_plan is not None
                    else True
                ),
            },
        )
        return plan

    def diagnostics(self, principal: Principal) -> dict[str, object]:
        self.authorization.require_admin(principal)
        with self.database.connect() as connection:
            integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
            generation = int(
                connection.execute(
                    "SELECT value FROM state_meta WHERE key = 'generation'"
                ).fetchone()[0]
            )
            app_counts = {
                str(row["observed_state"]): int(row["count"])
                for row in connection.execute(
                    """
                    SELECT observed_state, COUNT(*) AS count
                    FROM apps GROUP BY observed_state
                    """
                )
            }
            maintenance_row = connection.execute(
                """
                SELECT last_started_at, last_completed_at, last_status, result_json
                FROM maintenance_jobs WHERE name = 'daily'
                """
            ).fetchone()
        migration = self.database.migration_status()
        disk = shutil.disk_usage(self.config.paths.data_dir)
        return {
            "waloader_version": __version__,
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "platform_adapter": self.platform_adapter.name,
            "database_integrity": integrity,
            "state_generation": generation,
            "migrations_applied": list(migration.applied),
            "migrations_pending": list(migration.pending),
            "data_dir": str(self.config.paths.data_dir),
            "disk_free_bytes": disk.free,
            "app_state_counts": app_counts,
            "controller": _controller_dict(self.controller(principal)),
            "caddy": self.caddy_status(principal),
            "maintenance": (
                {
                    key: (
                        redact_text(str(value))
                        if key == "result_json" and value is not None
                        else value
                    )
                    for key, value in dict(maintenance_row).items()
                }
                if maintenance_row
                else None
            ),
        }

    def recent_audit(
        self,
        principal: Principal,
        *,
        limit: int = 100,
    ) -> tuple[dict[str, object], ...]:
        self.authorization.require_admin(principal)
        bounded = max(1, min(limit, 500))
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT a.id, a.action, a.target_type, a.target_id, a.outcome,
                       a.details_json, a.created_at, u.username AS actor
                FROM audit_events AS a
                LEFT JOIN users AS u ON u.id = a.actor_id
                ORDER BY a.id DESC LIMIT ?
                """,
                (bounded,),
            ).fetchall()
        return tuple(
            {
                "id": int(row["id"]),
                "created_at": str(row["created_at"]),
                "actor": str(row["actor"] or "system"),
                "action": str(row["action"]),
                "target": ":".join(
                    item
                    for item in (str(row["target_type"]), str(row["target_id"]))
                    if item
                ),
                "outcome": str(row["outcome"]),
                "details": redact_text(str(row["details_json"])),
            }
            for row in rows
        )

    def _audit(
        self,
        principal: Principal,
        action: str,
        *,
        target_id: str = "",
        details: dict[str, object] | None = None,
    ) -> None:
        self.audit.record(
            actor_id=principal.user_id,
            action=action,
            target_type="operator",
            target_id=target_id,
            outcome="success",
            details=details,
        )


def _identity(value: str, name: str) -> str:
    result = value.strip()
    if not result:
        raise AdministrationError(f"{name} is required")
    if len(result) > 254:
        raise AdministrationError(f"{name} is too long")
    return result


def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _controller_dict(value: ControllerView) -> dict[str, Any]:
    return {
        "running": value.running,
        "owner_id": value.owner_id,
        "heartbeat_at": value.heartbeat_at,
        "expires_at": value.expires_at,
        "pending_commands": value.pending_commands,
        "failed_commands": value.failed_commands,
    }
