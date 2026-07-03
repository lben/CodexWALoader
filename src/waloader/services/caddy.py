"""Generated Caddy routing and verified process wrapper."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path

from waloader.config import AppConfig
from waloader.db import Database
from waloader.platform import PlatformAdapter, ProcessIdentity, ProcessOwnershipError
from waloader.services.uv import CommandResult, CommandRunner, UvError


class CaddyError(RuntimeError):
    """Raised for Caddy configuration or process failures."""


class CaddyService:
    def __init__(
        self,
        database: Database,
        config: AppConfig,
        platform: PlatformAdapter,
        *,
        runner: CommandRunner | None = None,
    ) -> None:
        self.database = database
        self.config = config
        self.platform = platform
        self.runner = runner or CommandRunner()
        self.metadata_path = config.paths.caddy_config_path.parent / "process.json"

    def render(self) -> str:
        address = (
            f"http://{self.config.caddy.public_host}:"
            f"{self.config.ports.caddy_public_port}"
        )
        lines = [
            f"{address} {{",
            "    handle /waloader* {",
            f"        reverse_proxy 127.0.0.1:{self.config.ports.waloader_port}",
            "    }",
        ]
        with self.database.connect() as connection:
            apps = connection.execute(
                """
                SELECT slug, allocated_port FROM apps
                WHERE deleted_at IS NULL AND allocated_port IS NOT NULL
                ORDER BY slug
                """
            ).fetchall()
        for app in apps:
            lines.extend(
                [
                    f"    handle /apps/{app['slug']}* {{",
                    f"        reverse_proxy 127.0.0.1:{app['allocated_port']}",
                    "    }",
                ]
            )
        lines.extend(
            [
                "    handle {",
                '        respond "WALoader route not found" 404',
                "    }",
                "}",
                "",
            ]
        )
        return "\n".join(lines)

    def generate(self) -> Path:
        path = self.config.paths.caddy_config_path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(self.render(), encoding="utf-8")
        temporary.replace(path)
        return path

    def validate(self, *, timeout: float = 30) -> CommandResult:
        path = self.generate()
        try:
            return self.runner.run(
                [
                    self.config.executables.caddy_binary,
                    "validate",
                    "--config",
                    str(path.resolve()),
                    "--adapter",
                    "caddyfile",
                ],
                cwd=path.parent,
                env=dict(os.environ),
                timeout=timeout,
            )
        except UvError as exc:
            raise CaddyError(str(exc)) from exc

    def reload(self, *, timeout: float = 30) -> CommandResult:
        path = self.generate()
        try:
            return self.runner.run(
                [
                    self.config.executables.caddy_binary,
                    "reload",
                    "--config",
                    str(path.resolve()),
                    "--adapter",
                    "caddyfile",
                ],
                cwd=path.parent,
                env=dict(os.environ),
                timeout=timeout,
            )
        except UvError as exc:
            raise CaddyError(str(exc)) from exc

    def start(self) -> ProcessIdentity:
        self.validate()
        current = self.status()
        if current is not None:
            raise CaddyError("Caddy is already running")
        log_path = self.config.paths.caddy_logs_dir / "caddy.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab", buffering=0) as log:
            process = self.platform.launch(
                [
                    self.config.executables.caddy_binary,
                    "run",
                    "--config",
                    str(self.config.paths.caddy_config_path.resolve()),
                    "--adapter",
                    "caddyfile",
                ],
                cwd=self.config.paths.caddy_config_path.parent,
                env=dict(os.environ),
                stdout=log,
                stderr=log,
            )
        identity = ProcessIdentity.capture_stable(process.pid)
        self.metadata_path.write_text(
            json.dumps(asdict(identity), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return identity

    def stop(self, *, timeout: float) -> None:
        identity = self._recorded_identity()
        if identity is None:
            return
        try:
            self.platform.terminate_owned(identity, timeout=timeout)
        except ProcessOwnershipError as exc:
            raise CaddyError(str(exc)) from exc
        self.metadata_path.unlink(missing_ok=True)

    def status(self) -> ProcessIdentity | None:
        identity = self._recorded_identity()
        if identity is None or not identity.matches_live_process():
            return None
        return identity

    def _recorded_identity(self) -> ProcessIdentity | None:
        try:
            value = json.loads(self.metadata_path.read_text(encoding="utf-8"))
            return ProcessIdentity(
                pid=int(value["pid"]),
                create_time=float(value["create_time"]),
                executable=str(value["executable"]),
                command_fingerprint=str(value["command_fingerprint"]),
            )
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None
