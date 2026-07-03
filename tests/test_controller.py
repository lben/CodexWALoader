from __future__ import annotations

from pathlib import Path

import pytest

from waloader.config import load_config
from waloader.db import Database
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.runtime import (
    Controller,
    ControllerAlreadyRunning,
    RuntimeCommandService,
)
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
        )
        == first_id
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
