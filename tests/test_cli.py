from __future__ import annotations

import json
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from waloader.cli import main
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.services.uv import CommandResult


def test_version_command(capsys: object) -> None:
    assert main(["version"]) == 0
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert output.startswith("WALoader ")


def test_config_validate_uses_defaults(capsys: object) -> None:
    assert main(["config", "validate"]) == 0
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert output == "Configuration is valid.\n"


def test_config_show_is_json(capsys: object) -> None:
    assert main(["config", "show"]) == 0
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert json.loads(output)["app"]["mode"] == "development"


def test_missing_explicit_config_is_error(
    tmp_path: Path,
    capsys: object,
) -> None:
    missing = tmp_path / "missing.toml"
    assert main(["config", "validate", "--config", str(missing)]) == 2
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "Configuration error:" in output
    assert str(missing) in output


def test_database_migrate_and_status(tmp_path: Path, capsys: object) -> None:
    config = tmp_path / "waloader.toml"
    data_dir = tmp_path / "data with spaces"
    config.write_text(
        f'[paths]\ndata_dir = "{data_dir.as_posix()}"\n',
        encoding="utf-8",
    )
    assert main(["db", "migrate", "--config", str(config)]) == 0
    migrated = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert migrated["pending"] == []
    assert migrated["applied"] == [
        "001_initial.sql",
        "002_version_environment.sql",
        "003_dependency_approvals.sql",
        "004_dataset_current_version.sql",
        "005_app_user_auth_version.sql",
    ]

    assert main(["db", "status", "--config", str(config)]) == 0
    status = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert status == migrated


def test_admin_bootstrap_reads_password_from_stdin(
    tmp_path: Path,
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = tmp_path / "waloader.toml"
    config.write_text(
        f'[paths]\ndata_dir = "{(tmp_path / "state").as_posix()}"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.stdin",
        StringIO("a safe administrator password\n"),
    )
    assert (
        main(
            [
                "admin",
                "bootstrap",
                "--username",
                "admin",
                "--email",
                "admin@example.test",
                "--password-stdin",
                "--config",
                str(config),
            ]
        )
        == 0
    )
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert output == "Created administrator admin.\n"
    assert "a safe administrator password" not in output

    monkeypatch.setattr(
        "sys.stdin",
        StringIO("another safe administrator password\n"),
    )
    assert (
        main(
            [
                "admin",
                "bootstrap",
                "--username",
                "second",
                "--email",
                "second@example.test",
                "--password-stdin",
                "--config",
                str(config),
            ]
        )
        == 2
    )
    error = capsys.readouterr().out  # type: ignore[attr-defined]
    assert error == "WALoader error: an administrator already exists\n"
    assert "another safe administrator password" not in error


def test_uv_preflight_command(
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "waloader.cli.UvService.preflight",
        lambda _self: CommandResult(("uv", "pip"), 0, "preflight ok", ""),
    )
    assert main(["uv", "preflight"]) == 0
    assert capsys.readouterr().out == "preflight ok\n"  # type: ignore[attr-defined]


def test_serve_uses_streamlit_and_passes_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = tmp_path / "waloader.toml"
    config.write_text(
        f'[paths]\ndata_dir = "{(tmp_path / "state").as_posix()}"\n',
        encoding="utf-8",
    )
    seen: dict[str, object] = {}

    def run(command: list[str], **kwargs: object) -> object:
        seen.update(command=command, **kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("waloader.cli.subprocess.run", run)
    assert main(["serve", "--config", str(config)]) == 0
    command = seen["command"]
    assert isinstance(command, list)
    assert command[1:4] == ["-m", "streamlit", "run"]
    environment = seen["env"]
    assert isinstance(environment, dict)
    assert environment["WALOADER_CONFIG_FILE"] == str(config)
    assert seen["shell"] is False


def test_runtime_and_caddy_inspection_commands(
    tmp_path: Path,
    capsys: object,
) -> None:
    data = tmp_path / "state"
    config = tmp_path / "waloader.toml"
    config.write_text(
        f'[paths]\ndata_dir = "{data.as_posix()}"\n',
        encoding="utf-8",
    )
    database = Database(data / "waloader.db")
    database.migrate()
    owner = UserRepository(database).create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    AppRepository(database).create(
        owner_id=owner.id,
        name="Sample",
        slug="sample",
    )
    config_args = ["--config", str(config)]

    assert main(["app", "list", *config_args]) == 0
    assert json.loads(capsys.readouterr().out)[0]["slug"] == "sample"  # type: ignore[attr-defined]
    assert main(["app", "status", "sample", *config_args]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "created"  # type: ignore[attr-defined]
    assert main(["app", "reconcile", *config_args]) == 0
    assert json.loads(capsys.readouterr().out) == {}  # type: ignore[attr-defined]
    assert main(["controller", "status", *config_args]) == 0
    assert json.loads(capsys.readouterr().out) == {"running": False}  # type: ignore[attr-defined]
    assert main(["controller", "run-once", *config_args]) == 0
    assert json.loads(capsys.readouterr().out) == {}  # type: ignore[attr-defined]
    assert main(["caddy", "generate", *config_args]) == 0
    assert "Caddyfile" in capsys.readouterr().out  # type: ignore[attr-defined]
    assert main(["caddy", "status", *config_args]) == 0
    assert json.loads(capsys.readouterr().out)["running"] is False  # type: ignore[attr-defined]


def test_backup_restore_and_cleanup_commands(tmp_path: Path, capsys: object) -> None:
    data = tmp_path / "state"
    config = tmp_path / "waloader.toml"
    config.write_text(
        f'[paths]\ndata_dir = "{data.as_posix()}"\n',
        encoding="utf-8",
    )
    database = Database(data / "waloader.db")
    database.migrate()
    config_args = ["--config", str(config)]
    assert main(["backup", "create", "--name", "cli-backup", *config_args]) == 0
    created = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert created["name"] == "cli-backup"
    assert created["valid"] is True
    assert main(["backup", "list", *config_args]) == 0
    assert json.loads(capsys.readouterr().out)[0]["name"] == "cli-backup"  # type: ignore[attr-defined]
    assert main(["backup", "verify", "cli-backup", *config_args]) == 0
    assert json.loads(capsys.readouterr().out)["valid"] is True  # type: ignore[attr-defined]
    assert main(["restore", "plan", "cli-backup", *config_args]) == 0
    assert json.loads(capsys.readouterr().out)["safety_backup_required"] is True  # type: ignore[attr-defined]
    assert main(["restore", "apply", "cli-backup", *config_args]) == 2
    assert "explicit confirmation" in capsys.readouterr().out  # type: ignore[attr-defined]
    assert main(["cleanup", "run", *config_args]) == 0
    assert "logs_deleted" in json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
