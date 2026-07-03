"""Construct the shared service graph used by thin Streamlit views."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from waloader.config import AppConfig, load_config
from waloader.db import Database, SettingsRepository
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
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
from waloader.services.datasets import DatasetService
from waloader.services.deployments import DeploymentService
from waloader.services.health import HealthService
from waloader.services.maintenance import AppLifecycleService, MaintenanceService
from waloader.services.ports import PortAllocator
from waloader.services.preparation import CandidatePreparationService
from waloader.services.processes import ProcessManager


@dataclass(frozen=True, slots=True)
class UIRuntime:
    config: AppConfig
    database: Database
    authentication: AuthenticationService
    apps: AppService
    operations: AppOperationService
    deployments: DeploymentService
    datasets: DatasetService
    app_users: AppUserService
    lifecycle: AppLifecycleService
    backups: BackupService
    restores: RestoreService
    maintenance: MaintenanceService
    caddy: CaddyService
    platform_users: PlatformUserAdminService
    configuration: ConfigurationAdminService
    administration: AdminOperationsService
    sdk_project_dir: Path


def build_runtime(config_path: Path | None = None) -> UIRuntime:
    configured = os.environ.get("WALOADER_CONFIG_FILE")
    if config_path is None and configured:
        config_path = Path(configured)
    base_config = load_config(config_path)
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
    preparation = CandidatePreparationService(database, config, platform)
    deployments = DeploymentService(
        database,
        config,
        preparation,
        ports,
        processes,
        health,
        caddy,
    )
    operations = AppOperationService(
        database,
        config,
        platform,
        processes=processes,
        health=health,
        ports=ports,
        caddy=caddy,
    )
    lifecycle = AppLifecycleService(
        database,
        config,
        processes,
        ports,
    )
    backups = BackupService(database, config)
    repository_root = Path(__file__).resolve().parents[3]
    return UIRuntime(
        config=config,
        database=database,
        authentication=AuthenticationService(database, config.security),
        apps=AppService(database),
        operations=operations,
        deployments=deployments,
        datasets=DatasetService(database, config),
        app_users=AppUserService(database, config),
        lifecycle=lifecycle,
        backups=backups,
        restores=RestoreService(database, config),
        maintenance=MaintenanceService(database, config, backups, lifecycle),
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
            restores=RestoreService(database, config),
            maintenance=MaintenanceService(database, config, backups, lifecycle),
        ),
        sdk_project_dir=repository_root / "sdk",
    )
