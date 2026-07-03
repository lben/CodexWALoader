from __future__ import annotations

import os
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.test_backups import representative_state
from waloader.config import AppConfig
from waloader.db import Database
from waloader.domain import Role
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.backups import BackupService
from waloader.services.maintenance import (
    AppLifecycleService,
    MaintenanceError,
    MaintenanceService,
)


class StoppedProcesses:
    @staticmethod
    def get(_app_id: int) -> None:
        return None

    @staticmethod
    def stop(_app_id: int, *, timeout: float) -> None:
        del timeout


class FakePorts:
    pass


def lifecycle(
    database: Database,
    config: AppConfig,
) -> AppLifecycleService:
    return AppLifecycleService(
        database,
        config,
        StoppedProcesses(),  # type: ignore[arg-type]
        FakePorts(),  # type: ignore[arg-type]
    )


def test_soft_delete_restore_and_retention_hard_delete(tmp_path: Path) -> None:
    database, base, app_id = representative_state(tmp_path)
    config = replace(base, retention=replace(base.retention, deleted_app_days=1))
    with database.connect() as connection:
        owner_id = connection.execute(
            "SELECT owner_id FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()[0]
    principal = Principal(int(owner_id), Role.APP_OWNER)
    service = lifecycle(database, config)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(MaintenanceError, match="soft-deleted"):
        service.hard_delete(
            principal=principal,
            app_id=app_id,
            confirmed=True,
        )
    with pytest.raises(MaintenanceError, match="confirmation"):
        service.soft_delete(
            principal=principal,
            app_id=app_id,
            confirmed=False,
            now=now,
        )
    with pytest.raises(AuthorizationError):
        service.soft_delete(
            principal=Principal(999, Role.APP_OWNER),
            app_id=app_id,
            confirmed=True,
            now=now,
        )
    service.soft_delete(
        principal=principal,
        app_id=app_id,
        confirmed=True,
        now=now,
    )
    service.soft_delete(
        principal=principal,
        app_id=app_id,
        confirmed=True,
        now=now,
    )
    archive = config.paths.deleted_apps_dir / f"{app_id}-sample"
    assert archive.is_dir()
    assert not (config.paths.apps_dir / "sample").exists()
    with database.connect() as connection:
        row = connection.execute(
            "SELECT desired_state, observed_state, allocated_port FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()
    assert tuple(row) == ("deleted", "deleted", 8601)

    with pytest.raises(MaintenanceError, match="confirmation"):
        service.restore(
            principal=principal,
            app_id=app_id,
            confirmed=False,
        )
    service.restore(
        principal=principal,
        app_id=app_id,
        confirmed=True,
    )
    assert (config.paths.apps_dir / "sample").is_dir()
    service.soft_delete(
        principal=principal,
        app_id=app_id,
        confirmed=True,
        now=now,
    )
    assert service.cleanup_deleted(now=now + timedelta(days=2)) == (app_id,)
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM apps WHERE id = ?",
                (app_id,),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM port_reservations WHERE app_id = ?",
                (app_id,),
            ).fetchone()[0]
            == 0
        )
    assert not archive.exists()
    assert not service.hard_delete(
        principal=principal,
        app_id=app_id,
        confirmed=True,
    )


def test_lifecycle_recovers_interrupted_directory_switches(tmp_path: Path) -> None:
    database, config, app_id = representative_state(tmp_path)
    with database.connect() as connection:
        owner_id = int(
            connection.execute(
                "SELECT owner_id FROM apps WHERE id = ?",
                (app_id,),
            ).fetchone()[0]
        )
    principal = Principal(owner_id, Role.APP_OWNER)
    service = lifecycle(database, config)
    source = config.paths.apps_dir / "sample"
    archive = config.paths.deleted_apps_dir / f"{app_id}-sample"
    archive.parent.mkdir(parents=True, exist_ok=True)
    source.replace(archive)

    service.soft_delete(
        principal=principal,
        app_id=app_id,
        confirmed=True,
    )
    archive.replace(source)
    service.restore(
        principal=principal,
        app_id=app_id,
        confirmed=True,
    )
    with database.connect() as connection:
        row = connection.execute(
            "SELECT deleted_at, desired_state, observed_state FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()
    assert tuple(row) == (None, "stopped", "stopped")

    service.soft_delete(
        principal=principal,
        app_id=app_id,
        confirmed=True,
    )
    tombstone = config.paths.tmp_dir / f"hard-delete-{app_id}-sample"
    tombstone.parent.mkdir(parents=True, exist_ok=True)
    archive.replace(tombstone)
    assert service.hard_delete(
        principal=principal,
        app_id=app_id,
        confirmed=True,
    )
    assert not tombstone.exists()


def test_maintenance_is_idempotent_and_cleans_old_logs(tmp_path: Path) -> None:
    database, base, _app_id = representative_state(tmp_path)
    config = replace(
        base,
        retention=replace(
            base.retention,
            backup_interval_hours=24,
            log_days=1,
        ),
    )
    old_log = config.paths.logs_dir / "old.log"
    old_log.write_text("old\n")
    old = datetime.now(UTC) - timedelta(days=2)
    os.utime(old_log, (old.timestamp(), old.timestamp()))
    backups = BackupService(database, config)
    service = MaintenanceService(
        database,
        config,
        backups,
        lifecycle(database, config),
    )
    current = datetime.now(UTC)
    first = service.run_due(now=current, force=True)
    assert first is not None
    assert first.backup_created is not None
    assert first.logs_deleted == 1
    assert service.run_due(now=current + timedelta(hours=1)) is None
    second = service.run_due(force=True)
    assert second is not None
    assert second.backup_created is None
    with database.connect() as connection:
        job = connection.execute(
            "SELECT last_status FROM maintenance_jobs WHERE name = 'daily'"
        ).fetchone()[0]
    assert job == "success"


def test_maintenance_failure_is_recorded(tmp_path: Path) -> None:
    database, config, _app_id = representative_state(tmp_path)
    backups = BackupService(database, config)

    def fail() -> None:
        raise RuntimeError("backup failed")

    backups.create_if_changed = fail  # type: ignore[method-assign,assignment]
    service = MaintenanceService(
        database,
        config,
        backups,
        lifecycle(database, config),
    )
    with pytest.raises(RuntimeError, match="backup failed"):
        service.run_due(force=True)
    with database.connect() as connection:
        row = connection.execute(
            "SELECT last_status, result_json FROM maintenance_jobs WHERE name = 'daily'"
        ).fetchone()
    assert row["last_status"] == "failed"
    assert "backup failed" in row["result_json"]


def test_maintenance_lock_blocks_mutating_transactions(tmp_path: Path) -> None:
    database, _config, _app_id = representative_state(tmp_path)
    started = threading.Event()
    completed = threading.Event()

    def mutate() -> None:
        started.set()
        with database.transaction(immediate=True) as connection:
            connection.execute(
                "UPDATE settings SET value_json = value_json WHERE 1 = 0"
            )
        completed.set()

    with database.maintenance():
        worker = threading.Thread(target=mutate)
        worker.start()
        assert started.wait(timeout=2)
        assert not completed.wait(timeout=0.1)
    worker.join(timeout=2)
    assert completed.is_set()
