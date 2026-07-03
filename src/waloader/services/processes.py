"""Verified child process lifecycle and startup reconciliation."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from waloader.db import Database
from waloader.domain import RuntimeState
from waloader.platform import PlatformAdapter, ProcessIdentity, ProcessOwnershipError


class ProcessManagerError(RuntimeError):
    """Raised when a child process cannot be safely managed."""


@dataclass(frozen=True, slots=True)
class RuntimeProcess:
    app_id: int
    version_id: int
    identity: ProcessIdentity
    port: int
    state: RuntimeState


class ProcessManager:
    def __init__(self, database: Database, platform: PlatformAdapter) -> None:
        self.database = database
        self.platform = platform

    def start(
        self,
        *,
        app_id: int,
        version_id: int,
        command: list[str],
        cwd: Path,
        environment: dict[str, str],
        port: int,
        runtime_log: Path,
    ) -> RuntimeProcess:
        current = self.get(app_id)
        if current is not None and current.identity.matches_live_process():
            raise ProcessManagerError("app process is already running")
        runtime_log.parent.mkdir(parents=True, exist_ok=True)
        with runtime_log.open("ab", buffering=0) as log:
            process = self.platform.launch(
                command,
                cwd=cwd,
                env=environment,
                stdout=log,
                stderr=log,
            )
        try:
            identity = ProcessIdentity.capture_stable(process.pid)
        except ProcessOwnershipError:
            process.kill()
            raise
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO runtime_processes(
                    app_id, version_id, pid, create_time, executable,
                    command_fingerprint, port, observed_state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'deploying')
                ON CONFLICT(app_id) DO UPDATE SET
                    version_id = excluded.version_id,
                    pid = excluded.pid,
                    create_time = excluded.create_time,
                    executable = excluded.executable,
                    command_fingerprint = excluded.command_fingerprint,
                    port = excluded.port,
                    observed_state = 'deploying',
                    health_failure_count = 0,
                    last_health_check_at = NULL,
                    failure_reason = '',
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (
                    app_id,
                    version_id,
                    identity.pid,
                    identity.create_time,
                    identity.executable,
                    identity.command_fingerprint,
                    port,
                ),
            )
            connection.execute(
                "UPDATE apps SET observed_state = 'deploying' WHERE id = ?",
                (app_id,),
            )
            Database.touch_state(connection)
        return RuntimeProcess(
            app_id=app_id,
            version_id=version_id,
            identity=identity,
            port=port,
            state=RuntimeState.DEPLOYING,
        )

    def stop(self, app_id: int, *, timeout: float) -> None:
        current = self.get(app_id)
        if current is not None:
            try:
                self.platform.terminate_owned(current.identity, timeout=timeout)
            except ProcessOwnershipError as exc:
                self._set_failed(app_id, f"process ownership mismatch: {exc}")
                raise ProcessManagerError(str(exc)) from exc
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE runtime_processes
                SET pid = NULL, create_time = NULL, executable = '',
                    command_fingerprint = '', observed_state = 'stopped',
                    health_failure_count = 0,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE app_id = ?
                """,
                (app_id,),
            )
            connection.execute(
                """
                UPDATE apps SET observed_state = 'stopped', desired_state = 'stopped',
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (app_id,),
            )
            Database.touch_state(connection)

    def get(self, app_id: int) -> RuntimeProcess | None:
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT app_id, version_id, pid, create_time, executable,
                       command_fingerprint, port, observed_state
                FROM runtime_processes WHERE app_id = ? AND pid IS NOT NULL
                """,
                (app_id,),
            ).fetchone()
        if row is None:
            return None
        return RuntimeProcess(
            app_id=int(row["app_id"]),
            version_id=int(row["version_id"]),
            identity=ProcessIdentity(
                pid=int(row["pid"]),
                create_time=float(row["create_time"]),
                executable=str(row["executable"]),
                command_fingerprint=str(row["command_fingerprint"]),
            ),
            port=int(row["port"]),
            state=RuntimeState(str(row["observed_state"])),
        )

    def reconcile(self) -> dict[int, RuntimeState]:
        """Observe every recorded PID without killing ownership mismatches."""
        with self.database.connect() as connection:
            app_ids = [
                int(row["app_id"])
                for row in connection.execute(
                    "SELECT app_id FROM runtime_processes WHERE pid IS NOT NULL"
                )
            ]
        results: dict[int, RuntimeState] = {}
        for app_id in app_ids:
            process = self.get(app_id)
            if process is not None and process.identity.matches_live_process():
                results[app_id] = process.state
            else:
                self._set_failed(
                    app_id, "recorded process is absent or identity changed"
                )
                results[app_id] = RuntimeState.FAILED
        return results

    def mark_running(self, app_id: int) -> None:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE runtime_processes
                SET observed_state = 'running',
                    last_healthy_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    last_health_check_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    health_failure_count = 0,
                    failure_reason = ''
                WHERE app_id = ?
                """,
                (app_id,),
            )
            connection.execute(
                """
                UPDATE apps SET observed_state = 'running', desired_state = 'running'
                WHERE id = ?
                """,
                (app_id,),
            )
            Database.touch_state(connection)

    def _set_failed(self, app_id: int, reason: str) -> None:
        safe_reason = reason[:2000]
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE runtime_processes
                SET pid = NULL, create_time = NULL, executable = '',
                    command_fingerprint = '', observed_state = 'failed',
                    last_failed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    failure_reason = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE app_id = ?
                """,
                (safe_reason, app_id),
            )
            connection.execute(
                "UPDATE apps SET observed_state = 'failed' WHERE id = ?",
                (app_id,),
            )
            Database.touch_state(connection)


def command_fingerprint(command: list[str]) -> str:
    """Public deterministic command hash used in diagnostics/tests."""
    return hashlib.sha256("\0".join(command).encode()).hexdigest()
