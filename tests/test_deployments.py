from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from waloader.config import AppConfig, load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.runtime import RuntimeCommandService
from waloader.services.authorization import Principal
from waloader.services.deployments import DeploymentError, DeploymentService
from waloader.services.health import HealthResult
from waloader.services.uv import UvError


class FakeUv:
    platform = current_platform()

    @staticmethod
    def environment() -> dict[str, str]:
        return {"SAFE": "yes"}


class FakePreparation:
    def __init__(
        self, database: Database, config: AppConfig, *, fail: bool = False
    ) -> None:
        self.database = database
        self.config = config
        self.fail = fail
        self.uv = FakeUv()

    def prepare(
        self, *, principal: Principal, app_id: int, **_kwargs: object
    ) -> object:
        if self.fail:
            raise UvError("dependency install failed")
        with self.database.transaction(immediate=True) as connection:
            number = int(
                connection.execute(
                    "SELECT COALESCE(MAX(version_number), 0) + 1 FROM app_versions "
                    "WHERE app_id = ?",
                    (app_id,),
                ).fetchone()[0]
            )
            app = connection.execute(
                "SELECT slug FROM apps WHERE id = ?",
                (app_id,),
            ).fetchone()
            source_relative = f"apps/{app['slug']}/versions/{number:06d}/source"
            cursor = connection.execute(
                """
                INSERT INTO app_versions(
                    app_id, version_number, status, bundle_sha256, manifest_json,
                    sdk_version, source_relative_path, created_by
                ) VALUES (?, ?, 'ready', 'hash', ?, '0.1', ?, ?)
                """,
                (
                    app_id,
                    number,
                    json.dumps({"entrypoint": "app.py"}),
                    source_relative,
                    principal.user_id,
                ),
            )
        source = self.config.paths.data_dir / source_relative
        source.mkdir(parents=True)
        (source / "app.py").write_text("print('candidate')\n", encoding="utf-8")
        environment = (
            self.config.paths.apps_dir
            / app["slug"]
            / "runtime"
            / "versions"
            / f"{number:06d}"
            / ".venv"
        )
        environment.mkdir(parents=True)
        candidate = SimpleNamespace(
            version=SimpleNamespace(
                id=int(cursor.lastrowid),
                version_number=number,
                source_dir=source,
                entrypoint=source / "app.py",
                environment_dir=environment,
            ),
            environment=SimpleNamespace(
                python=environment / "bin/python",
            ),
        )
        return candidate


class FakePorts:
    def __init__(self, port: int = 8601) -> None:
        self.port = port

    def reserve(self, app_id: int) -> int:
        del app_id
        return self.port


class FakeProcesses:
    def __init__(
        self,
        *,
        running: bool = False,
        current_version_id: int | None = None,
        fail_versions: set[int] | None = None,
    ) -> None:
        self.running = running
        self.current_version_id = current_version_id
        self.fail_versions = fail_versions or set()
        self.started: list[int] = []
        self.start_arguments: list[dict[str, object]] = []

    def get(self, app_id: int) -> object | None:
        del app_id
        return SimpleNamespace() if self.running else None

    def stop(self, app_id: int, *, timeout: float) -> None:
        del app_id, timeout
        self.running = False

    def start(self, *, version_id: int, **kwargs: object) -> None:
        self.started.append(version_id)
        self.start_arguments.append(kwargs)
        if version_id in self.fail_versions:
            raise RuntimeError(f"launch failed for {version_id}")
        self.current_version_id = version_id
        self.running = True

    def mark_running(self, app_id: int) -> None:
        del app_id


class FakeHealth:
    def __init__(self, processes: FakeProcesses, healthy_versions: set[int]) -> None:
        self.processes = processes
        self.healthy_versions = healthy_versions

    def check(self, app_id: int, **_kwargs: object) -> HealthResult:
        del app_id
        healthy = self.processes.current_version_id in self.healthy_versions
        return HealthResult(
            healthy,
            self.processes.running,
            healthy,
            healthy,
            "" if healthy else "candidate did not become healthy",
        )


class FakeCaddy:
    def __init__(self, *, fail_reload: bool = False) -> None:
        self.fail_reload = fail_reload
        self.validated = 0
        self.reloaded = 0

    def validate(self) -> None:
        self.validated += 1

    def reload(self) -> None:
        self.reloaded += 1
        if self.fail_reload:
            raise RuntimeError("Caddy reload failed")


