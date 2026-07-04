from __future__ import annotations

import tomllib
from pathlib import Path

from waloader.cli import _parser
from waloader.config import load_config
from waloader.services.bundles import BundleLimits, parse_bundle


def test_every_example_setting_is_documented() -> None:
    with Path("config/waloader.example.toml").open("rb") as stream:
        example = tomllib.load(stream)
    reference = Path("docs/configuration.md").read_text(encoding="utf-8")
    for section, values in example.items():
        assert isinstance(values, dict)
        for key in values:
            assert f"{section}.{key}" in reference


def test_required_documentation_and_examples_exist() -> None:
    required = (
        "README.md",
        "docs/architecture.md",
        "docs/security-boundary.md",
        "docs/markdown-bundle-contract.md",
        "docs/dependency-policy.md",
        "docs/process-management.md",
        "docs/caddy-reverse-proxy.md",
        "docs/dataset-concepts-contract.md",
        "docs/user-management.md",
        "docs/backup-restore.md",
        "docs/admin-operations.md",
        "docs/troubleshooting.md",
        "docs/release-checklist.md",
        "docs/sdk.md",
        "examples/minimal-waloader-bundle.md",
        "examples/dataset-waloader-bundle.md",
    )
    assert all(Path(item).is_file() for item in required)


def test_checked_in_example_bundles_conform() -> None:
    limits = BundleLimits.from_config(load_config(environ={}).uploads)
    for path in (
        Path("examples/minimal-waloader-bundle.md"),
        Path("examples/dataset-waloader-bundle.md"),
    ):
        bundle = parse_bundle(path.read_bytes(), limits)
        assert bundle.file("app.py") is not None
        assert bundle.file("pyproject.toml") is not None
        assert any(item.path.startswith("tests/") for item in bundle.files)


def test_cli_exposes_required_operator_commands() -> None:
    parser = _parser()
    help_text = parser.format_help()
    for command in (
        "serve",
        "config",
        "db",
        "admin",
        "settings",
        "uv",
        "app",
        "caddy",
        "controller",
        "backup",
        "restore",
        "migration",
        "cleanup",
        "startup",
    ):
        assert command in help_text
    app_parser = next(
        action
        for action in parser._actions
        if getattr(action, "dest", None) == "command"
    ).choices["app"]
    app_help = app_parser.format_help()
    for command in (
        "list",
        "status",
        "start",
        "stop",
        "resume",
        "restart",
        "logs",
        "health",
        "reconcile",
    ):
        assert command in app_help

    migration_parser = next(
        action
        for action in parser._actions
        if getattr(action, "dest", None) == "command"
    ).choices["migration"]
    migration_help = migration_parser.format_help()
    assert "installation" in migration_help
    assert "app" in migration_help

    admin_parser = next(
        action
        for action in parser._actions
        if getattr(action, "dest", None) == "command"
    ).choices["admin"]
    assert "factory-reset" in admin_parser.format_help()
