from __future__ import annotations

from pathlib import Path

from waloader.config import load_config
from waloader.db import Database
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.runtime import RuntimeCommandService, WALoaderSupervisor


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
