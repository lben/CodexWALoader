from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role, RuntimeState
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.runtime import (
    Controller,
    ControllerAlreadyRunning,
    RuntimeCommandError,
    RuntimeCommandService,
)
from waloader.services.health import HealthResult
from waloader.services.processes import ProcessManager


def _controller(tmp_path: Path) -> tuple[Database, object, ProcessManager]:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    return database, config, ProcessManager(database, current_platform())


def test_duplicate_controller_is_rejected_and_stale_lock_releases(
    tmp_path: Path,
) -> None:
    database, config, processes = _controller(tmp_path)
    first = Controller(database, config, processes)  # type: ignore[arg-type]
    second = Controller(database, config, processes)  # type: ignore[arg-type]
    first.start()
    try:
        with pytest.raises(ControllerAlreadyRunning):
            second.start()
        first.heartbeat()
    finally:
        first.close()
    second.start()
    second.close()


def test_idempotent_commands_are_claimed_and_completed(tmp_path: Path) -> None:
    database, config, processes = _controller(tmp_path)
    commands = RuntimeCommandService(database)
    first_id = commands.enqueue(
        idempotency_key="same",
        command="echo",
        app_id=None,
        requested_by=None,
        payload={"value": 7},
    )
    assert (
        commands.enqueue(
            idempotency_key="same",
            command="echo",
            app_id=None,
            requested_by=None,
            payload={"value": 7},
        )
        == first_id
    )
    with pytest.raises(RuntimeCommandError, match="reused"):
        commands.enqueue(
            idempotency_key="same",
            command="other",
            app_id=None,
            requested_by=None,
        )
    controller = Controller(
        database,
        config,  # type: ignore[arg-type]
        processes,
        handlers={"echo": lambda command: {"value": command.payload["value"]}},
    )
    controller.start()
    try:
        controller.run_once()
    finally:
        controller.close()
    with database.connect() as connection:
        row = connection.execute(
            "SELECT status, result_json FROM runtime_commands WHERE id = ?",
            (first_id,),
        ).fetchone()
    assert row["status"] == "completed"
    assert '"value":7' in row["result_json"]


def test_unknown_command_fails_without_crashing_controller(tmp_path: Path) -> None:
    database, config, processes = _controller(tmp_path)
    RuntimeCommandService(database).enqueue(
        idempotency_key="unknown",
        command="not-supported",
        app_id=None,
        requested_by=None,
    )
    controller = Controller(database, config, processes)  # type: ignore[arg-type]
    controller.start()
    try:
        controller.run_once()
    finally:
        controller.close()
    with database.connect() as connection:
        status = connection.execute(
            "SELECT status FROM runtime_commands WHERE idempotency_key = 'unknown'"
        ).fetchone()[0]
    assert status == "failed"


def test_handler_failure_is_recorded(tmp_path: Path) -> None:
    database, config, processes = _controller(tmp_path)
    RuntimeCommandService(database).enqueue(
        idempotency_key="boom",
        command="explode",
        app_id=None,
        requested_by=None,
    )

    def explode(_command: object) -> dict[str, object]:
        raise RuntimeError("handler failed")

    controller = Controller(
        database,
        config,  # type: ignore[arg-type]
        processes,
        handlers={"explode": explode},  # type: ignore[dict-item]
    )
    controller.start()
    try:
        controller.run_once()
    finally:
        controller.close()
    with database.connect() as connection:
        row = connection.execute(
            "SELECT status, result_json FROM runtime_commands "
            "WHERE idempotency_key = 'boom'"
        ).fetchone()
    assert row["status"] == "failed"
    assert "handler failed" in row["result_json"]


def test_new_controller_requeues_command_interrupted_by_prior_owner(
    tmp_path: Path,
) -> None:
    database, config, processes = _controller(tmp_path)
    command_id = RuntimeCommandService(database).enqueue(
        idempotency_key="interrupted",
        command="echo",
        app_id=None,
        requested_by=None,
    )
    with database.transaction(immediate=True) as connection:
        connection.execute(
            "UPDATE runtime_commands SET status = 'running', started_at = 'now' "
            "WHERE id = ?",
            (command_id,),
        )
    controller = Controller(
        database,
        config,  # type: ignore[arg-type]
        processes,
        handlers={"echo": lambda _command: {"recovered": True}},
    )
    controller.start()
    try:
        controller.run_once()
    finally:
        controller.close()
    with database.connect() as connection:
        row = connection.execute(
            "SELECT status, result_json FROM runtime_commands WHERE id = ?",
            (command_id,),
        ).fetchone()
    assert row["status"] == "completed"
    assert '"recovered":true' in row["result_json"]


