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
from waloader.db import Database, DatabaseError, SettingsRepository
from waloader.domain import (
    ArchiveImportPlan,
    ArchivePurpose,
    ArchiveScope,
    ArchiveSelection,
    Role,
    UserRecord,
)
from waloader.paths import PathSafetyError, ensure_owned_directories
from waloader.platform import current_platform
from waloader.runtime import (
    ControllerAlreadyRunning,
    RuntimeCommandError,
    WALoaderSupervisor,
)
from waloader.sdk_support import SDKArtifactError, resolve_sdk_project_dir
from waloader.services import (
    AuthenticationError,
    AuthenticationService,
    PasswordPolicyError,
)
from waloader.services.administration import (
    AdministrationError,
    ConfigurationAdminService,
    PlatformUserAdminService,
)
from waloader.services.app_operations import AppOperationError, AppOperationService
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.backups import (
    BackupError,
    BackupInfo,
    BackupService,
    RestorePlan,
    RestoreService,
)
from waloader.services.caddy import CaddyError, CaddyService
from waloader.services.controller_requests import ControllerRequestService
from waloader.services.factory_reset import (
    FactoryResetError,
    FactoryResetPlan,
    FactoryResetResult,
    FactoryResetService,
    recover_interrupted_factory_reset,
)
from waloader.services.health import HealthService
from waloader.services.maintenance import MaintenanceError
from waloader.services.migrations import MigrationError, MigrationService
from waloader.services.ports import PortAllocationError, PortAllocator
from waloader.services.processes import ProcessManager, ProcessManagerError
from waloader.services.startup import (
    StartupDefinitionError,
    StartupDefinitionService,
)
from waloader.services.uv import UvError, UvService


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="waloader",
        description="Operate the WALoader Streamlit application platform.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version", help="Show the WALoader version.")
    serve = commands.add_parser("serve", help="Run the WALoader Streamlit UI.")
    serve.add_argument("--config", type=Path, default=None)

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
    user = admin_commands.add_parser("user", help="Manage platform users.")
    user_commands = user.add_subparsers(dest="user_command", required=True)
    user_list = user_commands.add_parser("list")
    _operator_arguments(user_list)
    user_create = user_commands.add_parser("create")
    _operator_arguments(user_create)
    user_create.add_argument("--username", required=True)
    user_create.add_argument("--email", required=True)
    user_create.add_argument(
        "--role",
        required=True,
        choices=tuple(role.value for role in Role),
    )
    user_create.add_argument("--password-stdin", action="store_true")
    user_update = user_commands.add_parser("update")
    _operator_arguments(user_update)
    user_update.add_argument("user_id", type=int)
    user_update.add_argument("--username", required=True)
    user_update.add_argument("--email", required=True)
    user_update.add_argument(
        "--role",
        required=True,
        choices=tuple(role.value for role in Role),
    )
    for name in ("activate", "deactivate", "reset-password"):
        command = user_commands.add_parser(name)
        _operator_arguments(command)
        command.add_argument("user_id", type=int)
        command.add_argument("--confirm", action="store_true")
        if name == "reset-password":
            command.add_argument("--password-stdin", action="store_true")
    factory_reset = admin_commands.add_parser(
        "factory-reset",
        help="Plan or apply a protected, rollback-safe factory reset.",
    )
    factory_reset_commands = factory_reset.add_subparsers(
        dest="factory_reset_command",
        required=True,
    )
    reset_plan = factory_reset_commands.add_parser("plan")
    _operator_arguments(reset_plan)
    reset_plan.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the current administrator password from stdin.",
    )
    reset_apply = factory_reset_commands.add_parser("apply")
    _operator_arguments(reset_apply)
    reset_apply.add_argument("--plan-token", required=True)
    reset_apply.add_argument(
        "--confirm",
        required=True,
        metavar="PHRASE",
        help='Must be exactly "RESET WALOADER".',
    )
    reset_apply.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the current administrator password from stdin.",
    )

    settings = commands.add_parser(
        "settings",
        help="Manage allowlisted database configuration overrides.",
    )
    settings_commands = settings.add_subparsers(
        dest="settings_command",
        required=True,
    )
    settings_list = settings_commands.add_parser("list")
    _operator_arguments(settings_list)
    settings_set = settings_commands.add_parser("set")
    _operator_arguments(settings_set)
    settings_set.add_argument("key")
    settings_set.add_argument(
        "value_json",
        help="JSON value, for example 30, true, or '\"localhost\"'.",
    )
    settings_clear = settings_commands.add_parser("clear")
    _operator_arguments(settings_clear)
    settings_clear.add_argument("key")
    settings_clear.add_argument("--confirm", action="store_true")

    uv = commands.add_parser("uv", help="Validate the configured uv environment.")
    uv_commands = uv.add_subparsers(dest="uv_command", required=True)
    preflight = uv_commands.add_parser(
        "preflight",
        help="Dry-run configured preflight packages.",
    )
    preflight.add_argument("--config", type=Path, default=None)

    app = commands.add_parser("app", help="Inspect and operate child app processes.")
    app_commands = app.add_subparsers(dest="app_command", required=True)
    app_list = app_commands.add_parser("list")
    app_list.add_argument("--config", type=Path, default=None)
    app_reconcile = app_commands.add_parser("reconcile")
    _operator_arguments(app_reconcile)
    for name in ("status", "stop", "start", "resume", "restart", "logs", "health"):
        command = app_commands.add_parser(name)
        command.add_argument("slug")
        command.add_argument("--config", type=Path, default=None)
        if name in {"stop", "start", "resume", "restart", "logs", "health"}:
            command.add_argument(
                "--as-admin",
                required=True,
                help="Active administrator username for authorization and audit.",
            )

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

    backup = commands.add_parser("backup", help="Create and verify state backups.")
    backup_commands = backup.add_subparsers(dest="backup_command", required=True)
    create_backup = backup_commands.add_parser("create")
    create_backup.add_argument("--name")
    create_backup.add_argument(
        "--scope",
        choices=tuple(scope.value for scope in ArchiveScope),
        default=ArchiveScope.FULL.value,
    )
    create_backup.add_argument("--app", action="append", default=[])
    create_backup.add_argument("--all-apps", action="store_true")
    create_backup.add_argument("--as-admin")
    create_backup.add_argument("--config", type=Path, default=None)
    list_backups = backup_commands.add_parser("list")
    list_backups.add_argument("--as-admin")
    list_backups.add_argument("--config", type=Path, default=None)
    verify_backup = backup_commands.add_parser("verify")
    verify_backup.add_argument("name")
    verify_backup.add_argument("--as-admin")
    verify_backup.add_argument("--config", type=Path, default=None)

    restore = commands.add_parser("restore", help="Plan or apply a verified restore.")
    restore_commands = restore.add_subparsers(dest="restore_command", required=True)
    for name in ("plan", "verify", "apply"):
        command = restore_commands.add_parser(name)
        command.add_argument("name")
        command.add_argument("--as-admin")
        command.add_argument("--config", type=Path, default=None)
        if name != "verify":
            command.add_argument(
                "--owner-map",
                action="append",
                default=[],
                metavar="SOURCE=TARGET",
            )
            command.add_argument(
                "--slug-map",
                action="append",
                default=[],
                metavar="SOURCE=TARGET",
            )
            command.add_argument(
                "--name-map",
                action="append",
                default=[],
                metavar="SOURCE_SLUG=TARGET_NAME",
            )
        if name == "apply":
            command.add_argument("--confirm", action="store_true")

    migration = commands.add_parser(
        "migration",
        help="Export or import portable installation and child-app archives.",
    )
    migration_kinds = migration.add_subparsers(
        dest="migration_kind",
        required=True,
    )
    installation_migration = migration_kinds.add_parser(
        "installation",
        help="Migrate a complete WALoader installation.",
    )
    installation_commands = installation_migration.add_subparsers(
        dest="migration_command",
        required=True,
    )
    for name in ("export", "verify", "plan", "import"):
        command = installation_commands.add_parser(name)
        _operator_arguments(command)
        if name == "export":
            command.add_argument("--name")
        else:
            command.add_argument("name")
        if name == "import":
            command.add_argument("--confirm", action="store_true")
            command.add_argument(
                "--prepare",
                action="store_true",
                help="Build and test current child environments before commit.",
            )

    app_migration = migration_kinds.add_parser(
        "app",
        help="Migrate selected child applications.",
    )
    app_migration_commands = app_migration.add_subparsers(
        dest="migration_command",
        required=True,
    )
    export_apps = app_migration_commands.add_parser("export")
    _operator_arguments(export_apps)
    export_apps.add_argument("--name")
    export_apps.add_argument("--app", action="append", default=[])
    export_apps.add_argument("--app-id", action="append", default=[], type=int)
    export_apps.add_argument("--all-apps", action="store_true")
    export_apps.add_argument("--include-data", action="store_true")
    for name in ("verify", "plan", "import"):
        command = app_migration_commands.add_parser(name)
        _operator_arguments(command)
        command.add_argument("name")
        if name != "verify":
            command.add_argument(
                "--owner-map",
                action="append",
                default=[],
                metavar="SOURCE=TARGET",
            )
            command.add_argument(
                "--slug-map",
                action="append",
                default=[],
                metavar="SOURCE=TARGET",
            )
            command.add_argument(
                "--name-map",
                action="append",
                default=[],
                metavar="SOURCE_SLUG=TARGET_NAME",
            )
        if name == "import":
            command.add_argument("--confirm", action="store_true")
            command.add_argument(
                "--prepare",
                action="store_true",
                help="Build and test imported current environments before commit.",
            )

    cleanup = commands.add_parser("cleanup", help="Run retention maintenance.")
    cleanup_commands = cleanup.add_subparsers(dest="cleanup_command", required=True)
    cleanup_run = cleanup_commands.add_parser("run")
    _operator_arguments(cleanup_run)

    startup = commands.add_parser(
        "startup",
        help="Generate optional user-level host startup definitions.",
    )
    startup_commands = startup.add_subparsers(
        dest="startup_command",
        required=True,
    )
    startup_generate = startup_commands.add_parser("generate")
    startup_generate.add_argument(
        "--target",
        choices=("current", "all", "systemd", "windows", "launchd"),
        default="current",
    )
    startup_generate.add_argument("--config", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    args = _parser().parse_args(argv)
    if args.command == "version":
        print(f"WALoader {__version__}")
        return 0

    try:
        config = load_config(args.config)
        recover_interrupted_factory_reset(config)
        if (
            args.command == "config"
            and config.paths.database_path.is_file()
            and args.config_command == "show"
        ):
            database = Database(config.paths.database_path)
            config = load_config(
                args.config,
                database_overrides=SettingsRepository(database).all(),
            )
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
        if args.command == "admin" and args.admin_command == "user":
            ensure_owned_directories(config.paths)
            database = Database(config.paths.database_path)
            database.migrate()
            config = load_config(
                args.config,
                database_overrides=SettingsRepository(database).all(),
            )
            principal = _local_admin(database, args.as_admin)
            users = PlatformUserAdminService(database)
            if args.user_command == "list":
                print(
                    json.dumps(
                        [_user_json(item) for item in users.list(principal)],
                        indent=2,
                        sort_keys=True,
                    )
                )
                return 0
            if args.user_command == "create":
                created = users.create(
                    principal=principal,
                    username=args.username,
                    email=args.email,
                    role=Role(args.role),
                    password=_new_password(args.password_stdin),
                )
                print(json.dumps(_user_json(created), indent=2, sort_keys=True))
                return 0
            if args.user_command == "update":
                updated = users.update(
                    principal=principal,
                    user_id=args.user_id,
                    username=args.username,
                    email=args.email,
                    role=Role(args.role),
                )
                print(json.dumps(_user_json(updated), indent=2, sort_keys=True))
                return 0
            if not args.confirm:
                raise AdministrationError(f"{args.user_command} requires --confirm")
            if args.user_command == "reset-password":
                users.reset_password(
                    principal=principal,
                    user_id=args.user_id,
                    new_password=_new_password(args.password_stdin),
                )
                print(f"Reset platform user {args.user_id} password.")
                return 0
            changed = users.set_active(
                principal=principal,
                user_id=args.user_id,
                active=args.user_command == "activate",
            )
            print(json.dumps(_user_json(changed), indent=2, sort_keys=True))
            return 0
        if args.command == "admin" and args.admin_command == "factory-reset":
            ensure_owned_directories(config.paths)
            database = Database(config.paths.database_path)
            database.migrate()
            config = load_config(
                args.config,
                database_overrides=SettingsRepository(database).all(),
            )
            principal = _local_admin(database, args.as_admin)
            reset_service = FactoryResetService(
                database,
                config,
                current_platform(),
            )
            password = _current_password(args.password_stdin)
            if args.factory_reset_command == "plan":
                reset_result: FactoryResetPlan | FactoryResetResult = (
                    reset_service.plan(
                        principal,
                        password=password,
                    )
                )
            else:
                reset_result = reset_service.apply(
                    principal,
                    plan_token=args.plan_token,
                    confirmation=args.confirm,
                    password=password,
                )
            payload = (
                _factory_reset_plan_json(reset_result)
                if isinstance(reset_result, FactoryResetPlan)
                else _factory_reset_result_json(reset_result)
            )
            print(json.dumps(payload, indent=2, sort_keys=True))
            return 0
        if args.command == "settings":
            ensure_owned_directories(config.paths)
            database = Database(config.paths.database_path)
            database.migrate()
            config = load_config(
                args.config,
                database_overrides=SettingsRepository(database).all(),
            )
            principal = _local_admin(database, args.as_admin)
            settings = ConfigurationAdminService(database, args.config)
            if args.settings_command == "list":
                print(
                    json.dumps(
                        [
                            {
                                "key": item.key,
                                "value": item.value,
                                "overridden": item.overridden,
                                "restart_required": item.restart_required,
                            }
                            for item in settings.list(principal, config)
                        ],
                        indent=2,
                        sort_keys=True,
                    )
                )
                return 0
            if args.settings_command == "clear":
                if not args.confirm:
                    raise AdministrationError("settings clear requires --confirm")
                override_removed = settings.clear(principal, args.key)
                print(
                    "Override removed." if override_removed else "Override was not set."
                )
                return 0
            try:
                value = json.loads(args.value_json)
            except json.JSONDecodeError as exc:
                raise AdministrationError(
                    f"setting value is invalid JSON: {exc}"
                ) from exc
            effective = settings.set(principal, args.key, value)
            print(
                json.dumps(
                    {
                        "key": args.key,
                        "value": value,
                        "effective": effective.safe_dict(),
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0
        if args.command == "uv" and args.uv_command == "preflight":
            uv_result = UvService(config, current_platform()).preflight()
            print(uv_result.stdout or "uv preflight passed.")
            return 0
        if args.command == "serve":
            ensure_owned_directories(config.paths)
            database = Database(config.paths.database_path)
            database.migrate()
            config = load_config(
                args.config,
                database_overrides=SettingsRepository(database).all(),
            )
            return WALoaderSupervisor(
                database,
                config,
                current_platform(),
                config_path=args.config,
            ).run()
        if args.command in {
            "app",
            "backup",
            "caddy",
            "cleanup",
            "controller",
            "migration",
            "restore",
            "startup",
        }:
            ensure_owned_directories(config.paths)
            database = Database(config.paths.database_path)
            database.migrate()
            config = load_config(
                args.config,
                database_overrides=SettingsRepository(database).all(),
            )
            platform = current_platform()
            processes = ProcessManager(database, platform)
            if args.command == "startup":
                definitions = StartupDefinitionService(
                    config,
                    config_path=args.config,
                ).generate(args.target)
                print(
                    json.dumps(
                        [
                            {"target": item.target, "path": str(item.path)}
                            for item in definitions
                        ],
                        indent=2,
                        sort_keys=True,
                    )
                )
                return 0
            if args.command == "migration":
                principal = _local_admin(database, args.as_admin)
                migrations = MigrationService(
                    database,
                    config,
                    platform,
                    sdk_project_dir=(
                        resolve_sdk_project_dir()
                        if getattr(args, "prepare", False)
                        else None
                    ),
                )
                if args.migration_kind == "installation":
                    if args.migration_command == "export":
                        migration_result: BackupInfo | RestorePlan = (
                            migrations.export_installation(
                                principal,
                                name=args.name,
                            )
                        )
                    elif args.migration_command == "verify":
                        migration_result = migrations.verify_installation(
                            principal,
                            args.name,
                        )
                    elif args.migration_command == "plan":
                        migration_result = migrations.plan_installation(
                            principal,
                            args.name,
                        )
                    else:
                        migration_result = migrations.import_installation(
                            principal,
                            args.name,
                            confirmed=args.confirm,
                            prepare=args.prepare,
                        )
                elif args.migration_command == "export":
                    migration_result = migrations.export_apps(
                        principal,
                        app_slugs=args.app,
                        app_ids=args.app_id,
                        all_apps=args.all_apps,
                        include_data=args.include_data,
                        name=args.name,
                    )
                elif args.migration_command == "verify":
                    migration_result = migrations.verify_apps(principal, args.name)
                else:
                    owner_map = _key_value_map(args.owner_map, "owner map")
                    slug_map = _key_value_map(args.slug_map, "slug map")
                    name_map = _key_value_map(args.name_map, "name map")
                    migration_result = (
                        migrations.import_apps(
                            principal,
                            args.name,
                            confirmed=args.confirm,
                            owner_map=owner_map,
                            slug_map=slug_map,
                            name_map=name_map,
                            prepare=args.prepare,
                        )
                        if args.migration_command == "import"
                        else migrations.plan_apps(
                            principal,
                            args.name,
                            owner_map=owner_map,
                            slug_map=slug_map,
                            name_map=name_map,
                        )
                    )
                payload = (
                    _backup_json(migration_result)
                    if isinstance(migration_result, BackupInfo)
                    else _restore_plan_json(migration_result)
                )
                print(json.dumps(payload, indent=2, sort_keys=True))
                return 0
            if args.command in {"backup", "restore", "cleanup"}:
                backups = BackupService(database, config)
                if args.command == "backup":
                    if args.backup_command == "create":
                        selection = _archive_selection(
                            args.scope,
                            args.app,
                            args.all_apps,
                        )
                        if selection.scope is not ArchiveScope.FULL:
                            if not args.as_admin:
                                raise AuthorizationError(
                                    "selective backups require --as-admin"
                                )
                            _local_admin(database, args.as_admin)
                        info = backups.create(
                            name=args.name,
                            selection=selection,
                        )
                        print(json.dumps(_backup_json(info), indent=2, sort_keys=True))
                    elif args.backup_command == "list":
                        items = backups.list()
                        if any(item.scope is not ArchiveScope.FULL for item in items):
                            if not args.as_admin:
                                raise AuthorizationError(
                                    "listing selective backups requires --as-admin"
                                )
                            _local_admin(database, args.as_admin)
                        print(
                            json.dumps(
                                [_backup_json(item) for item in items],
                                indent=2,
                                sort_keys=True,
                            )
                        )
                    else:
                        info = backups.verify(args.name)
                        if info.scope is not ArchiveScope.FULL:
                            if not args.as_admin:
                                raise AuthorizationError(
                                    "selective backup verification requires --as-admin"
                                )
                            _local_admin(database, args.as_admin)
                        print(json.dumps(_backup_json(info), indent=2, sort_keys=True))
                    return 0
                if args.command == "restore":
                    restores = RestoreService(database, config)
                    if args.restore_command == "verify":
                        info = restores.verify(args.name)
                        if info.scope is not ArchiveScope.FULL:
                            if not args.as_admin:
                                raise AuthorizationError(
                                    "selective archive verification requires --as-admin"
                                )
                            _local_admin(database, args.as_admin)
                        print(
                            json.dumps(
                                _backup_json(info),
                                indent=2,
                                sort_keys=True,
                            )
                        )
                    else:
                        info = restores.verify(args.name)
                        if info.scope is not ArchiveScope.FULL:
                            if not args.as_admin:
                                raise AuthorizationError(
                                    "selective restore requires --as-admin"
                                )
                            _local_admin(database, args.as_admin)
                        owner_map = _key_value_map(args.owner_map, "owner map")
                        slug_map = _key_value_map(args.slug_map, "slug map")
                        name_map = _key_value_map(args.name_map, "name map")
                        plan = (
                            restores.apply(
                                args.name,
                                confirmed=args.confirm,
                                owner_map=owner_map,
                                slug_map=slug_map,
                                name_map=name_map,
                            )
                            if args.restore_command == "apply"
                            else restores.plan(
                                args.name,
                                owner_map=owner_map,
                                slug_map=slug_map,
                                name_map=name_map,
                            )
                        )
                        print(
                            json.dumps(
                                _restore_plan_json(plan),
                                indent=2,
                                sort_keys=True,
                            )
                        )
                    return 0
                principal = _local_admin(database, args.as_admin)
                result = ControllerRequestService(
                    database,
                    config,
                ).run_maintenance(principal)
                print(json.dumps(result, indent=2, sort_keys=True))
                return 0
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
                    principal = _local_admin(database, args.as_admin)
                    process_states = ControllerRequestService(
                        database,
                        config,
                    ).reconcile(principal)
                    print(json.dumps(process_states, indent=2, sort_keys=True))
                    return 0
                with database.connect() as connection:
                    app_row = connection.execute(
                        "SELECT id, desired_state, observed_state, current_version, "
                        "allocated_port FROM apps "
                        "WHERE slug = ? AND deleted_at IS NULL",
                        (args.slug,),
                    ).fetchone()
                if app_row is None:
                    raise ProcessManagerError("app does not exist")
                app_id = int(app_row["id"])
                if args.app_command in {"stop", "start", "resume", "restart"}:
                    principal = _local_admin(database, args.as_admin)
                    requests = ControllerRequestService(database, config)
                    if args.app_command == "stop":
                        requests.stop(principal, app_id)
                        print(f"Stopped {args.slug}.")
                        return 0
                    if args.app_command in {"start", "resume"}:
                        print(requests.resume(principal, app_id))
                        return 0
                    print(requests.restart(principal, app_id))
                    return 0
                if args.app_command in {"logs", "health"}:
                    principal = _local_admin(database, args.as_admin)
                    health = HealthService(processes)
                    operations = AppOperationService(
                        database,
                        config,
                        platform,
                        processes=processes,
                        health=health,
                        ports=PortAllocator(database, config.ports, platform),
                        caddy=CaddyService(database, config, platform),
                    )
                    if args.app_command == "logs":
                        print(operations.read_log(principal, app_id), end="")
                        return 0
                    port_value = app_row["allocated_port"]
                    if port_value is None:
                        health_result = {
                            "healthy": False,
                            "process_alive": False,
                            "port_open": False,
                            "http_healthy": False,
                            "reason": "app has no active allocated port",
                        }
                    else:
                        base_path = f"apps/{args.slug}" if config.caddy.enabled else ""
                        checked = health.check(
                            app_id,
                            host="127.0.0.1",
                            port=int(port_value),
                            base_url_path=base_path,
                            timeout=config.health.timeout_seconds,
                        )
                        health_result = {
                            "healthy": checked.healthy,
                            "process_alive": checked.process_alive,
                            "port_open": checked.port_open,
                            "http_healthy": checked.http_healthy,
                            "reason": checked.reason,
                        }
                    print(json.dumps(health_result, indent=2, sort_keys=True))
                    return 0
                runtime = processes.get(app_id)
                print(
                    json.dumps(
                        {
                            "slug": args.slug,
                            "desired_state": app_row["desired_state"],
                            "state": app_row["observed_state"],
                            "version": app_row["current_version"],
                            "pid": runtime.identity.pid if runtime else None,
                            "port": (
                                runtime.port if runtime else app_row["allocated_port"]
                            ),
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
            supervisor = WALoaderSupervisor(
                database,
                config,
                platform,
                config_path=args.config,
            )
            runtime_controller = supervisor.controller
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
        AdministrationError,
        AppOperationError,
        AuthorizationError,
        BackupError,
        CaddyError,
        ControllerAlreadyRunning,
        DatabaseError,
        FactoryResetError,
        PasswordPolicyError,
        PathSafetyError,
        PortAllocationError,
        MaintenanceError,
        MigrationError,
        ProcessManagerError,
        RuntimeCommandError,
        SDKArtifactError,
        StartupDefinitionError,
        UvError,
    ) as exc:
        print(f"WALoader error: {exc}")
        return 2

    if args.config_command == "validate":
        print("Configuration is valid.")
    else:
        print(json.dumps(config.safe_dict(), indent=2, sort_keys=True))
    return 0


def _backup_json(info: BackupInfo) -> dict[str, object]:
    return {
        "name": info.name,
        "path": str(info.path),
        "created_at": info.created_at,
        "state_generation": info.state_generation,
        "size_bytes": info.size_bytes,
        "valid": info.valid,
        "error": info.error,
        "archive_id": info.archive_id,
        "format_version": info.format_version,
        "purpose": info.purpose.value,
        "scope": info.scope.value,
        "selected_apps": list(info.selected_apps),
        "includes_app_data": info.includes_app_data,
        "protected_until": info.protected_until,
    }


def _factory_reset_plan_json(plan: FactoryResetPlan) -> dict[str, object]:
    return {
        "plan_id": plan.plan_id,
        "plan_token": plan.token,
        "state_generation": plan.state_generation,
        "created_at": plan.created_at,
        "expires_at": plan.expires_at,
        "mandatory_backup": {
            "scope": ArchiveScope.FULL.value,
            "purpose": ArchivePurpose.FACTORY_RESET.value,
            "protected_until": plan.protected_until,
            "protection_days": plan.protection_days,
        },
        "delete_counts": dict(plan.delete_counts),
        "delete_paths": list(plan.delete_paths),
        "preserved": list(plan.preserved),
        "confirmation_phrase": plan.confirmation_phrase,
        "controller_must_be_stopped": plan.controller_must_be_stopped,
    }


def _factory_reset_result_json(result: FactoryResetResult) -> dict[str, object]:
    return {
        "request_id": result.request_id,
        "backup": _backup_json(result.backup),
        "protected_until": result.protected_until,
        "event_id": result.event_id,
        "bootstrap_required": result.bootstrap_required,
        "next_step": (
            "Run waloader admin bootstrap before starting normal WALoader use."
        ),
    }


def _restore_plan_json(plan: RestorePlan) -> dict[str, object]:
    return {
        "backup": _backup_json(plan.backup),
        "target_data_dir": str(plan.target_data_dir),
        "safety_backup_required": plan.safety_backup_required,
        "external_prerequisites": list(plan.external_prerequisites),
        "replaced_items": list(plan.replaced_items),
        "import": (
            _import_plan_json(plan.import_plan)
            if plan.import_plan is not None
            else None
        ),
    }


def _archive_selection(
    scope: str,
    app_slugs: Sequence[str],
    all_apps: bool,
) -> ArchiveSelection:
    try:
        return ArchiveSelection(
            ArchiveScope(scope),
            tuple(app_slugs),
            all_apps=all_apps,
        )
    except ValueError as exc:
        raise BackupError(str(exc)) from exc


def _key_value_map(values: Sequence[str], label: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for value in values:
        source, separator, target = value.partition("=")
        if (
            not separator
            or not source.strip()
            or not target.strip()
            or source != source.strip()
            or target != target.strip()
        ):
            raise BackupError(f"{label} must use SOURCE=TARGET")
        key = source.casefold()
        if key in {item.casefold() for item in result}:
            raise BackupError(f"{label} contains a duplicate source")
        result[source] = target
    return result


def _import_plan_json(plan: ArchiveImportPlan) -> dict[str, object]:
    return {
        "archive_id": plan.archive_id,
        "mode": plan.mode.value,
        "source_apps": list(plan.source_apps),
        "required_bytes": plan.required_bytes,
        "replaced_items": list(plan.replaced_items),
        "external_prerequisites": list(plan.external_prerequisites),
        "included_categories": list(plan.included_categories),
        "target_paths": list(plan.target_paths),
        "id_remapping": list(plan.id_remapping),
        "unsupported_dependencies": list(plan.unsupported_dependencies),
        "applicable": plan.applicable,
        "conflicts": [
            {
                "kind": conflict.kind,
                "source_value": conflict.source_value,
                "target_value": conflict.target_value,
                "resolution_required": conflict.resolution_required,
            }
            for conflict in plan.conflicts
        ],
    }


def _operator_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--as-admin",
        required=True,
        help=(
            "Active administrator username for local OS-authorized operation "
            "and audit attribution."
        ),
    )
    parser.add_argument("--config", type=Path, default=None)


def _local_admin(database: Database, username: str) -> Principal:
    with database.connect() as connection:
        row = connection.execute(
            """
            SELECT id FROM users
            WHERE username = ? COLLATE NOCASE AND role = 'admin' AND active = 1
            """,
            (username,),
        ).fetchone()
    if row is None:
        raise AuthorizationError("active administrator account is required")
    return Principal(int(row["id"]), Role.ADMIN)


def _new_password(password_stdin: bool) -> str:
    if password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    password = getpass.getpass("New password: ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        raise PasswordPolicyError("password confirmation does not match")
    return password


def _current_password(password_stdin: bool) -> str:
    if password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    return getpass.getpass("Current administrator password: ")


def _user_json(user: UserRecord) -> dict[str, object]:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "role": user.role.value,
        "active": user.active,
    }
