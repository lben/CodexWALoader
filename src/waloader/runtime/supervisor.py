"""Foreground WALoader supervisor for controller, UI, and optional Caddy."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from waloader.config import AppConfig
from waloader.db import Database
from waloader.platform import PlatformAdapter
from waloader.runtime.controller import Controller, RuntimeCommand
from waloader.services.backups import BackupService
from waloader.services.caddy import CaddyService
from waloader.services.maintenance import AppLifecycleService, MaintenanceService
from waloader.services.notifications import CrashNotificationService
from waloader.services.ports import PortAllocator
from waloader.services.processes import ProcessManager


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
        self.caddy = CaddyService(database, config, platform)
        backups = BackupService(database, config)
        lifecycle = AppLifecycleService(
            database,
            config,
            self.processes,
            PortAllocator(database, config.ports, platform),
        )
        self.controller = Controller(
            database,
            config,
            self.processes,
            handlers={"reconcile": self._reconcile},
            notifications=CrashNotificationService(database, config),
            maintenance=MaintenanceService(database, config, backups, lifecycle),
        )

    def run(self) -> int:
        self.controller.start()
        ui: ManagedProcess | None = None
        caddy_started = False
        try:
            if self.config.caddy.enabled and self.caddy.status() is None:
                self.caddy.start()
                caddy_started = True
            ui = self.process_factory(
                self._ui_command(),
                Path.cwd(),
                self._environment(),
            )
            while True:
                returncode = ui.poll()
                if returncode is not None:
                    return returncode
                self.controller.run_once()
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

    def _reconcile(self, _command: RuntimeCommand) -> dict[str, object]:
        return {
            str(app_id): state.value
            for app_id, state in self.processes.reconcile().items()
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
