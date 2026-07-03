from __future__ import annotations

from pathlib import Path

import pytest
from argon2 import PasswordHasher

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.services.administration import (
    AdministrationError,
    AdminOperationsService,
    ConfigurationAdminService,
    PlatformUserAdminService,
)
from waloader.services.auth import PasswordService
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.backups import BackupService, RestoreService
from waloader.services.caddy import CaddyService
from waloader.services.health import HealthService
from waloader.services.maintenance import AppLifecycleService, MaintenanceService
from waloader.services.ports import PortAllocator
from waloader.services.processes import ProcessManager


def setup_admin(
    tmp_path: Path,
) -> tuple[Database, object, Principal, Principal, PasswordService]:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    passwords = PasswordService(
        PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
    )
    users = UserRepository(database)
    admin = users.create(
        username="admin",
        email="admin@example.test",
        role=Role.ADMIN,
        password_hash=passwords.hash("administrator password"),
    )
    owner = users.create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash=passwords.hash("owner password"),
    )
    return (
        database,
        config,
        Principal(admin.id, Role.ADMIN),
        Principal(owner.id, Role.APP_OWNER),
        passwords,
    )


def test_platform_user_administration_and_last_admin_safety(tmp_path: Path) -> None:
    database, _config, admin, owner, passwords = setup_admin(tmp_path)
    service = PlatformUserAdminService(database, passwords=passwords)
    with pytest.raises(AuthorizationError):
        service.list(owner)
    created = service.create(
        principal=admin,
        username="second",
        email="second@example.test",
        role=Role.APP_OWNER,
        password="second owner password",
    )
    updated = service.update(
        principal=admin,
        user_id=created.id,
        username="second2",
        email="second2@example.test",
        role=Role.ADMIN,
    )
    assert (updated.username, updated.role) == ("second2", Role.ADMIN)
    service.reset_password(
        principal=admin,
        user_id=created.id,
        new_password="replacement password",
    )
    auth = UserRepository(database).get_auth_record("second2")
    assert auth is not None
    assert passwords.verify(str(auth["password_hash"]), "replacement password")
    assert not service.set_active(
        principal=admin,
        user_id=created.id,
        active=False,
    ).active
    with pytest.raises(AdministrationError, match="own account"):
        service.set_active(principal=admin, user_id=admin.user_id, active=False)
    with pytest.raises(AdministrationError, match="own administrator"):
        service.update(
            principal=admin,
            user_id=admin.user_id,
            username="admin",
            email="admin@example.test",
            role=Role.APP_OWNER,
        )
    with pytest.raises(AdministrationError, match="already in use"):
        service.create(
            principal=admin,
            username="owner",
            email="unique@example.test",
            role=Role.APP_OWNER,
            password="another safe password",
        )


def test_database_configuration_overrides_validate_and_clear(tmp_path: Path) -> None:
    database, config, admin, owner, _passwords = setup_admin(tmp_path)
    service = ConfigurationAdminService(database, None)
    with pytest.raises(AuthorizationError):
        service.list(owner, config)  # type: ignore[arg-type]
    changed = service.set(admin, "retention.log_days", 31)
    views = {item.key: item for item in service.list(admin, changed)}
    assert views["retention.log_days"].value == 31
    assert views["retention.log_days"].overridden
    assert views["caddy.enabled"].restart_required
    with pytest.raises(AdministrationError, match="not database-mutable"):
        service.set(admin, "paths.data_dir", "elsewhere")
    with pytest.raises(ValueError, match=r"retention\.log_days"):
        service.set(admin, "retention.log_days", 0)
    assert service.clear(admin, "retention.log_days")
    assert not service.clear(admin, "retention.log_days")


def test_admin_operator_status_backup_diagnostics_and_reconcile(
    tmp_path: Path,
) -> None:
    database, config, admin, owner, _passwords = setup_admin(tmp_path)
    AppRepository(database).create(
        owner_id=owner.user_id,
        name="Sample",
        slug="sample",
    )
    platform = current_platform()
    processes = ProcessManager(database, platform)
    health = HealthService(processes)
    caddy = CaddyService(database, config, platform)  # type: ignore[arg-type]
    backups = BackupService(database, config)  # type: ignore[arg-type]
    lifecycle = AppLifecycleService(
        database,
        config,  # type: ignore[arg-type]
        processes,
        PortAllocator(database, config.ports, platform),  # type: ignore[attr-defined]
    )
    service = AdminOperationsService(
        database,
        config,  # type: ignore[arg-type]
        platform,
        processes=processes,
        health=health,
        caddy=caddy,
        backups=backups,
        restores=RestoreService(database, config),  # type: ignore[arg-type]
        maintenance=MaintenanceService(
            database,
            config,  # type: ignore[arg-type]
            backups,
            lifecycle,
        ),
    )
    with pytest.raises(AuthorizationError):
        service.diagnostics(owner)
    assert not service.controller(admin).running
    command_id = service.request_reconciliation(admin)
    assert command_id > 0
    assert service.controller(admin).pending_commands == 1
    apps = service.apps(admin)
    assert apps[0].slug == "sample"
    assert (
        service.health(admin, apps[0].id).reason == "app has no active allocated port"
    )
    assert service.caddy_status(admin)["running"] is False
    assert "/waloader" in service.caddy_render(admin)

    backup = service.backup_create(admin)
    assert service.backup_verify(admin, backup.name).valid
    assert service.restore_plan(admin, backup.name).safety_backup_required
    assert service.backup_list(admin)[0].name == backup.name
    result = service.run_maintenance(admin)
    assert result is not None

    diagnostics = service.diagnostics(admin)
    assert diagnostics["database_integrity"] == "ok"
    assert diagnostics["migrations_pending"] == []
    assert diagnostics["app_state_counts"] == {"created": 1}
    actions = {item["action"] for item in service.recent_audit(admin)}
    assert "backup.create" in actions
    assert "controller.reconcile_request" in actions
