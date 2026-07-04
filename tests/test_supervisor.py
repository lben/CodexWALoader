from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from waloader.config import load_config
from waloader.db import AppRepository, Database, SettingsRepository, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.runtime import RuntimeCommandService, WALoaderSupervisor
from waloader.services.authorization import Principal
from waloader.services.factory_reset import FactoryResetRequest


class FakeProcess:
    def __init__(self) -> None:
        self.poll_count = 0
        self.terminated = False

    def poll(self) -> int | None:
        self.poll_count += 1
        return None if self.poll_count == 1 else 0

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return 0


class RunningProcess(FakeProcess):
    def poll(self) -> int | None:
        return None


def test_supervisor_runs_controller_ui_and_reconcile_command(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    data = tmp_path / "state"
    config_path.write_text(
        f'[paths]\ndata_dir = "{data.as_posix()}"\n',
        encoding="utf-8",
    )
    config = load_config(config_path)
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    command_id = RuntimeCommandService(database).enqueue(
        idempotency_key="reconcile-once",
        command="reconcile",
        app_id=None,
        requested_by=None,
    )
    seen: dict[str, object] = {}
    fake = FakeProcess()

    def start(
        command: list[str],
        cwd: Path,
        environment: dict[str, str],
    ) -> FakeProcess:
        seen.update(command=command, cwd=cwd, environment=environment)
        return fake

    supervisor = WALoaderSupervisor(
        database,
        config,
        current_platform(),
        config_path=config_path,
        process_factory=start,
        sleep=lambda _seconds: None,
    )
    assert supervisor.run() == 0
    assert seen["command"][1:4] == ["-m", "streamlit", "run"]  # type: ignore[index]
    environment = seen["environment"]
    assert isinstance(environment, dict)
    assert environment["WALOADER_CONFIG_FILE"] == str(config_path.resolve())
    with database.connect() as connection:
        status = connection.execute(
            "SELECT status FROM runtime_commands WHERE id = ?",
            (command_id,),
        ).fetchone()[0]
        lease = connection.execute(
            "SELECT 1 FROM controller_leases WHERE name = 'controller'"
        ).fetchone()
    assert status == "completed"
    assert lease is None
    assert not fake.terminated


def test_supervisor_gracefully_stops_ui_on_keyboard_interrupt(
    tmp_path: Path,
) -> None:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    fake = RunningProcess()

    def start(
        _command: list[str],
        _cwd: Path,
        _environment: dict[str, str],
    ) -> RunningProcess:
        return fake

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    supervisor = WALoaderSupervisor(
        database,
        config,
        current_platform(),
        config_path=None,
        process_factory=start,
        sleep=interrupt,
    )
    assert supervisor.run() == 130
    assert fake.terminated
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT 1 FROM controller_leases WHERE name = 'controller'"
            ).fetchone()
            is None
        )


def test_supervisor_stops_ui_and_controller_before_completing_reset(
    tmp_path: Path,
) -> None:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    fake_ui = RunningProcess()
    supervisor = WALoaderSupervisor(
        database,
        config,
        current_platform(),
        config_path=None,
        process_factory=lambda _command, _cwd, _environment: fake_ui,
        sleep=lambda _seconds: None,
    )

    class PendingReset:
        def __init__(self) -> None:
            self.calls = 0
            self.completed = False
            self.config = config
            self.backups = type("Backups", (), {"config": config})()

        def next_pending_request(self) -> FactoryResetRequest | None:
            self.calls += 1
            if self.calls == 1:
                return None
            return FactoryResetRequest("request", "plan", "pending")

        def complete_request(self, request_id: str) -> None:
            assert request_id == "request"
            assert fake_ui.terminated
            with database.connect() as connection:
                assert (
                    connection.execute(
                        "SELECT 1 FROM controller_leases WHERE name = 'controller'"
                    ).fetchone()
                    is None
                )
            self.completed = True

    pending = PendingReset()
    supervisor.factory_reset = pending  # type: ignore[assignment]
    assert supervisor.run() == 0
    assert pending.completed
    assert fake_ui.terminated


def test_supervisor_auto_resumes_desired_apps_when_enabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    config = replace(
        config,
        runtime=replace(config.runtime, auto_resume_after_restart=True),
    )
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
        name="Resume sample",
        slug="resume-sample",
    )
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            INSERT INTO app_versions(
                app_id, version_number, status, bundle_sha256, manifest_json,
                sdk_version, source_relative_path, created_by
            ) VALUES (?, 1, 'deployed', 'hash', '{}', '0.1', 'source', ?)
            """,
            (app.id, owner.id),
        )
        connection.execute(
            """
            UPDATE apps SET current_version = 1, desired_state = 'running',
                observed_state = 'stopped', allocated_port = 8601
            WHERE id = ?
            """,
            (app.id,),
        )
    supervisor = WALoaderSupervisor(
        database,
        config,
        current_platform(),
        config_path=None,
        process_factory=lambda _command, _cwd, _environment: FakeProcess(),
        sleep=lambda _seconds: None,
    )
    calls: list[tuple[int, int]] = []

    def resume(principal: Principal, app_id: int) -> str:
        calls.append((principal.user_id, app_id))
        return "http://localhost:8601"

    monkeypatch.setattr(supervisor.operations, "resume", resume)
    supervisor._auto_resume()
    assert calls == [(owner.id, app.id)]
    with database.connect() as connection:
        audit = connection.execute(
            """
            SELECT outcome FROM audit_events
            WHERE action = 'app.auto_resume' AND target_id = ?
            """,
            (str(app.id),),
        ).fetchone()[0]
    assert audit == "success"


def test_supervisor_refreshes_live_overrides_but_not_listener_settings(
    tmp_path: Path,
) -> None:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    settings = SettingsRepository(database)
    settings.set("health.failure_threshold", 9, actor_id=None)
    settings.set("retention.log_days", 22, actor_id=None)
    settings.set("notifications.enabled", True, actor_id=None)
    settings.set("caddy.enabled", True, actor_id=None)
    supervisor = WALoaderSupervisor(
        database,
        config,
        current_platform(),
        config_path=None,
        process_factory=lambda _command, _cwd, _environment: FakeProcess(),
        sleep=lambda _seconds: None,
    )
    supervisor._refresh_dynamic_config()
    assert supervisor.config.health.failure_threshold == 9
    assert supervisor.config.retention.log_days == 22
    assert supervisor.config.notifications.enabled
    assert not supervisor.config.caddy.enabled
    assert supervisor.controller.config is supervisor.config
    assert supervisor.controller.maintenance is not None
    assert supervisor.controller.maintenance.config is supervisor.config
