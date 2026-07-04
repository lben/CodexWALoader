"""Bound, reauthenticated, rollback-safe administrator factory reset."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from waloader.config import AppConfig
from waloader.db import Database
from waloader.domain import ArchivePurpose, ArchiveScope, Role
from waloader.platform import PlatformAdapter
from waloader.services.auth import PasswordService
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.backups import BackupInfo, BackupService
from waloader.services.caddy import CaddyService
from waloader.services.processes import ProcessManager
from waloader.services.uv import redact_text

FACTORY_RESET_CONFIRMATION = "RESET WALOADER"
FACTORY_RESET_PLAN_MINUTES = 10
_RESET_ITEMS = (
    "waloader.db",
    "apps",
    "attachments",
    "uploads",
    "deleted-apps",
    "logs",
    "tmp",
    "caddy",
)
_MARKER_NAME = ".factory-reset-switch.json"
_STAGE_PREFIX = ".factory-reset-stage-"
_ROLLBACK_PREFIX = ".factory-reset-rollback-"


class FactoryResetError(RuntimeError):
    """Raised when a factory reset cannot safely proceed."""


@dataclass(frozen=True, slots=True)
class FactoryResetPlan:
    plan_id: str
    token: str
    state_generation: int
    created_at: str
    expires_at: str
    protected_until: str
    protection_days: int
    delete_counts: Mapping[str, int]
    delete_paths: tuple[str, ...]
    preserved: tuple[str, ...]
    confirmation_phrase: str = FACTORY_RESET_CONFIRMATION
    controller_must_be_stopped: bool = True


@dataclass(frozen=True, slots=True)
class FactoryResetRequest:
    request_id: str
    plan_id: str
    status: str


@dataclass(frozen=True, slots=True)
class FactoryResetResult:
    request_id: str
    backup: BackupInfo
    protected_until: str
    event_id: str
    bootstrap_required: bool = True


class FactoryResetService:
    """Shared service used by offline CLI and controlled supervisor completion."""

    def __init__(
        self,
        database: Database,
        config: AppConfig,
        platform: PlatformAdapter,
        *,
        passwords: PasswordService | None = None,
        backups: BackupService | None = None,
        processes: ProcessManager | None = None,
        caddy: CaddyService | None = None,
        after_switch: Callable[[str], None] | None = None,
    ) -> None:
        self.database = database
        self.config = config
        self.passwords = passwords or PasswordService()
        self.backups = backups or BackupService(database, config)
        self.processes = processes or ProcessManager(database, platform)
        self.caddy = caddy or CaddyService(database, config, platform)
        self.after_switch = after_switch

    def plan(
        self,
        principal: Principal,
        *,
        password: str,
        now: datetime | None = None,
    ) -> FactoryResetPlan:
        current = _utc(now)
        try:
            self._require_admin_password(principal, password)
        except (AuthorizationError, FactoryResetError):
            self._audit_denied(
                principal.user_id,
                "reauthentication-failed",
            )
            raise
        token = f"frp_{secrets.token_urlsafe(32)}"
        plan_id = uuid.uuid4().hex
        created_at = _time(current)
        expires_at = _time(current + timedelta(minutes=FACTORY_RESET_PLAN_MINUTES))
        protected_until = _time(
            current + timedelta(days=self.config.retention.factory_reset_backup_days)
        )
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE factory_reset_plans
                SET status = 'expired'
                WHERE status = 'pending' AND expires_at <= ?
                """,
                (created_at,),
            )
            generation = _generation(connection)
            counts = _delete_counts(connection)
            connection.execute(
                """
                INSERT INTO factory_reset_plans(
                    id, token_hash, state_generation, requested_by,
                    status, expires_at, created_at
                ) VALUES (?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    plan_id,
                    _token_hash(token),
                    generation + 1,
                    principal.user_id,
                    expires_at,
                    created_at,
                ),
            )
            _insert_audit(
                connection,
                actor_id=principal.user_id,
                action="factory_reset.plan",
                outcome="success",
                target_id=plan_id,
                details={
                    "expires_at": expires_at,
                    "protected_until": protected_until,
                    "delete_counts": counts,
                },
            )
            state_generation = Database.touch_state(connection)
            if state_generation != generation + 1:
                raise FactoryResetError("factory-reset plan generation is inconsistent")
        return FactoryResetPlan(
            plan_id=plan_id,
            token=token,
            state_generation=state_generation,
            created_at=created_at,
            expires_at=expires_at,
            protected_until=protected_until,
            protection_days=self.config.retention.factory_reset_backup_days,
            delete_counts=counts,
            delete_paths=tuple(_RESET_ITEMS[1:]),
            preserved=(
                "verified backup archives",
                "installed WALoader application",
                "static TOML/environment configuration",
                "uv cache",
                "opaque external prerequisite references",
            ),
        )

    def apply(
        self,
        principal: Principal,
        *,
        plan_token: str,
        confirmation: str,
        password: str,
        now: datetime | None = None,
    ) -> FactoryResetResult:
        current = _utc(now)
        self._require_controller_stopped(current)
        request = self._authorize_request(
            principal,
            plan_token=plan_token,
            confirmation=confirmation,
            password=password,
            now=current,
        )
        return self.complete_request(request.request_id, now=current)

    def request_online(
        self,
        principal: Principal,
        *,
        plan_token: str,
        confirmation: str,
        password: str,
        now: datetime | None = None,
    ) -> FactoryResetRequest:
        current = _utc(now)
        if not self._controller_active(current):
            raise FactoryResetError(
                "controlled factory reset requires the WALoader supervisor"
            )
        return self._authorize_request(
            principal,
            plan_token=plan_token,
            confirmation=confirmation,
            password=password,
            now=current,
        )

    def complete_request(
        self,
        request_id: str,
        *,
        now: datetime | None = None,
    ) -> FactoryResetResult:
        current = _utc(now)
        self._require_controller_stopped(current)
        self._mark_running(request_id, current)
        protected = current + timedelta(
            days=self.config.retention.factory_reset_backup_days
        )
        backup: BackupInfo | None = None
        try:
            self._preflight_owned_processes()
            backup = self.backups.create(
                name=(
                    f"factory-reset-{current.strftime('%Y%m%dT%H%M%SZ')}-"
                    f"{request_id[:8]}"
                ),
                purpose=ArchivePurpose.FACTORY_RESET,
                protected_until=protected,
            )
            verified = self.backups.verify(backup.name)
            if (
                verified.scope is not ArchiveScope.FULL
                or verified.purpose is not ArchivePurpose.FACTORY_RESET
                or verified.protected_until != _time(protected)
            ):
                raise FactoryResetError(
                    "mandatory factory-reset backup verification failed"
                )
            self._stop_owned_processes()
            event_id = uuid.uuid4().hex
            self._stage_and_switch(
                request_id=request_id,
                backup=verified,
                event_id=event_id,
                protected_until=_time(protected),
            )
            return FactoryResetResult(
                request_id=request_id,
                backup=verified,
                protected_until=_time(protected),
                event_id=event_id,
            )
        except BaseException as exc:
            self._record_failure(
                request_id,
                backup=backup,
                protected_until=_time(protected),
                error=exc,
            )
            raise

    def next_pending_request(self) -> FactoryResetRequest | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT id, plan_id, status
                FROM factory_reset_requests
                WHERE status = 'pending'
                ORDER BY created_at, id
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        return FactoryResetRequest(
            request_id=str(row["id"]),
            plan_id=str(row["plan_id"]),
            status=str(row["status"]),
        )

    def _authorize_request(
        self,
        principal: Principal,
        *,
        plan_token: str,
        confirmation: str,
        password: str,
        now: datetime,
    ) -> FactoryResetRequest:
        plan = self._peek_plan(principal, plan_token)
        if confirmation != FACTORY_RESET_CONFIRMATION:
            self._audit_denied(
                principal.user_id,
                "confirmation-mismatch",
                plan_id=plan["id"],
            )
            raise FactoryResetError(
                f'factory reset requires exact confirmation "{FACTORY_RESET_CONFIRMATION}"'
            )
        try:
            self._require_admin_password(principal, password)
        except (AuthorizationError, FactoryResetError):
            self._audit_denied(
                principal.user_id,
                "reauthentication-failed",
                plan_id=plan["id"],
            )
            raise
        request_id = uuid.uuid4().hex
        now_text = _time(now)
        denied: str | None = None
        with self.database.transaction(immediate=True) as connection:
            row = connection.execute(
                """
                SELECT id, state_generation, requested_by, status, expires_at
                FROM factory_reset_plans
                WHERE id = ? AND token_hash = ?
                """,
                (plan["id"], _token_hash(plan_token)),
            ).fetchone()
            if row is None or int(row["requested_by"]) != principal.user_id:
                raise FactoryResetError("factory-reset plan token is invalid")
            if row["status"] != "pending":
                raise FactoryResetError("factory-reset plan is not pending")
            expires = _parse_time(row["expires_at"])
            if expires is None or expires <= now:
                connection.execute(
                    "UPDATE factory_reset_plans SET status = 'expired' WHERE id = ?",
                    (row["id"],),
                )
                _insert_audit(
                    connection,
                    actor_id=principal.user_id,
                    action="factory_reset.confirm",
                    outcome="denied",
                    target_id=str(row["id"]),
                    details={"reason": "expired-plan"},
                )
                Database.touch_state(connection)
                denied = "factory-reset plan has expired"
            elif _generation(connection) != int(row["state_generation"]):
                connection.execute(
                    "UPDATE factory_reset_plans SET status = 'cancelled' WHERE id = ?",
                    (row["id"],),
                )
                _insert_audit(
                    connection,
                    actor_id=principal.user_id,
                    action="factory_reset.confirm",
                    outcome="denied",
                    target_id=str(row["id"]),
                    details={"reason": "stale-plan"},
                )
                Database.touch_state(connection)
                denied = "factory-reset plan is stale because state changed"
            else:
                connection.execute(
                    """
                    UPDATE factory_reset_plans
                    SET status = 'consumed', consumed_at = ?
                    WHERE id = ?
                    """,
                    (now_text, row["id"]),
                )
                connection.execute(
                    """
                    INSERT INTO factory_reset_requests(
                        id, plan_id, requested_by, status, created_at
                    ) VALUES (?, ?, ?, 'pending', ?)
                    """,
                    (request_id, row["id"], principal.user_id, now_text),
                )
                _insert_audit(
                    connection,
                    actor_id=principal.user_id,
                    action="factory_reset.confirm",
                    outcome="success",
                    target_id=request_id,
                    details={"plan_id": str(row["id"])},
                )
                Database.touch_state(connection)
        if denied is not None:
            raise FactoryResetError(denied)
        return FactoryResetRequest(request_id, str(plan["id"]), "pending")

    def _peek_plan(
        self,
        principal: Principal,
        plan_token: str,
    ) -> sqlite3.Row:
        if principal.role is not Role.ADMIN:
            self._audit_denied(principal.user_id, "administrator-required")
            raise AuthorizationError("administrator access is required")
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT id, requested_by, status
                FROM factory_reset_plans
                WHERE token_hash = ?
                """,
                (_token_hash(plan_token),),
            ).fetchone()
        if (
            row is None
            or int(row["requested_by"]) != principal.user_id
            or row["status"] != "pending"
        ):
            self._audit_denied(principal.user_id, "invalid-plan")
            raise FactoryResetError("factory-reset plan token is invalid or consumed")
        return cast(sqlite3.Row, row)

    def _require_admin_password(
        self,
        principal: Principal,
        password: str,
    ) -> None:
        if principal.role is not Role.ADMIN:
            self._audit_denied(principal.user_id, "administrator-required")
            raise AuthorizationError("administrator access is required")
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT role, active, password_hash
                FROM users WHERE id = ?
                """,
                (principal.user_id,),
            ).fetchone()
        if (
            row is None
            or row["role"] != Role.ADMIN.value
            or not bool(row["active"])
            or not self.passwords.verify(str(row["password_hash"]), password)
        ):
            raise FactoryResetError("administrator reauthentication failed")

    def _mark_running(self, request_id: str, now: datetime) -> None:
        with self.database.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE factory_reset_requests
                SET status = 'running', started_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (_time(now), request_id),
            )
            if cursor.rowcount != 1:
                raise FactoryResetError("factory-reset request is not pending")
            Database.touch_state(connection)

    def _preflight_owned_processes(self) -> None:
        with self.database.connect() as connection:
            app_ids = tuple(
                int(row["app_id"])
                for row in connection.execute(
                    """
                    SELECT app_id FROM runtime_processes
                    WHERE pid IS NOT NULL ORDER BY app_id
                    """
                )
            )
        for app_id in app_ids:
            process = self.processes.get(app_id)
            if process is None or not process.identity.matches_live_process():
                raise FactoryResetError(
                    "recorded child process ownership is stale; reconcile first"
                )

    def _stop_owned_processes(self) -> None:
        with self.database.connect() as connection:
            app_rows = tuple(
                (int(row["id"]), str(row["desired_state"]))
                for row in connection.execute(
                    """
                    SELECT id, desired_state FROM apps
                    WHERE id IN (
                        SELECT app_id FROM runtime_processes WHERE pid IS NOT NULL
                    )
                    ORDER BY id
                    """
                )
            )
        for app_id, desired_state in app_rows:
            self.processes.stop(
                app_id,
                timeout=self.config.runtime.stop_timeout_seconds,
            )
            with self.database.transaction(immediate=True) as connection:
                connection.execute(
                    "UPDATE apps SET desired_state = ? WHERE id = ?",
                    (desired_state, app_id),
                )
                Database.touch_state(connection)
        if self.caddy.status() is not None:
            self.caddy.stop(timeout=self.config.runtime.stop_timeout_seconds)
        with self.database.connect() as connection:
            active = int(
                connection.execute(
                    "SELECT COUNT(*) FROM runtime_processes WHERE pid IS NOT NULL"
                ).fetchone()[0]
            )
        if active or self.caddy.status() is not None:
            raise FactoryResetError("WALoader-owned processes did not stop")

    def _stage_and_switch(
        self,
        *,
        request_id: str,
        backup: BackupInfo,
        event_id: str,
        protected_until: str,
    ) -> None:
        reset_id = uuid.uuid4().hex
        stage = self.config.paths.data_dir / f"{_STAGE_PREFIX}{reset_id}"
        rollback = self.config.paths.data_dir / f"{_ROLLBACK_PREFIX}{reset_id}"
        stage.mkdir()
        rollback.mkdir()
        try:
            self._build_fresh_state(
                stage,
                request_id=request_id,
                backup=backup,
                event_id=event_id,
                protected_until=protected_until,
            )
            originals = {
                item: (self.config.paths.data_dir / item).exists()
                for item in _RESET_ITEMS
            }
            marker = {
                "format_version": 1,
                "phase": "switching",
                "stage": stage.name,
                "rollback": rollback.name,
                "originals": originals,
                "request_id": request_id,
            }
            _write_marker(self.config.paths.data_dir, marker)
            with self.database.maintenance():
                _checkpoint_database(self.database)
                for item in _RESET_ITEMS:
                    target = self.config.paths.data_dir / item
                    old = rollback / item
                    replacement = stage / item
                    if target.exists():
                        old.parent.mkdir(parents=True, exist_ok=True)
                        target.replace(old)
                    try:
                        replacement.replace(target)
                    except BaseException:
                        if old.exists():
                            old.replace(target)
                        raise
                    if self.after_switch is not None:
                        self.after_switch(item)
                for suffix in ("-wal", "-shm"):
                    Path(f"{self.config.paths.database_path}{suffix}").unlink(
                        missing_ok=True
                    )
                if self.database.integrity_check() != "ok":
                    raise FactoryResetError(
                        "fresh factory-reset database integrity check failed"
                    )
                with self.database.connect() as connection:
                    counts = connection.execute(
                        """
                        SELECT
                            (SELECT COUNT(*) FROM users),
                            (SELECT COUNT(*) FROM apps)
                        """
                    ).fetchone()
                if counts is None or tuple(counts) != (0, 0):
                    raise FactoryResetError(
                        "fresh factory-reset database contains mutable accounts or apps"
                    )
                self.backups.verify(backup.name)
                marker["phase"] = "committed"
                _write_marker(self.config.paths.data_dir, marker)
        except BaseException:
            recover_interrupted_factory_reset(self.config)
            raise
        finally:
            shutil.rmtree(stage, ignore_errors=True)
            shutil.rmtree(rollback, ignore_errors=True)
            marker_path = self.config.paths.data_dir / _MARKER_NAME
            if marker_path.exists():
                marker_value: dict[str, object] | None
                try:
                    marker_value = _read_marker(self.config.paths.data_dir)
                except FactoryResetError:
                    marker_value = None
                if (
                    marker_value is not None
                    and marker_value.get("phase") == "committed"
                ):
                    marker_path.unlink(missing_ok=True)

    def _build_fresh_state(
        self,
        stage: Path,
        *,
        request_id: str,
        backup: BackupInfo,
        event_id: str,
        protected_until: str,
    ) -> None:
        fresh_database = Database(stage / "waloader.db")
        fresh_database.migrate()
        for item in _RESET_ITEMS[1:]:
            (stage / item).mkdir(parents=True)
        manifest = json.loads(
            (backup.path / "manifest.json").read_text(encoding="utf-8")
        )
        with fresh_database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO backups(
                    backup_name, state_generation, status, manifest_sha256,
                    relative_path, size_bytes, verified_at, archive_id,
                    format_version, purpose, scope, selected_apps_json,
                    includes_app_data, protected_until
                ) VALUES (?, ?, 'valid', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    backup.name,
                    backup.state_generation,
                    str(manifest["manifest_sha256"]),
                    f"backups/{backup.name}",
                    backup.size_bytes,
                    _time(datetime.now(UTC)),
                    backup.archive_id,
                    backup.format_version,
                    backup.purpose.value,
                    backup.scope.value,
                    json.dumps(list(backup.selected_apps), separators=(",", ":")),
                    backup.includes_app_data,
                    protected_until,
                ),
            )
            connection.execute(
                """
                INSERT INTO factory_reset_requests(
                    id, plan_id, requested_by, status, result_json,
                    created_at, started_at, completed_at
                ) VALUES (?, 'consumed-before-reset', NULL, 'completed', ?,
                          ?, ?, ?)
                """,
                (
                    request_id,
                    json.dumps(
                        {
                            "backup_name": backup.name,
                            "bootstrap_required": True,
                        },
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                    _time(datetime.now(UTC)),
                    _time(datetime.now(UTC)),
                    _time(datetime.now(UTC)),
                ),
            )
            connection.execute(
                """
                INSERT INTO factory_reset_events(
                    id, backup_name, protected_until, outcome,
                    details_json, created_at
                ) VALUES (?, ?, ?, 'completed', ?, ?)
                """,
                (
                    event_id,
                    backup.name,
                    protected_until,
                    json.dumps(
                        {
                            "bootstrap_required": True,
                            "recovery": (
                                "Use the protected full backup with restore "
                                "apply if recovery is required."
                            ),
                        },
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                    _time(datetime.now(UTC)),
                ),
            )
            _insert_audit(
                connection,
                actor_id=None,
                action="factory_reset.complete",
                outcome="success",
                target_id=request_id,
                details={
                    "backup_name": backup.name,
                    "bootstrap_required": True,
                },
            )
            Database.touch_state(connection)
        _checkpoint_database(fresh_database)

    def _record_failure(
        self,
        request_id: str,
        *,
        backup: BackupInfo | None,
        protected_until: str,
        error: BaseException,
    ) -> None:
        if not self.config.paths.database_path.is_file():
            return
        try:
            if self.database.integrity_check() != "ok":
                return
            safe_error = redact_text(str(error))[:2000]
            with self.database.transaction(immediate=True) as connection:
                connection.execute(
                    """
                    UPDATE factory_reset_requests
                    SET status = 'failed', result_json = ?,
                        completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ? AND status IN ('pending', 'running')
                    """,
                    (
                        json.dumps(
                            {"error": safe_error},
                            separators=(",", ":"),
                            sort_keys=True,
                        ),
                        request_id,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO factory_reset_events(
                        id, backup_name, protected_until, outcome, details_json
                    ) VALUES (?, ?, ?, 'failed', ?)
                    """,
                    (
                        uuid.uuid4().hex,
                        backup.name if backup is not None else "",
                        protected_until,
                        json.dumps(
                            {"error": safe_error},
                            separators=(",", ":"),
                            sort_keys=True,
                        ),
                    ),
                )
                _insert_audit(
                    connection,
                    actor_id=None,
                    action="factory_reset.complete",
                    outcome="failure",
                    target_id=request_id,
                    details={"error": safe_error},
                )
                Database.touch_state(connection)
        except (OSError, sqlite3.Error):
            return

    def _require_controller_stopped(self, now: datetime) -> None:
        if self._controller_active(now):
            raise FactoryResetError(
                "controller must be stopped before offline factory reset"
            )

    def _controller_active(self, now: datetime) -> bool:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT expires_at FROM controller_leases
                WHERE name = 'controller'
                """
            ).fetchone()
        expiry = _parse_time(row["expires_at"]) if row is not None else None
        return expiry is not None and expiry > now

    def _audit_denied(
        self,
        actor_id: int | None,
        reason: str,
        *,
        plan_id: object = "",
    ) -> None:
        try:
            with self.database.transaction(immediate=True) as connection:
                _insert_audit(
                    connection,
                    actor_id=actor_id,
                    action="factory_reset.authorize",
                    outcome="denied",
                    target_id=str(plan_id),
                    details={"reason": reason},
                )
                # Denied operational evidence must not invalidate an otherwise
                # unchanged bound plan.
        except sqlite3.Error:
            return


def recover_interrupted_factory_reset(config: AppConfig) -> bool:
    """Resolve a durable reset switch journal before opening SQLite."""
    marker_path = config.paths.data_dir / _MARKER_NAME
    if not marker_path.exists():
        return False
    marker = _read_marker(config.paths.data_dir)
    stage = config.paths.data_dir / str(marker["stage"])
    rollback = config.paths.data_dir / str(marker["rollback"])
    phase = marker["phase"]
    originals = cast(dict[str, bool], marker["originals"])
    if phase == "committed":
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(rollback, ignore_errors=True)
        marker_path.unlink(missing_ok=True)
        return True
    for item in reversed(_RESET_ITEMS):
        target = config.paths.data_dir / item
        old = rollback / item
        replacement = stage / item
        if item == "waloader.db":
            for suffix in ("-wal", "-shm"):
                Path(f"{target}{suffix}").unlink(missing_ok=True)
        if old.exists():
            _remove_path(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            old.replace(target)
        elif originals[item] is False and not replacement.exists():
            _remove_path(target)
    shutil.rmtree(stage, ignore_errors=True)
    shutil.rmtree(rollback, ignore_errors=True)
    marker_path.unlink(missing_ok=True)
    return True


def _read_marker(data_dir: Path) -> dict[str, object]:
    path = data_dir / _MARKER_NAME
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise FactoryResetError("factory-reset recovery marker is unreadable") from exc
    if (
        not isinstance(value, dict)
        or set(value)
        != {
            "format_version",
            "phase",
            "stage",
            "rollback",
            "originals",
            "request_id",
        }
        or value["format_version"] != 1
        or value["phase"] not in {"switching", "committed"}
        or not isinstance(value["stage"], str)
        or not str(value["stage"]).startswith(_STAGE_PREFIX)
        or "/" in str(value["stage"])
        or "\\" in str(value["stage"])
        or not isinstance(value["rollback"], str)
        or not str(value["rollback"]).startswith(_ROLLBACK_PREFIX)
        or "/" in str(value["rollback"])
        or "\\" in str(value["rollback"])
        or not isinstance(value["request_id"], str)
        or not isinstance(value["originals"], dict)
        or set(value["originals"]) != set(_RESET_ITEMS)
        or not all(isinstance(item, bool) for item in value["originals"].values())
    ):
        raise FactoryResetError("factory-reset recovery marker is invalid")
    return value


def _write_marker(data_dir: Path, value: Mapping[str, object]) -> None:
    path = data_dir / _MARKER_NAME
    temporary = data_dir / f"{_MARKER_NAME}.tmp"
    payload = json.dumps(value, indent=2, sort_keys=True) + "\n"
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        0o600,
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _checkpoint_database(database: Database) -> None:
    with database.connect() as connection:
        row = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if row is None or int(row[0]) != 0:
            raise FactoryResetError("database WAL checkpoint failed")
    for suffix in ("-wal", "-shm"):
        Path(f"{database.path}{suffix}").unlink(missing_ok=True)


def _generation(connection: sqlite3.Connection) -> int:
    row = connection.execute(
        "SELECT value FROM state_meta WHERE key = 'generation'"
    ).fetchone()
    if row is None:
        raise FactoryResetError("state generation is missing")
    return int(row[0])


def _delete_counts(connection: sqlite3.Connection) -> dict[str, int]:
    tables = {
        "platform_users": "users",
        "apps": "apps",
        "app_versions": "app_versions",
        "dataset_versions": "dataset_versions",
        "app_users": "app_users",
        "attachments": "user_attachments",
        "audit_events": "audit_events",
    }
    return {
        label: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for label, table in tables.items()
    }


def _insert_audit(
    connection: sqlite3.Connection,
    *,
    actor_id: int | None,
    action: str,
    outcome: str,
    target_id: str,
    details: Mapping[str, object],
) -> None:
    connection.execute(
        """
        INSERT INTO audit_events(
            actor_id, action, target_type, target_id, outcome, details_json
        ) VALUES (?, ?, 'factory-reset', ?, ?, ?)
        """,
        (
            actor_id,
            action,
            target_id,
            outcome,
            json.dumps(dict(details), separators=(",", ":"), sort_keys=True),
        ),
    )


def _utc(value: datetime | None) -> datetime:
    return (value or datetime.now(UTC)).astimezone(UTC)


def _time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _token_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
