"""Construct the shared service graph used by thin Streamlit views."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from waloader.config import AppConfig, load_config
from waloader.db import Database, SettingsRepository
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.sdk_support import resolve_sdk_project_dir
from waloader.services.administration import (
    AdminOperationsService,
    ConfigurationAdminService,
    PlatformUserAdminService,
)
from waloader.services.app_operations import AppOperationService
from waloader.services.app_users import AppUserService
from waloader.services.apps import AppService
from waloader.services.auth import AuthenticationService
from waloader.services.backups import BackupService, RestoreService
from waloader.services.caddy import CaddyService
from waloader.services.controller_requests import ControllerRequestService
from waloader.services.datasets import DatasetService
from waloader.services.factory_reset import (
    FactoryResetService,
    recover_interrupted_factory_reset,
)
from waloader.services.health import HealthService
from waloader.services.migrations import MigrationService
from waloader.services.ports import PortAllocator
from waloader.services.processes import ProcessManager


@dataclass(frozen=True, slots=True)
class UIRuntime:
    config: AppConfig
    database: Database
    authentication: AuthenticationService
    apps: AppService
    operations: AppOperationService
    requests: ControllerRequestService
    datasets: DatasetService
    app_users: AppUserService
    backups: BackupService
    restores: RestoreService
    caddy: CaddyService
    platform_users: PlatformUserAdminService
    configuration: ConfigurationAdminService
    administration: AdminOperationsService
    migrations: MigrationService
    factory_reset: FactoryResetService
    sdk_project_dir: Path


def build_runtime(config_path: Path | None = None) -> UIRuntime:
    configured = os.environ.get("WALOADER_CONFIG_FILE")
    if config_path is None and configured:
        config_path = Path(configured)
    base_config = load_config(config_path)
    recover_interrupted_factory_reset(base_config)
    ensure_owned_directories(base_config.paths)
    database = Database(base_config.paths.database_path)
    database.migrate()
    config = load_config(
        config_path,
        database_overrides=SettingsRepository(database).all(),
    )
    platform = current_platform()
    processes = ProcessManager(database, platform)
    ports = PortAllocator(database, config.ports, platform)
    health = HealthService(processes)
    caddy = CaddyService(database, config, platform)
    operations = AppOperationService(
        database,
        config,
        platform,
        processes=processes,
        health=health,
        ports=ports,
        caddy=caddy,
    )
    backups = BackupService(database, config)
    restores = RestoreService(database, config)
    sdk_project_dir = resolve_sdk_project_dir()
    return UIRuntime(
        config=config,
        database=database,
        authentication=AuthenticationService(database, config.security),
        apps=AppService(database),
        operations=operations,
        requests=ControllerRequestService(database, config),
        datasets=DatasetService(database, config),
        app_users=AppUserService(database, config),
        backups=backups,
        restores=restores,
        caddy=caddy,
        platform_users=PlatformUserAdminService(database),
        configuration=ConfigurationAdminService(database, config_path),
        administration=AdminOperationsService(
            database,
            config,
            platform,
            processes=processes,
            health=health,
            caddy=caddy,
            backups=backups,
            restores=restores,
        ),
        migrations=MigrationService(
            database,
            config,
            platform,
            sdk_project_dir=sdk_project_dir,
            backups=backups,
            restores=restores,
            ports=ports,
        ),
        factory_reset=FactoryResetService(
            database,
            config,
            platform,
            backups=backups,
            processes=processes,
            caddy=caddy,
        ),
        sdk_project_dir=sdk_project_dir,
    )
