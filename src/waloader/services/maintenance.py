"""App deletion lifecycle, retention, and scheduled maintenance."""

from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from waloader.config import AppConfig
from waloader.db import AuditRepository, Database
from waloader.domain import Role
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.backups import BackupService
from waloader.services.ports import PortAllocator
from waloader.services.processes import ProcessManager


class MaintenanceError(RuntimeError):
    """Raised when lifecycle or retention preconditions are not met."""


@dataclass(frozen=True, slots=True)
class MaintenanceResult:
    backup_created: str | None
    backups_deleted: tuple[str, ...]
    apps_hard_deleted: tuple[int, ...]
    logs_deleted: int


class AppLifecycleService:
    def __init__(
        self,
        database: Database,
        config: AppConfig,
        processes: ProcessManager,
        ports: PortAllocator,
    ) -> None:
        self.database = database
        self.config = config
        self.processes = processes
        self.ports = ports
        self.audit = AuditRepository(database)

    def soft_delete(
        self,
        *,
        principal: Principal,
        app_id: int,
        confirmed: bool,
        now: datetime | None = None,
    ) -> None:
        row = self._authorized_row(principal, app_id, include_deleted=True)
        if row["deleted_at"] is not None:
            return
        if not confirmed:
            raise MaintenanceError("app deletion requires confirmation")
        if self.processes.get(app_id) is not None:
            self.processes.stop(
                app_id,
                timeout=self.config.runtime.stop_timeout_seconds,
            )
        current = (now or datetime.now(UTC)).astimezone(UTC)
        hard_after = current + timedelta(days=self.config.retention.deleted_app_days)
        source = self.config.paths.apps_dir / str(row["slug"])
        archive = self._archive_path(app_id, str(row["slug"]))
        with self.database.maintenance():
            if archive.exists() and source.exists():
                raise MaintenanceError("both active and deleted-app directories exist")
            if not archive.exists() and source.exists():
                archive.parent.mkdir(parents=True, exist_ok=True)
                source.replace(archive)
            elif not archive.exists():
                archive.mkdir(parents=True, exist_ok=False)
            try:
                with self.database.transaction(immediate=True) as connection:
                    cursor = connection.execute(
                        """
                        UPDATE apps
                        SET desired_state = 'deleted', observed_state = 'deleted',
                            deleted_at = ?, hard_delete_after = ?,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ? AND deleted_at IS NULL
                        """,
                        (_time(current), _time(hard_after), app_id),
                    )
                    if cursor.rowcount != 1:
                        raise MaintenanceError("app does not exist")
                    connection.execute(
                        """
                        UPDATE runtime_processes
                        SET pid = NULL, create_time = NULL, executable = '',
                            command_fingerprint = '', observed_state = 'deleted'
                        WHERE app_id = ?
                        """,
                        (app_id,),
                    )
                    Database.touch_state(connection)
            except BaseException:
                if archive.exists():
                    source.parent.mkdir(parents=True, exist_ok=True)
                    archive.replace(source)
                raise
        self._audit(principal.user_id, "app.soft_delete", app_id)

    def restore(
        self,
        *,
        principal: Principal,
        app_id: int,
        confirmed: bool,
    ) -> None:
        row = self._authorized_row(principal, app_id, include_deleted=True)
        if row["deleted_at"] is None:
            return
        if not confirmed:
            raise MaintenanceError("app restore requires confirmation")
        archive = self._archive_path(app_id, str(row["slug"]))
        destination = self.config.paths.apps_dir / str(row["slug"])
        with self.database.maintenance():
            if archive.exists() and destination.exists():
                raise MaintenanceError("both active and deleted-app directories exist")
            if archive.is_dir():
                archive.replace(destination)
            elif not destination.is_dir():
                raise MaintenanceError("deleted-app archive is missing")
            try:
                with self.database.transaction(immediate=True) as connection:
                    connection.execute(
                        """
                        UPDATE apps
                        SET desired_state = 'stopped', observed_state = 'stopped',
                            deleted_at = NULL, hard_delete_after = NULL,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (app_id,),
                    )
                    connection.execute(
                        """
                        UPDATE runtime_processes
                        SET observed_state = 'stopped', failure_reason = ''
                        WHERE app_id = ?
                        """,
                        (app_id,),
                    )
                    Database.touch_state(connection)
            except BaseException:
                destination.replace(archive)
                raise
        self._audit(principal.user_id, "app.restore", app_id)

    def hard_delete(
        self,
        *,
        principal: Principal,
        app_id: int,
        confirmed: bool,
    ) -> bool:
        try:
            row = self._authorized_row(principal, app_id, include_deleted=True)
        except MaintenanceError as exc:
            if str(exc) == "app does not exist":
                for tombstone in self.config.paths.tmp_dir.glob(
                    f"hard-delete-{app_id}-*"
                ):
                    if tombstone.is_dir() and not tombstone.is_symlink():
                        shutil.rmtree(tombstone)
                return False
            raise
        if row["deleted_at"] is None:
            raise MaintenanceError("app must be soft-deleted before hard deletion")
        if not confirmed:
            raise MaintenanceError("hard deletion requires confirmation")
        self._hard_delete_row(app_id, str(row["slug"]))
        self._audit(principal.user_id, "app.hard_delete", app_id)
        return True

    def cleanup_deleted(
        self,
        *,
        now: datetime | None = None,
    ) -> tuple[int, ...]:
        current = _time((now or datetime.now(UTC)).astimezone(UTC))
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT id, slug FROM apps
                WHERE deleted_at IS NOT NULL AND hard_delete_after <= ?
                ORDER BY id
                """,
                (current,),
            ).fetchall()
        deleted: list[int] = []
        for row in rows:
            app_id = int(row["id"])
            self._hard_delete_row(app_id, str(row["slug"]))
            self._audit(None, "app.retention_hard_delete", app_id)
            deleted.append(app_id)
        return tuple(deleted)

    def _hard_delete_row(self, app_id: int, slug: str) -> None:
        archive = self._archive_path(app_id, slug)
        tombstone = self.config.paths.tmp_dir / f"hard-delete-{app_id}-{slug}"
        with self.database.maintenance():
            if archive.exists() and tombstone.exists():
                raise MaintenanceError(
                    "both deleted-app archive and hard-delete tombstone exist"
                )
            if archive.exists():
                tombstone.parent.mkdir(parents=True, exist_ok=True)
                archive.replace(tombstone)
            try:
                with self.database.transaction(immediate=True) as connection:
                    connection.execute(
                        "DELETE FROM port_reservations WHERE app_id = ?",
                        (app_id,),
                    )
                    cursor = connection.execute(
                        "DELETE FROM apps WHERE id = ? AND deleted_at IS NOT NULL",
                        (app_id,),
                    )
                    if cursor.rowcount not in {0, 1}:
                        raise MaintenanceError("hard deletion affected multiple apps")
                    Database.touch_state(connection)
            except BaseException:
                if tombstone.exists():
                    tombstone.replace(archive)
                raise
        shutil.rmtree(tombstone, ignore_errors=True)

    def _authorized_row(
        self,
        principal: Principal,
        app_id: int,
        *,
        include_deleted: bool,
    ) -> sqlite3.Row:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT id, owner_id, slug, deleted_at FROM apps WHERE id = ?",
                (app_id,),
            ).fetchone()
        if row is None or (row["deleted_at"] is not None and not include_deleted):
            raise MaintenanceError("app does not exist")
        if (
            principal.role is not Role.ADMIN
            and int(row["owner_id"]) != principal.user_id
        ):
            raise AuthorizationError("app-owner access is required")
        return cast(sqlite3.Row, row)

    def _archive_path(self, app_id: int, slug: str) -> Path:
        return self.config.paths.deleted_apps_dir / f"{app_id}-{slug}"

    def _audit(self, actor_id: int | None, action: str, app_id: int) -> None:
        self.audit.record(
            actor_id=actor_id,
            action=action,
            target_type="app",
            target_id=str(app_id),
            outcome="success",
        )


