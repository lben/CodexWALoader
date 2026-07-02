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
from waloader.services import (
    AuthenticationError,
    AuthenticationService,
    PasswordPolicyError,
)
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
            result = UvService(config, current_platform()).preflight()
            print(result.stdout or "uv preflight passed.")
            return 0
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2
    except (
        AuthenticationError,
        DatabaseError,
        PasswordPolicyError,
        PathSafetyError,
        UvError,
    ) as exc:
        print(f"WALoader error: {exc}")
        return 2

    if args.config_command == "validate":
        print("Configuration is valid.")
    else:
        print(json.dumps(config.safe_dict(), indent=2, sort_keys=True))
    return 0
