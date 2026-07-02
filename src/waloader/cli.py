"""Portable command-line entry point for WALoader."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from waloader import __version__
from waloader.config import ConfigError, load_config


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
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    args = _parser().parse_args(argv)
    if args.command == "version":
        print(f"WALoader {__version__}")
        return 0

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 2

    if args.config_command == "validate":
        print("Configuration is valid.")
    else:
        print(json.dumps(config.safe_dict(), indent=2, sort_keys=True))
    return 0