class MaintenanceService:
    def __init__(
        self,
        database: Database,
        config: AppConfig,
        backups: BackupService,
        apps: AppLifecycleService,
    ) -> None:
        self.database = database
        self.config = config
        self.backups = backups
        self.apps = apps

    def run_due(
        self,
        *,
        now: datetime | None = None,
        force: bool = False,
    ) -> MaintenanceResult | None:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT last_completed_at FROM maintenance_jobs WHERE name = 'daily'"
            ).fetchone()
        last = _parse_time(row["last_completed_at"]) if row is not None else None
        interval = timedelta(hours=self.config.retention.backup_interval_hours)
        if not force and last is not None and current - last < interval:
            return None
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO maintenance_jobs(name, last_started_at, last_status)
                VALUES ('daily', ?, 'running')
                ON CONFLICT(name) DO UPDATE SET
                    last_started_at = excluded.last_started_at,
                    last_status = 'running'
                """,
                (_time(current),),
            )
        try:
            backup = self.backups.create_if_changed()
            backups_deleted = self.backups.apply_retention(now=current)
            apps_deleted = self.apps.cleanup_deleted(now=current)
            logs_deleted = self._cleanup_logs(current)
            result = MaintenanceResult(
                backup_created=backup.name if backup is not None else None,
                backups_deleted=backups_deleted,
                apps_hard_deleted=apps_deleted,
                logs_deleted=logs_deleted,
            )
        except BaseException as exc:
            self._finish("failed", {"error": str(exc)[:1000]}, current)
            raise
        self._finish(
            "success",
            {
                "backup_created": result.backup_created,
                "backups_deleted": list(result.backups_deleted),
                "apps_hard_deleted": list(result.apps_hard_deleted),
                "logs_deleted": result.logs_deleted,
            },
            current,
        )
        return result

    def _cleanup_logs(self, now: datetime) -> int:
        cutoff = now - timedelta(days=self.config.retention.log_days)
        deleted = 0
        for path in self.config.paths.logs_dir.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
            if modified <= cutoff:
                path.unlink()
                deleted += 1
        return deleted

    def _finish(
        self,
        status: str,
        result: dict[str, object],
        completed: datetime,
    ) -> None:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE maintenance_jobs
                SET last_completed_at = ?, last_status = ?, result_json = ?
                WHERE name = 'daily'
                """,
                (
                    _time(completed),
                    status,
                    json.dumps(result, separators=(",", ":"), sort_keys=True),
                ),
            )


def _time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
