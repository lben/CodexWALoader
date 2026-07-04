"""Foreground WALoader supervisor for controller, UI, and optional Caddy."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from waloader.config import AppConfig, load_config
from waloader.db import AuditRepository, Database, SettingsRepository
from waloader.domain import Role
from waloader.platform import PlatformAdapter
from waloader.runtime.controller import Controller, RuntimeCommand
from waloader.sdk_support import resolve_sdk_project_dir
from waloader.services.app_operations import AppOperationService
from waloader.services.authorization import Principal
from waloader.services.backups import BackupService
from waloader.services.caddy import CaddyService
from waloader.services.deployments import DeploymentResult, DeploymentService
from waloader.services.factory_reset import FactoryResetService
from waloader.services.health import HealthService
from waloader.services.maintenance import AppLifecycleService, MaintenanceService
from waloader.services.notifications import CrashNotificationService
from waloader.services.ports import PortAllocator
from waloader.services.preparation import CandidatePreparationService
from waloader.services.processes import ProcessManager
from waloader.services.uv import redact_text


class ManagedProcess(Protocol):
    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...


ProcessFactory = Callable[[list[str], Path, dict[str, str]], ManagedProcess]


class WALoaderSupervisor:
    """Run one controller beside one foreground Streamlit child process."""

    def __init__(
        self,
        database: Database,
        config: AppConfig,
        platform: PlatformAdapter,
        *,
        config_path: Path | None,
        process_factory: ProcessFactory | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.database = database
        self.config = config
        self.platform = platform
        self.config_path = config_path
        self.process_factory = process_factory or _start_process
        self.sleep = sleep
        self.processes = ProcessManager(database, platform)
        self.health = HealthService(self.processes)
        self.caddy = CaddyService(database, config, platform)
        self.factory_reset = FactoryResetService(
            database,
            config,
            platform,
            processes=self.processes,
            caddy=self.caddy,
        )
        self.audit = AuditRepository(database)
        ports = PortAllocator(database, config.ports, platform)
        self.operations = AppOperationService(
            database,
            config,
            platform,
            processes=self.processes,
            health=self.health,
            ports=ports,
            caddy=self.caddy,
        )
        self.deployments = DeploymentService(
            database,
            config,
            CandidatePreparationService(database, config, platform),
            ports,
            self.processes,
            self.health,
            self.caddy,
        )
        backups = BackupService(database, config)
        self.lifecycle = AppLifecycleService(
            database,
            config,
            self.processes,
            ports,
        )
        self.maintenance = MaintenanceService(
            database,
            config,
            backups,
            self.lifecycle,
        )
        self.controller = Controller(
            database,
            config,
            self.processes,
            handlers={
                "reconcile": self._reconcile,
                "app.stop": self._stop,
                "app.resume": self._resume,
                "app.restart": self._restart,
                "app.deploy": self._deploy,
                "app.soft_delete": self._soft_delete,
                "app.restore": self._restore,
                "app.hard_delete": self._hard_delete,
                "maintenance.run": self._run_maintenance,
            },
            notifications=CrashNotificationService(database, config),
            maintenance=self.maintenance,
            health=self.health,
        )

    def run(self) -> int:
        self.controller.start()
        ui: ManagedProcess | None = None
        caddy_started = False
        try:
            if self.config.caddy.enabled and self.caddy.status() is None:
                self.caddy.start()
                caddy_started = True
            self._refresh_dynamic_config()
            self.controller.run_once()
            pending_reset = self.factory_reset.next_pending_request()
            if pending_reset is not None:
                self.controller.close()
                self.factory_reset.complete_request(pending_reset.request_id)
                return 0
            self._auto_resume()
            ui = self.process_factory(
                self._ui_command(),
                Path.cwd(),
                self._environment(),
            )
            while True:
                returncode = ui.poll()
                if returncode is not None:
                    return returncode
                self._refresh_dynamic_config()
                self.controller.run_once()
                pending_reset = self.factory_reset.next_pending_request()
                if pending_reset is not None:
                    _stop_ui(ui, self.config.runtime.stop_timeout_seconds)
                    ui = None
                    self.controller.close()
                    self.factory_reset.complete_request(pending_reset.request_id)
                    return 0
                self.sleep(self.config.runtime.command_poll_seconds)
        except KeyboardInterrupt:
            return 130
        finally:
            try:
                if ui is not None and ui.poll() is None:
                    _stop_ui(ui, self.config.runtime.stop_timeout_seconds)
            finally:
                try:
                    if caddy_started:
                        self.caddy.stop(
                            timeout=self.config.runtime.stop_timeout_seconds
                        )
                finally:
                    self.controller.close()

    def _ui_command(self) -> list[str]:
        command = [
            sys.executable,
            "-m",
            "streamlit",
            "run",
            str(Path(__file__).parents[1] / "ui" / "app.py"),
            "--server.address",
            (
                "127.0.0.1"
                if self.config.caddy.enabled
                else self.config.caddy.public_host
            ),
            "--server.port",
            str(self.config.ports.waloader_port),
            "--server.headless",
            "true",
        ]
        if self.config.caddy.enabled:
            command.extend(["--server.baseUrlPath", "waloader"])
        return command

    def _environment(self) -> dict[str, str]:
        environment = dict(os.environ)
        if self.config_path is not None:
            environment["WALOADER_CONFIG_FILE"] = str(self.config_path.resolve())
        return environment

    def _reconcile(self, command: RuntimeCommand) -> dict[str, object]:
        if command.requested_by is not None:
            principal, _app_id = self._request_context(
                command,
                app_required=False,
            )
            if principal.role is not Role.ADMIN:
                raise ValueError("administrator access is required")
        return {
            str(app_id): state.value
            for app_id, state in self.processes.reconcile().items()
        }

    def _stop(self, command: RuntimeCommand) -> dict[str, object]:
        principal, app_id = self._request_context(command)
        self.operations.stop(principal, app_id)
        return {"status": "stopped"}

    def _resume(self, command: RuntimeCommand) -> dict[str, object]:
        principal, app_id = self._request_context(command)
        return {"url": self.operations.resume(principal, app_id)}

    def _restart(self, command: RuntimeCommand) -> dict[str, object]:
        principal, app_id = self._request_context(command)
        return {"url": self.operations.restart(principal, app_id)}

    def _deploy(self, command: RuntimeCommand) -> dict[str, object]:
        principal, app_id = self._request_context(command)
        recovered = self.deployments.result_for_command(command.id)
        if recovered is not None:
            staging = self._staged_path(command.payload.get("staging_relative_path"))
            shutil.rmtree(staging, ignore_errors=True)
            return _deployment_result(recovered)
        staging = self._staged_path(command.payload.get("staging_relative_path"))
        try:
            bundle = self._staged_path(
                command.payload.get("bundle_relative_path")
            ).read_bytes()
            raw_attachments = command.payload.get("attachment_relative_paths", {})
            if not isinstance(raw_attachments, dict):
                raise ValueError("deployment attachment staging is invalid")
            attachments: dict[str, bytes] = {}
            for name, relative in raw_attachments.items():
                if not isinstance(name, str):
                    raise ValueError("deployment attachment name is invalid")
                attachments[name] = self._staged_path(relative).read_bytes()
            kind = command.payload.get("kind", "create")
            if not isinstance(kind, str):
                raise ValueError("deployment kind is invalid")
            result = self.deployments.deploy(
                principal=principal,
                app_id=app_id,
                bundle_payload=bundle,
                sdk_project_dir=resolve_sdk_project_dir(),
                attachment_uploads=attachments,
                kind=kind,
                runtime_command_id=command.id,
            )
            return _deployment_result(result)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _soft_delete(self, command: RuntimeCommand) -> dict[str, object]:
        principal, app_id = self._request_context(command)
        self.lifecycle.soft_delete(
            principal=principal,
            app_id=app_id,
            confirmed=_payload_bool(command, "confirmed"),
        )
        return {"deleted": True}

    def _restore(self, command: RuntimeCommand) -> dict[str, object]:
        principal, app_id = self._request_context(command)
        self.lifecycle.restore(
            principal=principal,
            app_id=app_id,
            confirmed=_payload_bool(command, "confirmed"),
        )
        return {"restored": True}

    def _hard_delete(self, command: RuntimeCommand) -> dict[str, object]:
        principal, _app_id = self._request_context(command, app_required=False)
        app_id = command.payload.get("app_id")
        if not isinstance(app_id, int) or isinstance(app_id, bool):
            raise ValueError("runtime command payload is missing app_id")
        self.lifecycle.hard_delete(
            principal=principal,
            app_id=app_id,
            confirmed=_payload_bool(command, "confirmed"),
        )
        return {"deleted": True}

    def _run_maintenance(self, command: RuntimeCommand) -> dict[str, object]:
        principal, _app_id = self._request_context(command, app_required=False)
        if principal.role is not Role.ADMIN:
            raise ValueError("administrator access is required")
        result = self.maintenance.run_due(
            force=_payload_bool(command, "force"),
        )
        if result is None:
            return {"ran": False}
        return {
            "ran": True,
            "backup_created": result.backup_created,
            "backups_deleted": list(result.backups_deleted),
            "apps_hard_deleted": list(result.apps_hard_deleted),
            "logs_deleted": result.logs_deleted,
        }

    def _request_context(
        self,
        command: RuntimeCommand,
        *,
        app_required: bool = True,
    ) -> tuple[Principal, int]:
        if command.requested_by is None:
            raise ValueError("runtime command has no requesting user")
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT role, active FROM users WHERE id = ?",
                (command.requested_by,),
            ).fetchone()
        if row is None or not bool(row["active"]):
            raise ValueError("runtime command requester is not active")
        if app_required and command.app_id is None:
            raise ValueError("runtime command has no application")
        return (
            Principal(command.requested_by, Role(str(row["role"]))),
            command.app_id if command.app_id is not None else 0,
        )

    def _staged_path(self, relative: object) -> Path:
        if not isinstance(relative, str):
            raise ValueError("runtime command staging path is invalid")
        supplied = Path(relative)
        if supplied.is_absolute():
            raise ValueError("runtime command staging path must be relative")
        root = (self.config.paths.tmp_dir / "runtime-commands").resolve()
        candidate = (self.config.paths.data_dir / supplied).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("runtime command staging path escaped its owned root")
        return candidate

    def _auto_resume(self) -> None:
        if not self.config.runtime.auto_resume_after_restart:
            return
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT a.id, a.owner_id, a.current_version, a.allocated_port,
                       u.role, av.id AS version_id
                FROM apps AS a
                JOIN users AS u ON u.id = a.owner_id
                JOIN app_versions AS av
                  ON av.app_id = a.id AND av.version_number = a.current_version
                WHERE a.deleted_at IS NULL AND a.desired_state = 'running'
                  AND a.observed_state != 'running' AND a.current_version IS NOT NULL
                ORDER BY a.id
                """
            ).fetchall()
        for row in rows:
            app_id = int(row["id"])
            try:
                self.operations.resume(
                    Principal(int(row["owner_id"]), Role(str(row["role"]))),
                    app_id,
                )
            except Exception as exc:
                safe = redact_text(str(exc))[:2000]
                with self.database.transaction(immediate=True) as connection:
                    connection.execute(
                        """
                        INSERT INTO runtime_processes(
                            app_id, version_id, port, observed_state,
                            last_failed_at, failure_reason
                        ) VALUES (
                            ?, ?, ?, 'failed',
                            strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ?
                        )
                        ON CONFLICT(app_id) DO UPDATE SET
                            pid = NULL, create_time = NULL, executable = '',
                            command_fingerprint = '', observed_state = 'failed',
                            last_failed_at = strftime(
                                '%Y-%m-%dT%H:%M:%fZ', 'now'
                            ),
                            failure_reason = excluded.failure_reason
                        """,
                        (
                            app_id,
                            int(row["version_id"]),
                            row["allocated_port"],
                            f"automatic resume failed: {safe}",
                        ),
                    )
                    connection.execute(
                        "UPDATE apps SET observed_state = 'failed' WHERE id = ?",
                        (app_id,),
                    )
                    Database.touch_state(connection)
                self.audit.record(
                    action="app.auto_resume",
                    target_type="app",
                    target_id=str(app_id),
                    outcome="failure",
                    details={"error": safe},
                )
            else:
                self.audit.record(
                    action="app.auto_resume",
                    target_type="app",
                    target_id=str(app_id),
                    outcome="success",
                )

    def _refresh_dynamic_config(self) -> None:
        loaded = load_config(
            self.config_path,
            database_overrides=SettingsRepository(self.database).all(),
        )
        refreshed = replace(
            self.config,
            health=loaded.health,
            retention=loaded.retention,
            notifications=loaded.notifications,
        )
        self.config = refreshed
        self.controller.config = refreshed
        self.caddy.config = refreshed
        if self.controller.notifications is not None:
            self.controller.notifications.config = refreshed
        if self.controller.maintenance is not None:
            self.controller.maintenance.config = refreshed
            self.controller.maintenance.backups.config = refreshed
            self.controller.maintenance.apps.config = refreshed
        self.operations.config = refreshed
        self.deployments.config = refreshed
        self.deployments.preparation.versions.config = refreshed
        self.deployments.preparation.uv.config = refreshed
        self.lifecycle.config = refreshed
        self.maintenance.config = refreshed
        self.maintenance.backups.config = refreshed
        self.maintenance.apps.config = refreshed
        self.factory_reset.config = refreshed
        self.factory_reset.backups.config = refreshed


def _payload_bool(command: RuntimeCommand, key: str) -> bool:
    value = command.payload.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"runtime command payload is missing {key}")
    return value


def _deployment_result(result: DeploymentResult) -> dict[str, object]:
    return {
        "deployment_id": result.deployment_id,
        "app_id": result.app_id,
        "version_id": result.version_id,
        "version_number": result.version_number,
        "port": result.port,
        "url": result.url,
        "rolled_back": result.rolled_back,
    }


def _start_process(
    command: list[str],
    cwd: Path,
    environment: dict[str, str],
) -> ManagedProcess:
    return subprocess.Popen(
        command,
        cwd=cwd,
        env=environment,
        stdin=subprocess.DEVNULL,
        shell=False,
    )


def _stop_ui(process: ManagedProcess, timeout: float) -> None:
    process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=timeout)