def test_long_command_renews_controller_lease(tmp_path: Path) -> None:
    database, config, processes = _controller(tmp_path)
    config = replace(  # type: ignore[arg-type]
        config,
        runtime=replace(config.runtime, controller_lease_seconds=1),
    )
    RuntimeCommandService(database).enqueue(
        idempotency_key="slow",
        command="slow",
        app_id=None,
        requested_by=None,
    )
    heartbeats = 0
    controller = Controller(
        database,
        config,
        processes,
        handlers={"slow": lambda _command: _slow_result()},
    )
    original = controller.heartbeat

    def counting_heartbeat() -> None:
        nonlocal heartbeats
        heartbeats += 1
        original()

    controller.heartbeat = counting_heartbeat  # type: ignore[method-assign]
    controller.start()
    try:
        controller.run_once()
    finally:
        controller.close()
    assert heartbeats >= 2


def test_controller_invokes_due_maintenance(tmp_path: Path) -> None:
    database, config, processes = _controller(tmp_path)

    class RecordingMaintenance:
        calls = 0

        def run_due(self) -> None:
            self.calls += 1

    maintenance = RecordingMaintenance()
    controller = Controller(
        database,
        config,  # type: ignore[arg-type]
        processes,
        maintenance=maintenance,  # type: ignore[arg-type]
    )
    controller.start()
    try:
        controller.run_once()
    finally:
        controller.close()
    assert maintenance.calls == 1


def _slow_result() -> dict[str, object]:
    time.sleep(0.45)
    return {"slow": True}


def test_controller_persists_health_threshold_and_notifies_failure(
    tmp_path: Path,
) -> None:
    database, config, _processes = _controller(tmp_path)
    config = replace(
        config,  # type: ignore[arg-type]
        health=replace(
            config.health,  # type: ignore[attr-defined]
            interval_seconds=0.01,
            failure_threshold=2,
        ),
    )
    owner = UserRepository(database).create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    app = AppRepository(database).create(
        owner_id=owner.id,
        name="Health sample",
        slug="health-sample",
    )
    with database.transaction(immediate=True) as connection:
        version = connection.execute(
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
            INSERT INTO runtime_processes(
                app_id, version_id, pid, create_time, executable,
                command_fingerprint, port, observed_state
            ) VALUES (?, ?, 123, 1, 'python', 'hash', 8601, 'running')
            """,
            (app.id, int(version.lastrowid)),
        )
        connection.execute(
            """
            UPDATE apps SET observed_state = 'running', desired_state = 'running',
                allocated_port = 8601, current_version = 1
            WHERE id = ?
            """,
            (app.id,),
        )

    class StaticProcesses:
        @staticmethod
        def reconcile() -> dict[int, RuntimeState]:
            return {app.id: RuntimeState.RUNNING}

    class FailingHealth:
        @staticmethod
        def check(_app_id: int, **_kwargs: object) -> HealthResult:
            return HealthResult(False, True, True, False, "HTTP health failed")

    class RecordingNotifications:
        def __init__(self) -> None:
            self.transitions: list[tuple[RuntimeState, RuntimeState]] = []

        def observe_transition(
            self,
            _app_id: int,
            previous: RuntimeState,
            current: RuntimeState,
        ) -> None:
            self.transitions.append((previous, current))

    notifications = RecordingNotifications()
    controller = Controller(
        database,
        config,
        StaticProcesses(),  # type: ignore[arg-type]
        health=FailingHealth(),  # type: ignore[arg-type]
        notifications=notifications,  # type: ignore[arg-type]
    )
    controller.start()
    try:
        assert controller.run_once()[app.id] is RuntimeState.RUNNING
        time.sleep(0.02)
        assert controller.run_once()[app.id] is RuntimeState.FAILED
    finally:
        controller.close()
    with database.connect() as connection:
        runtime = connection.execute(
            """
            SELECT health_failure_count, last_health_check_at, failure_reason,
                   observed_state FROM runtime_processes WHERE app_id = ?
            """,
            (app.id,),
        ).fetchone()
        app_state = connection.execute(
            "SELECT observed_state FROM apps WHERE id = ?",
            (app.id,),
        ).fetchone()[0]
    assert runtime["health_failure_count"] == 2
    assert runtime["last_health_check_at"]
    assert runtime["failure_reason"] == "HTTP health failed"
    assert runtime["observed_state"] == "failed"
    assert app_state == "failed"
    assert notifications.transitions == [(RuntimeState.RUNNING, RuntimeState.FAILED)]
