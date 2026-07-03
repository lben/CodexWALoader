"""Owner-authorized app inspection and live stop/resume/restart operations."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

from waloader.config import AppConfig
from waloader.db import AppRepository, AuditRepository, Database
from waloader.domain import AppRecord, Role
from waloader.platform import PlatformAdapter
from waloader.services.auth_gate import create_gate_launch
from waloader.services.authorization import AuthorizationService, Principal
from waloader.services.caddy import CaddyService
from waloader.services.health import HealthService
from waloader.services.ports import PortAllocator
from waloader.services.processes import ProcessManager
from waloader.services.uv import UvService, redact_text


class AppOperationError(RuntimeError):
    """Raised when a live app operation cannot be completed safely."""


@dataclass(frozen=True, slots=True)
class VersionSummary:
    version_number: int
    status: str
    created_at: str
    sdk_version: str


class AppOperationService:
    def __init__(
        self,
        database: Database,
        config: AppConfig,
        platform: PlatformAdapter,
        *,
        processes: ProcessManager | None = None,
        health: HealthService | None = None,
        ports: PortAllocator | None = None,
        caddy: CaddyService | None = None,
    ) -> None:
        self.database = database
        self.config = config
        self.platform = platform
        self.processes = processes or ProcessManager(database, platform)
        self.health = health or HealthService(self.processes)
        self.ports = ports or PortAllocator(database, config.ports, platform)
        self.caddy = caddy or CaddyService(database, config, platform)
        self.apps = AppRepository(database)
        self.authorization = AuthorizationService(database)
        self.audit = AuditRepository(database)

    def list_apps(self, principal: Principal) -> tuple[AppRecord, ...]:
        if principal.role is Role.ADMIN:
            with self.database.connect() as connection:
                ids = [
                    int(row["id"])
                    for row in connection.execute(
                        "SELECT id FROM apps WHERE deleted_at IS NULL "
                        "ORDER BY name COLLATE NOCASE"
                    )
                ]
            return tuple(
                app for app_id in ids if (app := self.apps.get(app_id)) is not None
            )
        return self.apps.list_for_owner(principal.user_id)

    def list_deleted(self, principal: Principal) -> tuple[AppRecord, ...]:
        query = (
            "SELECT id, owner_id FROM apps WHERE deleted_at IS NOT NULL ORDER BY name"
        )
        with self.database.connect() as connection:
            rows = connection.execute(query).fetchall()
        result: list[AppRecord] = []
        for row in rows:
            if (
                principal.role is not Role.ADMIN
                and int(row["owner_id"]) != principal.user_id
            ):
                continue
            app = self.apps.get(int(row["id"]), include_deleted=True)
            if app is not None:
                result.append(app)
        return tuple(result)

    def get(self, principal: Principal, app_id: int) -> AppRecord:
        self.authorization.require_app_owner(principal, app_id)
        app = self.apps.get(app_id)
        if app is None:
            raise AppOperationError("app does not exist")
        return app

    def versions(
        self,
        principal: Principal,
        app_id: int,
    ) -> tuple[VersionSummary, ...]:
        self.authorization.require_app_owner(principal, app_id)
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT version_number, status, created_at, sdk_version
                FROM app_versions WHERE app_id = ?
                ORDER BY version_number DESC
                """,
                (app_id,),
            ).fetchall()
        return tuple(
            VersionSummary(
                version_number=int(row["version_number"]),
                status=str(row["status"]),
                created_at=str(row["created_at"]),
                sdk_version=str(row["sdk_version"]),
            )
            for row in rows
        )

    def stop(self, principal: Principal, app_id: int) -> None:
        self.authorization.require_app_owner(principal, app_id)
        if self.processes.get(app_id) is not None:
            self.processes.stop(
                app_id,
                timeout=self.config.runtime.stop_timeout_seconds,
            )
        else:
            with self.database.transaction(immediate=True) as connection:
                connection.execute(
                    """
                    UPDATE apps SET desired_state = 'stopped',
                        observed_state = 'stopped',
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (app_id,),
                )
                Database.touch_state(connection)
        self._audit(principal, "app.stop", app_id)

    def resume(self, principal: Principal, app_id: int) -> str:
        self.authorization.require_app_owner(principal, app_id)
        app = self.apps.get(app_id)
        if app is None or app.current_version is None:
            raise AppOperationError("app has no deployed version to resume")
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT id, manifest_json, source_relative_path
                FROM app_versions
                WHERE app_id = ? AND version_number = ?
                """,
                (app_id, app.current_version),
            ).fetchone()
        if row is None:
            raise AppOperationError("deployed version metadata is missing")
        manifest = json.loads(str(row["manifest_json"]))
        source = self.config.paths.data_dir / str(row["source_relative_path"])
        runtime = (
            self.config.paths.apps_dir
            / app.slug
            / "runtime"
            / "versions"
            / f"{app.current_version:06d}"
        )
        python = self.platform.virtualenv_python(runtime / ".venv")
        if not python.is_file():
            raise AppOperationError(
                "version environment is missing; redeploy before resume"
            )
        port = app.allocated_port or self.ports.reserve(app_id)
        base_path = f"apps/{app.slug}" if self.config.caddy.enabled else ""
        current = self.processes.get(app_id)
        if current is not None and current.version_id != int(row["id"]):
            raise AppOperationError(
                "a different app version is already running; reconcile first"
            )
        launch = create_gate_launch(
            runtime_dir=runtime,
            python_binary=str(python),
            app_id=app_id,
            app_slug=app.slug,
            version=app.current_version,
            source_dir=source,
            entrypoint=source / str(manifest["entrypoint"]),
            database_path=self.config.paths.database_path,
            authentication_required=app.authentication_required,
            login_attempts=self.config.security.login_attempts,
            login_window_minutes=self.config.security.login_window_minutes,
            host="127.0.0.1" if self.config.caddy.enabled else "0.0.0.0",
            port=port,
            base_url_path=base_path,
            parent_environment=UvService(
                self.config,
                self.platform,
            ).environment(),
        )
        if self.config.caddy.enabled:
            self.caddy.validate()
        try:
            if current is None:
                self.processes.start(
                    app_id=app_id,
                    version_id=int(row["id"]),
                    command=list(launch.command),
                    cwd=source,
                    environment=launch.environment,
                    port=port,
                    runtime_log=(
                        self.config.paths.logs_dir
                        / "apps"
                        / app.slug
                        / f"{app.current_version:06d}"
                        / "runtime.log"
                    ),
                )
            result = None
            for attempt in range(self.config.health.failure_threshold):
                result = self.health.check(
                    app_id,
                    host="127.0.0.1",
                    port=port,
                    base_url_path=base_path,
                    timeout=self.config.health.timeout_seconds,
                )
                if result.healthy:
                    break
                if attempt + 1 < self.config.health.failure_threshold:
                    time.sleep(min(self.config.runtime.command_poll_seconds, 1.0))
            assert result is not None
            if not result.healthy:
                raise AppOperationError(result.reason)
            if self.config.caddy.enabled:
                self.caddy.reload()
            self.processes.mark_running(app_id)
        except BaseException:
            if self.processes.get(app_id) is not None:
                self.processes.stop(
                    app_id,
                    timeout=self.config.runtime.stop_timeout_seconds,
                )
            raise
        self._audit(principal, "app.resume", app_id)
        return self.url(app.slug, port)

    def restart(self, principal: Principal, app_id: int) -> str:
        self.stop(principal, app_id)
        return self.resume(principal, app_id)

    def url(self, slug: str, port: int) -> str:
        if self.config.caddy.enabled:
            base = self.config.public_base_url or (
                f"http://{self.config.caddy.public_host}:"
                f"{self.config.ports.caddy_public_port}"
            )
            return f"{base.rstrip('/')}/apps/{slug}"
        return f"http://{self.config.caddy.public_host}:{port}"

    def read_log(
        self,
        principal: Principal,
        app_id: int,
        *,
        max_bytes: int = 200_000,
    ) -> str:
        app = self.get(principal, app_id)
        if app.current_version is None:
            return ""
        path = (
            self.config.paths.logs_dir
            / "apps"
            / app.slug
            / f"{app.current_version:06d}"
            / "runtime.log"
        )
        if not path.is_file():
            return ""
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - max_bytes))
            value = stream.read().decode("utf-8", errors="replace")
        return redact_text(value)

    def _audit(self, principal: Principal, action: str, app_id: int) -> None:
        self.audit.record(
            actor_id=principal.user_id,
            action=action,
            target_type="app",
            target_id=str(app_id),
            outcome="success",
        )
