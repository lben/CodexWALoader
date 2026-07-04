from __future__ import annotations

import json
import shutil
from io import StringIO
from pathlib import Path
from typing import Any

import pytest

from waloader.cli import main
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.platform import PlatformAdapter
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
        "006_runtime_health.sql",
        "007_runtime_command_deployments.sql",
        "008_portable_archives.sql",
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


def test_factory_reset_cli_plan_and_apply_require_protected_stdin_password(
    tmp_path: Path,
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = tmp_path / "waloader.toml"
    data = tmp_path / "factory reset state"
    config.write_text(
        f'[paths]\ndata_dir = "{data.as_posix()}"\n',
        encoding="utf-8",
    )
    password = "a safe administrator password"
    monkeypatch.setattr("sys.stdin", StringIO(f"{password}\n"))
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
    capsys.readouterr()  # type: ignore[attr-defined]

    base = [
        "--as-admin",
        "admin",
        "--password-stdin",
        "--config",
        str(config),
    ]
    monkeypatch.setattr("sys.stdin", StringIO(f"{password}\n"))
    assert main(["admin", "factory-reset", "plan", *base]) == 0
    plan = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert plan["confirmation_phrase"] == "RESET WALOADER"
    assert plan["mandatory_backup"]["scope"] == "full"
    assert plan["mandatory_backup"]["protection_days"] == 183
    assert password not in json.dumps(plan)

    monkeypatch.setattr("sys.stdin", StringIO(f"{password}\n"))
    assert (
        main(
            [
                "admin",
                "factory-reset",
                "apply",
                "--plan-token",
                plan["plan_token"],
                "--confirm",
                "RESET WALOADER",
                *base,
            ]
        )
        == 0
    )
    applied_output = capsys.readouterr().out  # type: ignore[attr-defined]
    applied = json.loads(applied_output)
    assert applied["bootstrap_required"] is True
    assert applied["backup"]["purpose"] == "factory-reset"
    assert applied["backup"]["protected_until"] is not None
    assert password not in applied_output
    with Database(data / "waloader.db").connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0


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

    def run(supervisor: Any) -> int:
        seen["command"] = supervisor._ui_command()
        seen["environment"] = supervisor._environment()
        return 0

    monkeypatch.setattr("waloader.cli.WALoaderSupervisor.run", run)
    assert main(["serve", "--config", str(config)]) == 0
    command = seen["command"]
    assert isinstance(command, list)
    assert command[1:4] == ["-m", "streamlit", "run"]
    environment = seen["environment"]
    assert isinstance(environment, dict)
    assert environment["WALOADER_CONFIG_FILE"] == str(config.resolve())
    assert (tmp_path / "state/waloader.db").is_file()


def test_runtime_and_caddy_inspection_commands(
    tmp_path: Path,
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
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
    UserRepository(database).create(
        username="admin",
        email="admin@example.test",
        role=Role.ADMIN,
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
    admin_args = ["--as-admin", "admin", *config_args]
    assert main(["app", "health", "sample", *admin_args]) == 0
    assert json.loads(capsys.readouterr().out)["healthy"] is False  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "waloader.cli.AppOperationService.read_log",
        lambda _self, _principal, _app_id: "safe runtime log\n",
    )
    assert main(["app", "logs", "sample", *admin_args]) == 0
    assert capsys.readouterr().out == "safe runtime log\n"  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "waloader.cli.ControllerRequestService.resume",
        lambda _self, _principal, _app_id: "http://localhost:8601",
    )
    monkeypatch.setattr(
        "waloader.cli.ControllerRequestService.restart",
        lambda _self, _principal, _app_id: "http://localhost:8601",
    )
    monkeypatch.setattr(
        "waloader.cli.ControllerRequestService.reconcile",
        lambda _self, _principal: {},
    )
    assert main(["app", "start", "sample", *admin_args]) == 0
    assert capsys.readouterr().out == "http://localhost:8601\n"  # type: ignore[attr-defined]
    assert main(["app", "resume", "sample", *admin_args]) == 0
    assert capsys.readouterr().out == "http://localhost:8601\n"  # type: ignore[attr-defined]
    assert main(["app", "restart", "sample", *admin_args]) == 0
    assert capsys.readouterr().out == "http://localhost:8601\n"  # type: ignore[attr-defined]
    assert main(["app", "reconcile", *admin_args]) == 0
    assert json.loads(capsys.readouterr().out) == {}  # type: ignore[attr-defined]
    assert main(["controller", "status", *config_args]) == 0
    assert json.loads(capsys.readouterr().out) == {"running": False}  # type: ignore[attr-defined]
    assert main(["controller", "run-once", *config_args]) == 0
    assert json.loads(capsys.readouterr().out) == {}  # type: ignore[attr-defined]
    assert main(["caddy", "generate", *config_args]) == 0
    assert "Caddyfile" in capsys.readouterr().out  # type: ignore[attr-defined]
    assert main(["caddy", "status", *config_args]) == 0
    assert json.loads(capsys.readouterr().out)["running"] is False  # type: ignore[attr-defined]


def test_backup_restore_and_cleanup_commands(
    tmp_path: Path,
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "state"
    config = tmp_path / "waloader.toml"
    config.write_text(
        f'[paths]\ndata_dir = "{data.as_posix()}"\n',
        encoding="utf-8",
    )
    database = Database(data / "waloader.db")
    database.migrate()
    UserRepository(database).create(
        username="admin",
        email="admin@example.test",
        role=Role.ADMIN,
        password_hash="hash",
    )
    config_args = ["--config", str(config)]
    assert main(["backup", "create", "--name", "cli-backup", *config_args]) == 0
    created = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert created["name"] == "cli-backup"
    assert created["valid"] is True
    assert created["scope"] == "full"
    assert created["format_version"] == 2
    assert main(["backup", "list", *config_args]) == 0
    assert json.loads(capsys.readouterr().out)[0]["name"] == "cli-backup"  # type: ignore[attr-defined]
    assert main(["backup", "verify", "cli-backup", *config_args]) == 0
    assert json.loads(capsys.readouterr().out)["valid"] is True  # type: ignore[attr-defined]
    assert main(["restore", "plan", "cli-backup", *config_args]) == 0
    assert json.loads(capsys.readouterr().out)["safety_backup_required"] is True  # type: ignore[attr-defined]
    assert main(["restore", "apply", "cli-backup", *config_args]) == 2
    assert "explicit confirmation" in capsys.readouterr().out  # type: ignore[attr-defined]
    assert (
        main(
            [
                "backup",
                "create",
                "--name",
                "platform-cli",
                "--scope",
                "platform",
                *config_args,
            ]
        )
        == 2
    )
    assert "--as-admin" in capsys.readouterr().out  # type: ignore[attr-defined]
    assert (
        main(
            [
                "backup",
                "create",
                "--name",
                "platform-cli",
                "--scope",
                "platform",
                "--as-admin",
                "admin",
                *config_args,
            ]
        )
        == 0
    )
    platform = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert platform["scope"] == "platform"
    assert platform["includes_app_data"] is False
    assert (
        main(
            [
                "restore",
                "plan",
                "platform-cli",
                "--as-admin",
                "admin",
                *config_args,
            ]
        )
        == 0
    )
    platform_plan = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert platform_plan["import"]["mode"] == "platform-replace"
    assert platform_plan["import"]["applicable"] is True
    monkeypatch.setattr(
        "waloader.cli.ControllerRequestService.run_maintenance",
        lambda _self, _principal: {"ran": True, "logs_deleted": 0},
    )
    assert main(["cleanup", "run", "--as-admin", "admin", *config_args]) == 0
    assert "logs_deleted" in json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]


def test_child_app_migration_cli_export_verify_plan_and_import(
    tmp_path: Path,
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        PlatformAdapter,
        "is_port_available",
        staticmethod(lambda _host, _port: True),
    )
    source_data = tmp_path / "source ü data"
    source_config = tmp_path / "source config.toml"
    source_config.write_text(
        f'[paths]\ndata_dir = "{source_data.as_posix()}"\n',
        encoding="utf-8",
    )
    source_database = Database(source_data / "waloader.db")
    source_database.migrate()
    UserRepository(source_database).create(
        username="admin",
        email="source-admin@example.test",
        role=Role.ADMIN,
        password_hash="hash",
    )
    owner = UserRepository(source_database).create(
        username="owner",
        email="source-owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    AppRepository(source_database).create(
        owner_id=owner.id,
        name="Sample",
        slug="sample",
    )
    source_args = [
        "--as-admin",
        "admin",
        "--config",
        str(source_config),
    ]
    with source_database.connect() as connection:
        source_app_id = int(
            connection.execute("SELECT id FROM apps WHERE slug = 'sample'").fetchone()[
                0
            ]
        )
    assert (
        main(
            [
                "migration",
                "app",
                "export",
                "--name",
                "cli-app-migration",
                "--app-id",
                str(source_app_id),
                *source_args,
            ]
        )
        == 0
    )
    exported = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert exported["purpose"] == "migration"
    assert exported["scope"] == "apps"

    target_data = tmp_path / "target é data"
    target_config = tmp_path / "target config.toml"
    target_config.write_text(
        f'[paths]\ndata_dir = "{target_data.as_posix()}"\n',
        encoding="utf-8",
    )
    target_database = Database(target_data / "waloader.db")
    target_database.migrate()
    UserRepository(target_database).create(
        username="target-admin",
        email="target-admin@example.test",
        role=Role.ADMIN,
        password_hash="hash",
    )
    UserRepository(target_database).create(
        username="owner",
        email="target-owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    shutil.copytree(
        source_data / "backups" / "cli-app-migration",
        target_data / "backups" / "cli-app-migration",
    )
    target_args = [
        "--as-admin",
        "target-admin",
        "--config",
        str(target_config),
    ]
    assert (
        main(
            [
                "migration",
                "app",
                "verify",
                "cli-app-migration",
                *target_args,
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["valid"] is True  # type: ignore[attr-defined]
    assert (
        main(
            [
                "migration",
                "app",
                "plan",
                "cli-app-migration",
                "--owner-map",
                "owner=owner",
                *target_args,
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["import"]["applicable"] is True  # type: ignore[attr-defined]
    assert (
        main(
            [
                "migration",
                "app",
                "import",
                "cli-app-migration",
                "--confirm",
                "--owner-map",
                "owner=owner",
                *target_args,
            ]
        )
        == 0
    )
    imported = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert imported["import"]["mode"] == "app-merge"
    with target_database.connect() as connection:
        row = connection.execute(
            "SELECT observed_state, allocated_port FROM apps WHERE slug = 'sample'"
        ).fetchone()
    assert row["observed_state"] == "stopped"
    assert int(row["allocated_port"]) >= 8601


def test_startup_generation_command(tmp_path: Path, capsys: object) -> None:
    data = tmp_path / "state"
    config = tmp_path / "waloader.toml"
    config.write_text(
        f'[paths]\ndata_dir = "{data.as_posix()}"\n',
        encoding="utf-8",
    )
    assert (
        main(
            [
                "startup",
                "generate",
                "--target",
                "all",
                "--config",
                str(config),
            ]
        )
        == 0
    )
    generated = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert {item["target"] for item in generated} == {
        "systemd",
        "windows",
        "launchd",
    }
    assert all(Path(item["path"]).is_file() for item in generated)


def test_platform_user_and_settings_admin_cli(
    tmp_path: Path,
    capsys: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "state"
    config = tmp_path / "waloader.toml"
    config.write_text(
        f'[paths]\ndata_dir = "{data.as_posix()}"\n',
        encoding="utf-8",
    )
    database = Database(data / "waloader.db")
    database.migrate()
    UserRepository(database).create(
        username="admin",
        email="admin@example.test",
        role=Role.ADMIN,
        password_hash="not-used-by-local-cli",
    )
    base = ["--as-admin", "admin", "--config", str(config)]
    monkeypatch.setattr("sys.stdin", StringIO("new owner password\n"))
    assert (
        main(
            [
                "admin",
                "user",
                "create",
                "--username",
                "owner",
                "--email",
                "owner@example.test",
                "--role",
                "app_owner",
                "--password-stdin",
                *base,
            ]
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert created["role"] == "app_owner"
    owner_id = created["id"]
    assert (
        main(
            [
                "admin",
                "user",
                "update",
                str(owner_id),
                "--username",
                "renamed-owner",
                "--email",
                "renamed-owner@example.test",
                "--role",
                "app_owner",
                *base,
            ]
        )
        == 0
    )
    updated = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert updated["username"] == "renamed-owner"
    assert (
        main(
            [
                "admin",
                "user",
                "deactivate",
                str(owner_id),
                "--confirm",
                *base,
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["active"] is False  # type: ignore[attr-defined]
    monkeypatch.setattr("sys.stdin", StringIO("reset owner password\n"))
    assert (
        main(
            [
                "admin",
                "user",
                "reset-password",
                str(owner_id),
                "--confirm",
                "--password-stdin",
                *base,
            ]
        )
        == 0
    )
    assert "Reset platform user" in capsys.readouterr().out  # type: ignore[attr-defined]
    assert main(["admin", "user", "list", *base]) == 0
    listed = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert {item["username"] for item in listed} == {"admin", "renamed-owner"}

    assert (
        main(
            [
                "settings",
                "set",
                "retention.log_days",
                "45",
                *base,
            ]
        )
        == 0
    )
    changed = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert changed["value"] == 45
    assert main(["settings", "list", *base]) == 0
    settings = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    selected = next(item for item in settings if item["key"] == "retention.log_days")
    assert selected["overridden"] is True
    assert main(["settings", "clear", "retention.log_days", *base]) == 2
    assert "--confirm" in capsys.readouterr().out  # type: ignore[attr-defined]
    assert (
        main(
            [
                "settings",
                "clear",
                "retention.log_days",
                "--confirm",
                *base,
            ]
        )
        == 0
    )
    assert capsys.readouterr().out == "Override removed.\n"  # type: ignore[attr-defined]
