"""Transactional candidate deployment with prior-version rollback."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from waloader.config import AppConfig
from waloader.db import AppRepository, AuditRepository, Database
from waloader.services.auth_gate import GateLaunch, create_gate_launch
from waloader.services.authorization import Principal
from waloader.services.caddy import CaddyService
from waloader.services.health import HealthResult, HealthService
from waloader.services.ports import PortAllocator
from waloader.services.preparation import CandidatePreparationService
from waloader.services.processes import ProcessManager
from waloader.services.uv import UvError, redact_text


class DeploymentError(RuntimeError):
    """Raised when deployment fails; state contains detailed recovery outcome."""


@dataclass(frozen=True, slots=True)
class DeploymentResult:
    deployment_id: int
    app_id: int
    version_id: int
    version_number: int
    port: int
    url: str
    rolled_back: bool


class DeploymentService:
    def __init__(
        self,
        database: Database,
        config: AppConfig,
        preparation: CandidatePreparationService,
        ports: PortAllocator,
        processes: ProcessManager,
        health: HealthService,
        caddy: CaddyService,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.database = database
        self.config = config
        self.preparation = preparation
        self.ports = ports
        self.processes = processes
        self.health = health
        self.caddy = caddy
        self.sleep = sleep
        self.apps = AppRepository(database)
        self.audit = AuditRepository(database)

    def deploy(
        self,
        *,
        principal: Principal,
        app_id: int,
        bundle_payload: bytes,
        sdk_project_dir: Path,
        attachment_uploads: dict[str, bytes] | None = None,
        kind: str = "create",
        runtime_command_id: int | None = None,
    ) -> DeploymentResult:
        """Reuse one preparation/switch/rollback flow for create and update."""
        if runtime_command_id is not None:
            recovered = self.result_for_command(runtime_command_id)
            if recovered is not None:
                return recovered
        app_before = self.apps.get(app_id)
        if app_before is None:
            raise DeploymentError("app does not exist")
        prior = self._prior_version(app_id, app_before.current_version)
        try:
            candidate = self.preparation.prepare(
                principal=principal,
                app_id=app_id,
                bundle_payload=bundle_payload,
                sdk_project_dir=sdk_project_dir,
                attachment_uploads=attachment_uploads,
            )
        except UvError:
            raise
        port = (
            app_before.allocated_port
            if app_before.current_version is not None
            and app_before.allocated_port is not None
            else self.ports.reserve(app_id)
        )
        route_changed = app_before.current_version is None
        base_path = f"apps/{app_before.slug}" if self.config.caddy.enabled else ""
        bind_host = "127.0.0.1" if self.config.caddy.enabled else "0.0.0.0"
        candidate_launch = create_gate_launch(
            runtime_dir=candidate.version.environment_dir.parent,
            python_binary=str(candidate.environment.python),
            app_id=app_id,
            app_slug=app_before.slug,
            version=candidate.version.version_number,
            source_dir=candidate.version.source_dir,
            entrypoint=candidate.version.entrypoint,
            database_path=self.config.paths.database_path,
            authentication_required=app_before.authentication_required,
            login_attempts=self.config.security.login_attempts,
            login_window_minutes=self.config.security.login_window_minutes,
            host=bind_host,
            port=port,
            base_url_path=base_path,
            parent_environment=self.preparation.uv.environment(),
        )
        if self.config.caddy.enabled:
            self.caddy.validate()
        deployment_id = self._begin_deployment(
            app_id=app_id,
            version_id=candidate.version.id,
            kind=kind,
            runtime_command_id=runtime_command_id,
        )

        old_was_running = self.processes.get(app_id) is not None
        candidate_started = False
        try:
            if old_was_running:
                self.processes.stop(
                    app_id,
                    timeout=self.config.runtime.stop_timeout_seconds,
                )
            self._start(
                app_id=app_id,
                version_id=candidate.version.id,
                launch=candidate_launch,
                source_dir=candidate.version.source_dir,
                version_number=candidate.version.version_number,
                slug=app_before.slug,
                port=port,
            )
            candidate_started = True
            health = self._initial_health(
                app_id=app_id,
                port=port,
                base_url_path=base_path,
            )
            if not health.healthy:
                raise DeploymentError(health.reason)
            if self.config.caddy.enabled and route_changed:
                self.caddy.reload()
            self.processes.mark_running(app_id)
            self._promote(
                deployment_id=deployment_id,
                app_id=app_id,
                version_id=candidate.version.id,
                version_number=candidate.version.version_number,
                port=port,
            )
        except Exception as exc:
            rolled_back, rollback_error = self._rollback(
                app_id=app_id,
                slug=app_before.slug,
                port=port,
                prior=prior,
                old_was_running=old_was_running,
                candidate_started=candidate_started,
                authentication_required=app_before.authentication_required,
            )
            state = "deployment_failed" if rollback_error is None else "rollback_failed"
            diagnostic = redact_text(str(exc))
            if rollback_error:
                diagnostic += f"\nRollback failed: {redact_text(str(rollback_error))}"
            self._fail_deployment(
                deployment_id=deployment_id,
                app_id=app_id,
                version_id=candidate.version.id,
                state=state,
                diagnostic=diagnostic,
                prior_running=rolled_back,
            )
            raise DeploymentError(diagnostic) from exc

        url = self._app_url(app_before.slug, port)
        return DeploymentResult(
            deployment_id=deployment_id,
            app_id=app_id,
            version_id=candidate.version.id,
            version_number=candidate.version.version_number,
            port=port,
            url=url,
            rolled_back=False,
        )

    def _initial_health(
        self,
        *,
        app_id: int,
        port: int,
        base_url_path: str,
    ) -> HealthResult:
        last = HealthResult(False, False, False, False, "health check did not run")
        for attempt in range(self.config.health.failure_threshold):
            last = self.health.check(
                app_id,
                host="127.0.0.1",
                port=port,
                base_url_path=base_url_path,
                timeout=self.config.health.timeout_seconds,
            )
            if last.healthy:
                return last
            if attempt + 1 < self.config.health.failure_threshold:
                self.sleep(min(self.config.runtime.command_poll_seconds, 1.0))
        return last

    def _rollback(
        self,
        *,
        app_id: int,
        slug: str,
        port: int,
        prior: dict[str, Any] | None,
        old_was_running: bool,
        candidate_started: bool,
        authentication_required: bool,
    ) -> tuple[bool, Exception | None]:
        try:
            if candidate_started and self.processes.get(app_id) is not None:
                self.processes.stop(
                    app_id,
                    timeout=self.config.runtime.stop_timeout_seconds,
                )
            if prior is None or not old_was_running:
                return False, None
            launch = self._prior_launch(
                prior=prior,
                app_id=app_id,
                slug=slug,
                port=port,
                authentication_required=authentication_required,
            )
            self._start(
                app_id=app_id,
                version_id=int(prior["id"]),
                launch=launch,
                source_dir=Path(prior["source_dir"]),
                version_number=int(prior["version_number"]),
                slug=slug,
                port=port,
            )
            health = self._initial_health(
                app_id=app_id,
                port=port,
                base_url_path=(f"apps/{slug}" if self.config.caddy.enabled else ""),
            )
            if not health.healthy:
                raise DeploymentError(health.reason)
            self.processes.mark_running(app_id)
            return True, None
        except Exception as exc:
            return False, exc

    def _prior_version(
        self,
        app_id: int,
        version_number: int | None,
    ) -> dict[str, Any] | None:
        if version_number is None:
            return None
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT id, version_number, manifest_json, source_relative_path
                FROM app_versions WHERE app_id = ? AND version_number = ?
                """,
                (app_id, version_number),
            ).fetchone()
        if row is None:
            raise DeploymentError("current version metadata is missing")
        manifest = json.loads(row["manifest_json"])
        return {
            "id": int(row["id"]),
            "version_number": int(row["version_number"]),
            "entrypoint": str(manifest["entrypoint"]),
            "source_dir": str(
                self.config.paths.data_dir / str(row["source_relative_path"])
            ),
        }

    def _prior_launch(
        self,
        *,
        prior: dict[str, Any],
        app_id: int,
        slug: str,
        port: int,
        authentication_required: bool,
    ) -> GateLaunch:
        version = int(prior["version_number"])
        source = Path(prior["source_dir"])
        runtime = (
            self.config.paths.apps_dir
            / slug
            / "runtime"
            / "versions"
            / f"{version:06d}"
        )
        python = self.preparation.uv.platform.virtualenv_python(runtime / ".venv")
        return create_gate_launch(
            runtime_dir=runtime,
            python_binary=str(python),
            app_id=app_id,
            app_slug=slug,
            version=version,
            source_dir=source,
            entrypoint=source / str(prior["entrypoint"]),
            database_path=self.config.paths.database_path,
            authentication_required=authentication_required,
            login_attempts=self.config.security.login_attempts,
            login_window_minutes=self.config.security.login_window_minutes,
            host="127.0.0.1" if self.config.caddy.enabled else "0.0.0.0",
            port=port,
            base_url_path=f"apps/{slug}" if self.config.caddy.enabled else "",
            parent_environment=self.preparation.uv.environment(),
        )

    def _start(
        self,
        *,
        app_id: int,
        version_id: int,
        launch: GateLaunch,
        source_dir: Path,
        version_number: int,
        slug: str,
        port: int,
    ) -> None:
        self.processes.start(
            app_id=app_id,
            version_id=version_id,
            command=list(launch.command),
            cwd=source_dir,
            environment=launch.environment,
            port=port,
            runtime_log=(
                self.config.paths.logs_dir
                / "apps"
                / slug
                / f"{version_number:06d}"
                / "runtime.log"
            ),
        )

    def _begin_deployment(
        self,
        *,
        app_id: int,
        version_id: int,
        kind: str,
        runtime_command_id: int | None,
    ) -> int:
        with self.database.transaction(immediate=True) as connection:
            if runtime_command_id is not None:
                connection.execute(
                    """
                    UPDATE deployments
                    SET status = 'interrupted', runtime_command_id = NULL,
                        completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE runtime_command_id = ? AND status != 'success'
                    """,
                    (runtime_command_id,),
                )
            cursor = connection.execute(
                """
                INSERT INTO deployments(
                    app_id, version_id, kind, status, runtime_command_id
                )
                VALUES (?, ?, ?, 'deploying', ?)
                """,
                (app_id, version_id, kind, runtime_command_id),
            )
            connection.execute(
                "UPDATE apps SET observed_state = 'deploying' WHERE id = ?",
                (app_id,),
            )
            Database.touch_state(connection)
        assert cursor.lastrowid is not None
        return int(cursor.lastrowid)

    def result_for_command(self, runtime_command_id: int) -> DeploymentResult | None:
        """Return a committed deployment after controller completion was interrupted."""
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT d.id AS deployment_id, d.app_id, d.version_id,
                       av.version_number, a.allocated_port, a.slug
                FROM deployments AS d
                JOIN app_versions AS av ON av.id = d.version_id
                JOIN apps AS a ON a.id = d.app_id
                WHERE d.runtime_command_id = ? AND d.status = 'success'
                """,
                (runtime_command_id,),
            ).fetchone()
        if row is None or row["allocated_port"] is None:
            return None
        port = int(row["allocated_port"])
        return DeploymentResult(
            deployment_id=int(row["deployment_id"]),
            app_id=int(row["app_id"]),
            version_id=int(row["version_id"]),
            version_number=int(row["version_number"]),
            port=port,
            url=self._app_url(str(row["slug"]), port),
            rolled_back=False,
        )

    def _promote(
        self,
        *,
        deployment_id: int,
        app_id: int,
        version_id: int,
        version_number: int,
        port: int,
    ) -> None:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE apps SET current_version = ?, desired_state = 'running',
                    observed_state = 'running', allocated_port = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (version_number, port, app_id),
            )
            connection.execute(
                "UPDATE app_versions SET status = 'deployed' WHERE id = ?",
                (version_id,),
            )
            connection.execute(
                """
                UPDATE deployments SET status = 'success',
                    completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (deployment_id,),
            )
            Database.touch_state(connection)
        self.audit.record(
            action="app.deploy",
            target_type="app",
            target_id=str(app_id),
            outcome="success",
            details={"version": version_number},
        )

    def _fail_deployment(
        self,
        *,
        deployment_id: int,
        app_id: int,
        version_id: int,
        state: str,
        diagnostic: str,
        prior_running: bool,
    ) -> None:
        observed = "running" if prior_running else state
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                "UPDATE app_versions SET status = ? WHERE id = ?",
                (state, version_id),
            )
            connection.execute(
                """
                UPDATE deployments SET status = ?, error_code = ?,
                    redacted_diagnostics = ?,
                    completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (state, state, diagnostic[:200_000], deployment_id),
            )
            connection.execute(
                "UPDATE apps SET observed_state = ? WHERE id = ?",
                (observed, app_id),
            )
            Database.touch_state(connection)
        self.audit.record(
            action="app.deploy",
            target_type="app",
            target_id=str(app_id),
            outcome=state,
        )

    def _app_url(self, slug: str, port: int) -> str:
        if self.config.caddy.enabled:
            base = self.config.public_base_url or (
                f"http://{self.config.caddy.public_host}:"
                f"{self.config.ports.caddy_public_port}"
            )
            return f"{base.rstrip('/')}/apps/{slug}"
        host = self.config.caddy.public_host
        return f"http://{host}:{port}"
