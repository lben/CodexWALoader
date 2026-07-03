"""Single-writer controller built on a file lock and database lease."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from waloader.config import AppConfig
from waloader.db import Database
from waloader.domain import RuntimeState
from waloader.platform import InstanceLock, LockUnavailable
from waloader.services.maintenance import MaintenanceService
from waloader.services.notifications import CrashNotificationService
from waloader.services.processes import ProcessManager


class ControllerAlreadyRunning(RuntimeError):
    """Raised when a live controller owns the lock or lease."""


@dataclass(frozen=True, slots=True)
class RuntimeCommand:
    id: int
    idempotency_key: str
    app_id: int | None
    command: str
    payload: dict[str, object]


class RuntimeCommandService:
    def __init__(self, database: Database) -> None:
        self.database = database

    def enqueue(
        self,
        *,
        idempotency_key: str,
        command: str,
        app_id: int | None,
        requested_by: int | None,
        payload: dict[str, object] | None = None,
    ) -> int:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO runtime_commands(
                    idempotency_key, app_id, command, payload_json, requested_by
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(idempotency_key) DO NOTHING
                """,
                (
                    idempotency_key,
                    app_id,
                    command,
                    json.dumps(payload or {}, separators=(",", ":"), sort_keys=True),
                    requested_by,
                ),
            )
            row = connection.execute(
                "SELECT id FROM runtime_commands WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            Database.touch_state(connection)
        return int(row["id"])

    def claim_next(self) -> RuntimeCommand | None:
        with self.database.transaction(immediate=True) as connection:
            row = connection.execute(
                """
                SELECT id, idempotency_key, app_id, command, payload_json
                FROM runtime_commands WHERE status = 'pending'
                ORDER BY id LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE runtime_commands
                SET status = 'running',
                    started_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ? AND status = 'pending'
                """,
                (row["id"],),
            )
            Database.touch_state(connection)
        return RuntimeCommand(
            id=int(row["id"]),
            idempotency_key=str(row["idempotency_key"]),
            app_id=int(row["app_id"]) if row["app_id"] is not None else None,
            command=str(row["command"]),
            payload=json.loads(row["payload_json"]),
        )

    def complete(
        self,
        command_id: int,
        *,
        success: bool,
        result: dict[str, object],
    ) -> None:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE runtime_commands
                SET status = ?, result_json = ?,
                    completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (
                    "completed" if success else "failed",
                    json.dumps(result, separators=(",", ":"), sort_keys=True),
                    command_id,
                ),
            )
            Database.touch_state(connection)


class Controller:
    """Own runtime state, reconcile PIDs, and execute idempotent commands."""

    def __init__(
        self,
        database: Database,
        config: AppConfig,
        processes: ProcessManager,
        handlers: dict[str, Callable[[RuntimeCommand], dict[str, object]]]
        | None = None,
        notifications: CrashNotificationService | None = None,
        maintenance: MaintenanceService | None = None,
    ) -> None:
        self.database = database
        self.config = config
        self.processes = processes
        self.commands = RuntimeCommandService(database)
        self.owner_id = uuid.uuid4().hex
        self.lock = InstanceLock(config.paths.data_dir / "controller.lock")
        self.handlers = handlers or {}
        self.notifications = notifications
        self.maintenance = maintenance
        self._started = False

    def start(self) -> None:
        try:
            self.lock.acquire()
        except LockUnavailable as exc:
            raise ControllerAlreadyRunning(str(exc)) from exc
        try:
            self._acquire_lease()
        except BaseException:
            self.lock.release()
            raise
        self._started = True

    def close(self) -> None:
        if self._started:
            with self.database.transaction(immediate=True) as connection:
                connection.execute(
                    "DELETE FROM controller_leases WHERE name = 'controller' "
                    "AND owner_id = ?",
                    (self.owner_id,),
                )
            self.lock.release()
            self._started = False

    def heartbeat(self) -> None:
        if not self._started:
            raise RuntimeError("controller is not started")
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=self.config.runtime.controller_lease_seconds)
        with self.database.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE controller_leases
                SET heartbeat_at = ?, expires_at = ?
                WHERE name = 'controller' AND owner_id = ?
                """,
                (_time(now), _time(expires), self.owner_id),
            )
            if cursor.rowcount != 1:
                raise ControllerAlreadyRunning("controller lease ownership was lost")

    def run_once(self) -> dict[int, RuntimeState]:
        self.heartbeat()
        previous = self._runtime_states()
        reconciliation = self.processes.reconcile()
        if self.notifications is not None:
            for app_id, current in reconciliation.items():
                prior = previous.get(app_id)
                if prior is not None and prior is not current:
                    self.notifications.observe_transition(app_id, prior, current)
        command = self.commands.claim_next()
        if command is not None:
            handler = self.handlers.get(command.command)
            if handler is None:
                self.commands.complete(
                    command.id,
                    success=False,
                    result={"error": f"unsupported command: {command.command}"},
                )
            else:
                try:
                    result = handler(command)
                except Exception as exc:
                    self.commands.complete(
                        command.id,
                        success=False,
                        result={"error": str(exc)[:2000]},
                    )
                else:
                    self.commands.complete(command.id, success=True, result=result)
        if self.maintenance is not None:
            self.maintenance.run_due()
        return reconciliation

    def _runtime_states(self) -> dict[int, RuntimeState]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT app_id, observed_state FROM runtime_processes
                WHERE pid IS NOT NULL
                """
            ).fetchall()
        return {
            int(row["app_id"]): RuntimeState(str(row["observed_state"])) for row in rows
        }

    def run_forever(self) -> None:
        self.start()
        try:
            while True:
                self.run_once()
                time.sleep(self.config.runtime.command_poll_seconds)
        finally:
            self.close()

    def _acquire_lease(self) -> None:
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=self.config.runtime.controller_lease_seconds)
        with self.database.transaction(immediate=True) as connection:
            row = connection.execute(
                "SELECT owner_id, expires_at FROM controller_leases "
                "WHERE name = 'controller'"
            ).fetchone()
            if row is not None:
                existing_expiry = datetime.fromisoformat(
                    str(row["expires_at"]).replace("Z", "+00:00")
                )
                if existing_expiry > now and row["owner_id"] != self.owner_id:
                    raise ControllerAlreadyRunning("controller database lease is live")
            connection.execute(
                """
                INSERT INTO controller_leases(name, owner_id, heartbeat_at, expires_at)
                VALUES ('controller', ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    owner_id = excluded.owner_id,
                    heartbeat_at = excluded.heartbeat_at,
                    expires_at = excluded.expires_at
                """,
                (self.owner_id, _time(now), _time(expires)),
            )


def _time(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")
