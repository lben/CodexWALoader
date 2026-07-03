from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.services.caddy import CaddyService
from waloader.services.uv import CommandResult, CommandRunner


class CaddyRunner(CommandRunner):
    def __init__(self) -> None:
        super().__init__()
        self.commands: list[tuple[str, ...]] = []

    def run(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout: float,
    ) -> CommandResult:
        del cwd, env, timeout
        self.commands.append(tuple(command))
        return CommandResult(tuple(command), 0, "", "")


def test_caddyfile_generation_validation_and_reload(tmp_path: Path) -> None:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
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
        name="Positions",
        slug="positions",
    )
    with database.transaction(immediate=True) as connection:
        connection.execute(
            "UPDATE apps SET allocated_port = 8601 WHERE id = ?",
            (app.id,),
        )
    runner = CaddyRunner()
    service = CaddyService(
        database,
        config,
        current_platform(),
        runner=runner,
    )
    rendered = service.render()
    assert "handle /waloader*" in rendered
    assert "handle /apps/positions*" in rendered
    assert "reverse_proxy 127.0.0.1:8601" in rendered
    path = service.generate()
    assert path.read_text() == rendered
    service.validate()
    service.reload()
    assert runner.commands[0][1] == "validate"
    assert runner.commands[1][1] == "reload"
    assert service.status() is None


def test_caddy_command_uses_absolute_config_with_relative_data_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    config = load_config(environ={"WALOADER_DATA_DIR": "relative state"})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    runner = CaddyRunner()
    CaddyService(
        database,
        config,
        current_platform(),
        runner=runner,
    ).validate()
    config_argument = Path(runner.commands[0][3])
    assert config_argument.is_absolute()
    assert config_argument.is_file()


def test_caddy_verified_process_wrapper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    runner = CaddyRunner()
    platform = current_platform()
    native_launch = platform.launch

    def launch_sleep(
        _command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        stdout: object,
        stderr: object,
    ) -> object:
        del env
        return native_launch(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=cwd,
            env=dict(os.environ),
            stdout=stdout,  # type: ignore[arg-type]
            stderr=stderr,  # type: ignore[arg-type]
        )

    monkeypatch.setattr(platform, "launch", launch_sleep)
    service = CaddyService(database, config, platform, runner=runner)
    identity = service.start()
    assert identity.matches_live_process()
    assert service.status() == identity
    service.stop(timeout=2)
    assert service.status() is None