def setup_app(
    tmp_path: Path,
    *,
    prior: bool,
    caddy_enabled: bool = False,
) -> tuple[Database, AppConfig, Principal, int, int | None]:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    if caddy_enabled:
        config = replace(config, caddy=replace(config.caddy, enabled=True))
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    owner = UserRepository(database).create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    app = AppRepository(database).create(
        owner_id=owner.id,
        name="Sample",
        slug="sample",
    )
    prior_id: int | None = None
    if prior:
        source = config.paths.apps_dir / "sample/versions/000001/source"
        source.mkdir(parents=True)
        (source / "app.py").write_text("print('old')\n", encoding="utf-8")
        runtime = config.paths.apps_dir / "sample/runtime/versions/000001/.venv"
        runtime.mkdir(parents=True)
        with database.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                INSERT INTO app_versions(
                    app_id, version_number, status, bundle_sha256, manifest_json,
                    sdk_version, source_relative_path, created_by
                ) VALUES (?, 1, 'deployed', 'old', ?, '0.1',
                          'apps/sample/versions/000001/source', ?)
                """,
                (app.id, json.dumps({"entrypoint": "app.py"}), owner.id),
            )
            connection.execute(
                """
                UPDATE apps SET current_version = 1, allocated_port = 8601,
                    desired_state = 'running', observed_state = 'running'
                WHERE id = ?
                """,
                (app.id,),
            )
        prior_id = int(cursor.lastrowid)
    return database, config, Principal(owner.id, Role.APP_OWNER), app.id, prior_id


def service(
    database: Database,
    config: AppConfig,
    processes: FakeProcesses,
    healthy_versions: set[int],
    *,
    preparation_fails: bool = False,
    caddy: FakeCaddy | None = None,
) -> DeploymentService:
    return DeploymentService(
        database,
        config,
        FakePreparation(database, config, fail=preparation_fails),  # type: ignore[arg-type]
        FakePorts(),  # type: ignore[arg-type]
        processes,  # type: ignore[arg-type]
        FakeHealth(processes, healthy_versions),  # type: ignore[arg-type]
        caddy or FakeCaddy(),  # type: ignore[arg-type]
        sleep=lambda _seconds: None,
    )


def test_initial_deployment_promotes_only_after_health(tmp_path: Path) -> None:
    database, config, principal, app_id, _prior = setup_app(tmp_path, prior=False)
    processes = FakeProcesses()
    result = service(database, config, processes, {1}).deploy(
        principal=principal,
        app_id=app_id,
        bundle_payload=b"bundle",
        sdk_project_dir=Path("sdk"),
    )
    assert result.version_number == 1
    assert processes.started == [1]
    with database.connect() as connection:
        app = connection.execute(
            "SELECT current_version, observed_state FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()
        deployment = connection.execute(
            "SELECT status FROM deployments WHERE id = ?",
            (result.deployment_id,),
        ).fetchone()[0]
    assert tuple(app) == (1, "running")
    assert deployment == "success"


def test_successful_controller_deployment_is_idempotently_recovered(
    tmp_path: Path,
) -> None:
    database, config, principal, app_id, _prior = setup_app(tmp_path, prior=False)
    processes = FakeProcesses()
    deployments = service(database, config, processes, {1})
    command_id = RuntimeCommandService(database).enqueue(
        idempotency_key="deploy-once",
        command="app.deploy",
        app_id=app_id,
        requested_by=principal.user_id,
    )
    first = deployments.deploy(
        principal=principal,
        app_id=app_id,
        bundle_payload=b"bundle",
        sdk_project_dir=Path("sdk"),
        runtime_command_id=command_id,
    )
    recovered = deployments.deploy(
        principal=principal,
        app_id=app_id,
        bundle_payload=b"bundle",
        sdk_project_dir=Path("sdk"),
        runtime_command_id=command_id,
    )
    assert recovered == first
    assert processes.started == [1]
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM app_versions WHERE app_id = ?",
                (app_id,),
            ).fetchone()[0]
            == 1
        )


def test_authenticated_direct_listener_still_runs_mandatory_wrapper(
    tmp_path: Path,
) -> None:
    database, config, principal, app_id, _prior = setup_app(tmp_path, prior=False)
    with database.transaction(immediate=True) as connection:
        connection.execute(
            "UPDATE apps SET authentication_required = 1 WHERE id = ?",
            (app_id,),
        )
    processes = FakeProcesses()
    service(database, config, processes, {1}).deploy(
        principal=principal,
        app_id=app_id,
        bundle_payload=b"bundle",
        sdk_project_dir=Path("sdk"),
    )
    command = list(processes.start_arguments[0]["command"])
    address_index = command.index("--server.address")
    assert command[address_index + 1] == "0.0.0.0"
    assert any(str(item).endswith("waloader_gate.py") for item in command)
    assert not any(str(item).endswith("/source/app.py") for item in command)
    environment = processes.start_arguments[0]["environment"]
    assert isinstance(environment, dict)
    context_path = Path(environment["WALOADER_CONTEXT_FILE"])
    context = json.loads(context_path.read_text(encoding="utf-8"))
    assert context["authentication_required"] is True


def test_failed_update_restarts_prior_and_keeps_current(tmp_path: Path) -> None:
    database, config, principal, app_id, prior_id = setup_app(tmp_path, prior=True)
    assert prior_id is not None
    processes = FakeProcesses(running=True, current_version_id=prior_id)
    with pytest.raises(DeploymentError, match="did not become healthy"):
        service(database, config, processes, {prior_id}).deploy(
            principal=principal,
            app_id=app_id,
            bundle_payload=b"bundle",
            sdk_project_dir=Path("sdk"),
            kind="update",
        )
    assert processes.started == [prior_id + 1, prior_id]
    with database.connect() as connection:
        app = connection.execute(
            "SELECT current_version, observed_state FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()
        candidate = connection.execute(
            "SELECT status FROM app_versions WHERE version_number = 2"
        ).fetchone()[0]
    assert tuple(app) == (1, "running")
    assert candidate == "deployment_failed"


def test_launch_and_rollback_failure_is_explicit(tmp_path: Path) -> None:
    database, config, principal, app_id, prior_id = setup_app(tmp_path, prior=True)
    assert prior_id is not None
    processes = FakeProcesses(
        running=True,
        current_version_id=prior_id,
        fail_versions={prior_id, prior_id + 1},
    )
    with pytest.raises(DeploymentError, match="Rollback failed"):
        service(database, config, processes, set()).deploy(
            principal=principal,
            app_id=app_id,
            bundle_payload=b"bundle",
            sdk_project_dir=Path("sdk"),
            kind="update",
        )
    with database.connect() as connection:
        app_state = connection.execute(
            "SELECT observed_state FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()[0]
        deployment_state = connection.execute(
            "SELECT status FROM deployments ORDER BY id DESC"
        ).fetchone()[0]
    assert app_state == "rollback_failed"
    assert deployment_state == "rollback_failed"


def test_caddy_reload_failure_does_not_promote(tmp_path: Path) -> None:
    database, config, principal, app_id, _prior = setup_app(
        tmp_path,
        prior=False,
        caddy_enabled=True,
    )
    processes = FakeProcesses()
    caddy = FakeCaddy(fail_reload=True)
    with pytest.raises(DeploymentError, match="Caddy reload failed"):
        service(database, config, processes, {1}, caddy=caddy).deploy(
            principal=principal,
            app_id=app_id,
            bundle_payload=b"bundle",
            sdk_project_dir=Path("sdk"),
        )
    with database.connect() as connection:
        current = connection.execute(
            "SELECT current_version FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()[0]
    assert current is None
    assert caddy.validated == 1
    assert caddy.reloaded == 1


def test_preparation_failure_never_stops_prior(tmp_path: Path) -> None:
    database, config, principal, app_id, prior_id = setup_app(tmp_path, prior=True)
    processes = FakeProcesses(running=True, current_version_id=prior_id)
    with pytest.raises(UvError, match="dependency install"):
        service(
            database,
            config,
            processes,
            set(),
            preparation_fails=True,
        ).deploy(
            principal=principal,
            app_id=app_id,
            bundle_payload=b"bundle",
            sdk_project_dir=Path("sdk"),
            kind="update",
        )
    assert processes.running
    assert processes.started == []
