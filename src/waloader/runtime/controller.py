"""Single-writer controller built on a file lock and database lease."""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from waloader.config import AppConfig
from waloader.db import Database
from waloader.domain import RuntimeState
from waloader.platform import InstanceLock, LockUnavailable
from waloader.services.health import HealthService
from waloader.services.maintenance import MaintenanceService
from waloader.services.notifications import CrashNotificationService
from waloader.services.processes import ProcessManager
from waloader.services.uv import redact_text


class ControllerAlreadyRunning(RuntimeError):
    """Raised when a live controller owns the lock or lease."""


class RuntimeCommandError(RuntimeError):
    """Raised when a queued controller command cannot complete."""


class RuntimeCommandUnavailable(RuntimeCommandError):
    """Raised when no live controller can accept an interactive request."""


class RuntimeCommandFailed(RuntimeCommandError):
    """Raised when the controller records a failed command."""


class RuntimeCommandTimeout(RuntimeCommandError):
    """Raised when a command does not finish within its caller timeout."""


@dataclass(frozen=True, slots=True)
class RuntimeCommand:
    id: int
    idempotency_key: str
    app_id: int | None
    command: str
    payload: dict[str, object]
    requested_by: int | None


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
        require_live_controller: bool = False,
    ) -> int:
        encoded_payload = json.dumps(
            payload or {},
            separators=(",", ":"),
            sort_keys=True,
        )
        with self.database.transaction(immediate=True) as connection:
            if require_live_controller:
                lease = connection.execute(
                    "SELECT expires_at FROM controller_leases WHERE name = 'controller'"
                ).fetchone()
                expiry = _parse_time(lease["expires_at"]) if lease is not None else None
                if expiry is None or expiry <= datetime.now(UTC):
                    raise RuntimeCommandUnavailable(
                        "the WALoader controller is not running; "
                        "start it with `waloader serve`"
                    )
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
                    encoded_payload,
                    requested_by,
                ),
            )
            row = connection.execute(
                """
                SELECT id, app_id, command, payload_json, requested_by
                FROM runtime_commands WHERE idempotency_key = ?
                """,
                (idempotency_key,),
            ).fetchone()
            if (
                row["app_id"] != app_id
                or str(row["command"]) != command
                or str(row["payload_json"]) != encoded_payload
                or row["requested_by"] != requested_by
            ):
                raise RuntimeCommandError(
                    "idempotency key was reused for a different runtime command"
                )
            Database.touch_state(connection)
        return int(row["id"])

    def wait(
        self,
        command_id: int,
        *,
        timeout_seconds: float,
        poll_seconds: float,
    ) -> dict[str, object]:
        """Wait for one interactive command and return its structured result."""
        deadline = time.monotonic() + timeout_seconds
        while True:
            with self.database.connect() as connection:
                row = connection.execute(
                    "SELECT status, result_json FROM runtime_commands WHERE id = ?",
                    (command_id,),
                ).fetchone()
            if row is None:
                raise RuntimeCommandError("runtime command does not exist")
            status = str(row["status"])
            raw_result = row["result_json"]
            result = json.loads(str(raw_result)) if raw_result is not None else {}
            if not isinstance(result, dict):
                raise RuntimeCommandError("runtime command result is invalid")
            if status == "completed":
                return result
            if status == "failed":
                message = result.get("error", "runtime command failed")
                raise RuntimeCommandFailed(redact_text(str(message)))
            if time.monotonic() >= deadline:
                raise RuntimeCommandTimeout(
                    f"runtime command {command_id} did not finish within "
                    f"{timeout_seconds:g} seconds"
                )
            time.sleep(poll_seconds)

    def claim_next(self) -> RuntimeCommand | None:
        with self.database.transaction(immediate=True) as connection:
            row = connection.execute(
                """
                SELECT id, idempotency_key, app_id, command, payload_json,
                       requested_by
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
            requested_by=(
                int(row["requested_by"]) if row["requested_by"] is not None else None
            ),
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
        health: HealthService | None = None,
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
        self.health = health or HealthService(processes)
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
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE runtime_commands
                SET status = 'pending', started_at = NULL
                WHERE status = 'running'
                """
            )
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
        health_transitions = self._run_due_health_checks()
        if self.notifications is not None:
            for app_id, (prior, current) in health_transitions.items():
                reconciliation[app_id] = current
                if prior is not current:
                    self.notifications.observe_transition(app_id, prior, current)
        else:
            for app_id, (_prior, current) in health_transitions.items():
                reconciliation[app_id] = current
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
                    result = self._run_handler(handler, command)
                except Exception as exc:
                    self.commands.complete(
                        command.id,
                        success=False,
                        result={"error": redact_text(str(exc))[:2000]},
                    )
                else:
                    self.commands.complete(command.id, success=True, result=result)
        if self.maintenance is not None:
            self.maintenance.run_due()
        return reconciliation

    def _run_handler(
        self,
        handler: Callable[[RuntimeCommand], dict[str, object]],
        command: RuntimeCommand,
    ) -> dict[str, object]:
        """Renew the short crash-detection lease while a command is busy."""
        stopped = threading.Event()
        heartbeat_errors: list[Exception] = []
        interval = max(self.config.runtime.controller_lease_seconds / 3, 0.1)

        def renew() -> None:
            while not stopped.wait(interval):
                try:
                    self.heartbeat()
                except Exception as exc:
                    heartbeat_errors.append(exc)
                    return

        thread = threading.Thread(
            target=renew,
            name="waloader-controller-heartbeat",
            daemon=True,
        )
        thread.start()
        try:
            result = handler(command)
        finally:
            stopped.set()
            thread.join()
        if heartbeat_errors:
            raise heartbeat_errors[0]
        return result

    def _run_due_health_checks(
        self,
    ) -> dict[int, tuple[RuntimeState, RuntimeState]]:
        now = datetime.now(UTC)
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT rp.app_id, rp.port, rp.observed_state,
                       rp.health_failure_count, rp.last_health_check_at, a.slug
                FROM runtime_processes AS rp
                JOIN apps AS a ON a.id = rp.app_id
                WHERE rp.pid IS NOT NULL AND rp.observed_state = 'running'
                  AND a.deleted_at IS NULL
                ORDER BY rp.app_id
                """
            ).fetchall()
        transitions: dict[int, tuple[RuntimeState, RuntimeState]] = {}
        interval = timedelta(seconds=self.config.health.interval_seconds)
        for row in rows:
            last_check = _parse_time(row["last_health_check_at"])
            if last_check is not None and now - last_check < interval:
                continue
            app_id = int(row["app_id"])
            prior = RuntimeState(str(row["observed_state"]))
            base_path = f"apps/{row['slug']}" if self.config.caddy.enabled else ""
            result = self.health.check(
                app_id,
                host="127.0.0.1",
                port=int(row["port"]),
                base_url_path=base_path,
                timeout=self.config.health.timeout_seconds,
            )
            failures = 0 if result.healthy else int(row["health_failure_count"]) + 1
            current = (
                RuntimeState.FAILED
                if failures >= self.config.health.failure_threshold
                else prior
            )
            with self.database.transaction(immediate=True) as connection:
                connection.execute(
                    """
                    UPDATE runtime_processes
                    SET health_failure_count = ?, last_health_check_at = ?,
                        last_healthy_at = CASE WHEN ? THEN ? ELSE last_healthy_at END,
                        last_failed_at = CASE WHEN ? THEN ? ELSE last_failed_at END,
                        failure_reason = CASE WHEN ? THEN '' ELSE ? END,
                        observed_state = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE app_id = ?
                    """,
                    (
                        failures,
                        _time(now),
                        result.healthy,
                        _time(now),
                        current is RuntimeState.FAILED,
                        _time(now),
                        result.healthy,
                        result.reason[:2000],
                        current.value,
                        app_id,
                    ),
                )
                if current is not prior:
                    connection.execute(
                        "UPDATE apps SET observed_state = ? WHERE id = ?",
                        (current.value, app_id),
                    )
                Database.touch_state(connection)
            transitions[app_id] = (prior, current)
        return transitions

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


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
