"""Portable command-line entry point for WALoader."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from waloader import __version__
from waloader.config import ConfigError, load_config
from waloader.db import Database, DatabaseError
from waloader.paths import PathSafetyError, ensure_owned_directories
from waloader.platform import current_platform
from waloader.runtime import Controller, ControllerAlreadyRunning
from waloader.services import (
    AuthenticationError,
    AuthenticationService,
    PasswordPolicyError,
)
from waloader.services.caddy import CaddyError, CaddyService
from waloader.services.processes import ProcessManager, ProcessManagerError
from waloader.services.uv import UvError, UvService


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="waloader",
        description="Operate the WALoader Streamlit application platform.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version", help="Show the WALoader version.")

    config = commands.add_parser("config", help="Validate or display configuration.")
    config_commands = config.add_subparsers(dest="config_command", required=True)
    for name, help_text in (
        ("validate", "Validate configuration and derived defaults."),
        ("show", "Display effective nonsecret configuration as JSON."),
    ):
        command = config_commands.add_parser(name, help=help_text)
        command.add_argument(
            "--config",
            type=Path,
            default=None,
            help="TOML file to load. Defaults to config/waloader.toml when present.",
        )

    database = commands.add_parser("db", help="Manage the WALoader database.")
    database_commands = database.add_subparsers(dest="db_command", required=True)
    for name, help_text in (
        ("migrate", "Apply pending database migrations."),
        ("status", "Display applied and pending database migrations."),
    ):
        command = database_commands.add_parser(name, help=help_text)
        command.add_argument("--config", type=Path, default=None)

    admin = commands.add_parser("admin", help="Admin bootstrap and recovery tools.")
    admin_commands = admin.add_subparsers(dest="admin_command", required=True)
    bootstrap = admin_commands.add_parser(
        "bootstrap",
        help="Create the first WALoader administrator.",
    )
    bootstrap.add_argument("--username", required=True)
    bootstrap.add_argument("--email", required=True)
    bootstrap.add_argument("--config", type=Path, default=None)
    bootstrap.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read one password line from stdin instead of prompting.",
    )

    uv = commands.add_parser("uv", help="Validate the configured uv environment.")
    uv_commands = uv.add_subparsers(dest="uv_command", required=True)
    preflight = uv_commands.add_parser(
        "preflight",
        help="Dry-run configured preflight packages.",
    )
    preflight.add_argument("--config", type=Path, default=None)

    app = commands.add_parser("app", help="Inspect and operate child app processes.")
    app_commands = app.add_subparsers(dest="app_command", required=True)
    for name in ("list", "reconcile"):
        command = app_commands.add_parser(name)
        command.add_argument("--config", type=Path, default=None)
    for name in ("status", "stop"):
        command = app_commands.add_parser(name)
        command.add_argument("slug")
        command.add_argument("--config", type=Path, default=None)

    caddy = commands.add_parser("caddy", help="Generate and operate Caddy routing.")
    caddy_commands = caddy.add_subparsers(dest="caddy_command", required=True)
    for name in ("generate", "validate", "start", "stop", "reload", "status"):
        command = caddy_commands.add_parser(name)
        command.add_argument("--config", type=Path, default=None)

    controller = commands.add_parser(
        "controller", help="Inspect or run the controller."
    )
    controller_commands = controller.add_subparsers(
        dest="controller_command",
        required=True,
    )
    for name in ("status", "run-once"):
        command = controller_commands.add_parser(name)
        command.add_argument("--config", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    args = _parser().parse_args(argv)
    if args.command == "version":
        print(f"WALoader {__version__}")
        return 0

    try:
        config = load_config(args.config)
        if args.command == "db":
            ensure_owned_directories(config.paths)
            database = Database(config.paths.database_path)
            status = (
                database.migrate()
                if args.db_command == "migrate"
                else database.migration_status()
            )
            print(
                json.dumps(
                    {
                        "applied": list(status.applied),
                        "pending": list(status.pending),
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0
        if args.command == "admin" and args.admin_command == "bootstrap":
            ensure_owned_directories(config.paths)
            database = Database(config.paths.database_path)
            database.migrate()
            if args.password_stdin:
                password = sys.stdin.readline().rstrip("\r\n")
            else:
                password = getpass.getpass("New administrator password: ")
                confirmation = getpass.getpass("Confirm password: ")
                if password != confirmation:
                    raise PasswordPolicyError("password confirmation does not match")
            admin_user = AuthenticationService(
                database,
                config.security,
            ).bootstrap_admin(
                username=args.username,
                email=args.email,
                password=password,
            )
            print(f"Created administrator {admin_user.username}.")
            return 0
        if args.command == "uv" and args.uv_command == "preflight":
            uv_result = UvService(config, current_platform()).preflight()
            print(uv_result.stdout or "uv preflight passed.")
            return 0
        if args.command in {"app", "caddy", "controller"}:
            ensure_owned_directories(config.paths)
            database = Database(config.paths.database_path)
            database.migrate()
            platform = current_platform()
            processes = ProcessManager(database, platform)
            if args.command == "app":
                if args.app_command == "list":
                    with database.connect() as connection:
                        rows = connection.execute(
                            """
                            SELECT slug, desired_state, observed_state, allocated_port
                            FROM apps WHERE deleted_at IS NULL ORDER BY slug
                            """
                        ).fetchall()
                    print(json.dumps([dict(row) for row in rows], indent=2))
                    return 0
                if args.app_command == "reconcile":
                    process_states = {
                        str(key): value.value
                        for key, value in processes.reconcile().items()
                    }
                    print(json.dumps(process_states, indent=2, sort_keys=True))
                    return 0
                with database.connect() as connection:
                    app_row = connection.execute(
                        "SELECT id, observed_state FROM apps "
                        "WHERE slug = ? AND deleted_at IS NULL",
                        (args.slug,),
                    ).fetchone()
                if app_row is None:
                    raise ProcessManagerError("app does not exist")
                if args.app_command == "stop":
                    processes.stop(
                        int(app_row["id"]),
                        timeout=config.runtime.stop_timeout_seconds,
                    )
                    print(f"Stopped {args.slug}.")
                else:
                    runtime = processes.get(int(app_row["id"]))
                    print(
                        json.dumps(
                            {
                                "slug": args.slug,
                                "state": app_row["observed_state"],
                                "pid": runtime.identity.pid if runtime else None,
                                "port": runtime.port if runtime else None,
                            },
                            indent=2,
                            sort_keys=True,
                        )
                    )
                return 0
            if args.command == "caddy":
                service = CaddyService(database, config, platform)
                if args.caddy_command == "generate":
                    print(service.generate())
                elif args.caddy_command == "validate":
                    service.validate()
                    print("Caddy configuration is valid.")
                elif args.caddy_command == "reload":
                    service.reload()
                    print("Caddy configuration reloaded.")
                elif args.caddy_command == "start":
                    started_identity = service.start()
                    print(f"Caddy started as PID {started_identity.pid}.")
                elif args.caddy_command == "stop":
                    service.stop(timeout=config.runtime.stop_timeout_seconds)
                    print("Caddy stopped.")
                else:
                    current_identity = service.status()
                    print(
                        json.dumps(
                            {
                                "running": current_identity is not None,
                                "pid": (
                                    current_identity.pid if current_identity else None
                                ),
                            }
                        )
                    )
                return 0
            if args.controller_command == "status":
                with database.connect() as connection:
                    lease = connection.execute(
                        "SELECT owner_id, heartbeat_at, expires_at "
                        "FROM controller_leases WHERE name = 'controller'"
                    ).fetchone()
                print(
                    json.dumps(dict(lease) if lease else {"running": False}, indent=2)
                )
                return 0
            runtime_controller = Controller(database, config, processes)
            runtime_controller.start()
            try:
                reconciliation = runtime_controller.run_once()
            finally:
                runtime_controller.close()
            print(
                json.dumps(
                    {str(key): value.value for key, value in reconciliation.items()}
                )
            )
            return 0
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    except (
        AuthenticationError,
        CaddyError,
        ControllerAlreadyRunning,
        DatabaseError,
        PasswordPolicyError,
        PathSafetyError,
        ProcessManagerError,
        UvError,
    ) as exc:
        print(f"WALoader error: {exc}")
        return 2

    if args.config_command == "validate":
        print("Configuration is valid.")
    else:
        print(json.dumps(config.safe_dict(), indent=2, sort_keys=True))
    return 0
