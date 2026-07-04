from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import psutil
import pytest

from tests.test_backups import representative_state
from waloader.config import AppConfig
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import ArchivePurpose, Role
from waloader.platform import PlatformAdapter
from waloader.services.auth import AuthenticationService, PasswordService
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.backups import BackupError, BackupService, RestoreService
from waloader.services.factory_reset import (
    FACTORY_RESET_CONFIRMATION,
    FactoryResetError,
    FactoryResetService,
    recover_interrupted_factory_reset,
)


class ResetPlatform(PlatformAdapter):
    name = "reset-test"

    def spawn_kwargs(self) -> dict[str, object]:
        return {}

    def graceful_stop(self, process: psutil.Process) -> None:
        del process

    def virtualenv_python(self, environment_dir: Path) -> Path:
        return environment_dir / "bin" / "python"


class StaticPasswords:
    def verify(self, encoded: str, password: str) -> bool:
        return encoded == "admin-encoded" and password == "correct password"


class FailingBackups:
    def create(self, **_kwargs: object) -> object:
        raise BackupError("injected mandatory backup failure")


class VerifyFailingBackups:
    def __init__(self, delegate: BackupService) -> None:
        self.delegate = delegate

    def create(self, **kwargs: object) -> object:
        return self.delegate.create(**kwargs)  # type: ignore[arg-type]

    def verify(self, _name: str) -> object:
        raise BackupError("injected mandatory verification failure")


class OwnedIdentity:
    def matches_live_process(self) -> bool:
        return True


class OwnedRuntime:
    identity = OwnedIdentity()


class OwnedProcesses:
    def __init__(self, database: Database, config: AppConfig) -> None:
        self.database = database
        self.config = config
        self.stopped: list[int] = []
        self.factory_backup_seen_before_stop = False

    def get(self, _app_id: int) -> OwnedRuntime:
        return OwnedRuntime()

    def stop(self, app_id: int, *, timeout: float) -> None:
        del timeout
        self.factory_backup_seen_before_stop = any(
            item.valid and item.purpose is ArchivePurpose.FACTORY_RESET
            for item in BackupService(self.database, self.config).list()
        )
        self.stopped.append(app_id)
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE runtime_processes
                SET pid = NULL, create_time = NULL, executable = '',
                    command_fingerprint = '', observed_state = 'stopped'
                WHERE app_id = ?
                """,
                (app_id,),
            )
            connection.execute(
                """
                UPDATE apps
                SET desired_state = 'stopped', observed_state = 'stopped'
                WHERE id = ?
                """,
                (app_id,),
            )
            Database.touch_state(connection)


class OwnedCaddy:
    def __init__(self) -> None:
        self.running = True
        self.stopped = False

    def status(self) -> object | None:
        return object() if self.running else None

    def stop(self, *, timeout: float) -> None:
        del timeout
        self.running = False
        self.stopped = True


def _state(
    tmp_path: Path,
) -> tuple[Database, AppConfig, Principal, int]:
    database, config, app_id = representative_state(tmp_path)
    admin = UserRepository(database).create(
        username="admin",
        email="admin@example.test",
        role=Role.ADMIN,
        password_hash="admin-encoded",
    )
    return database, config, Principal(admin.id, Role.ADMIN), app_id


def _service(
    database: Database,
    config: AppConfig,
    *,
    backups: BackupService | None = None,
    after_switch: object = None,
) -> FactoryResetService:
    return FactoryResetService(
        database,
        config,
        ResetPlatform(),
        passwords=cast(PasswordService, StaticPasswords()),
        backups=backups,
        after_switch=after_switch,  # type: ignore[arg-type]
    )


def _plan_and_apply(
    service: FactoryResetService,
    principal: Principal,
    *,
    now: datetime,
) -> object:
    plan = service.plan(
        principal,
        password="correct password",
        now=now,
    )
    return service.apply(
        principal,
        plan_token=plan.token,
        confirmation=FACTORY_RESET_CONFIRMATION,
        password="correct password",
        now=now,
    )


def test_plan_requires_admin_reauthentication_and_never_persists_secrets(
    tmp_path: Path,
) -> None:
    database, config, admin, app_id = _state(tmp_path)
    service = _service(database, config)
    owner = Principal(1, Role.APP_OWNER)
    with pytest.raises(AuthorizationError, match="administrator"):
        service.plan(owner, password="correct password")
    with pytest.raises(FactoryResetError, match="reauthentication"):
        service.plan(admin, password="wrong password")

    now = datetime(2026, 7, 3, 12, tzinfo=UTC)
    plan = service.plan(admin, password="correct password", now=now)
    assert plan.confirmation_phrase == "RESET WALOADER"
    assert plan.protection_days == 183
    assert plan.delete_counts["apps"] == 1
    assert plan.delete_counts["platform_users"] == 2
    assert "backups" not in plan.delete_paths
    assert "verified backup archives" in plan.preserved
    with database.connect() as connection:
        row = connection.execute(
            "SELECT token_hash, requested_by, status FROM factory_reset_plans "
            "WHERE id = ?",
            (plan.plan_id,),
        ).fetchone()
        audit = "\n".join(
            str(item["details_json"])
            for item in connection.execute("SELECT details_json FROM audit_events")
        )
    assert row["token_hash"] == hashlib.sha256(plan.token.encode()).hexdigest()
    assert row["token_hash"] != plan.token
    assert int(row["requested_by"]) == admin.user_id
    assert row["status"] == "pending"
    assert plan.token not in audit
    assert "correct password" not in audit
    assert AppRepository(database).get(app_id) is not None


def test_confirmation_reauthentication_expiry_staleness_and_replay(
    tmp_path: Path,
) -> None:
    database, config, admin, _app_id = _state(tmp_path)
    service = _service(database, config)
    now = datetime(2026, 7, 3, 12, tzinfo=UTC)

    confirmation_plan = service.plan(
        admin,
        password="correct password",
        now=now,
    )
    with pytest.raises(FactoryResetError, match="exact confirmation"):
        service.apply(
            admin,
            plan_token=confirmation_plan.token,
            confirmation="reset waloader",
            password="correct password",
            now=now,
        )
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT status FROM factory_reset_plans WHERE id = ?",
                (confirmation_plan.plan_id,),
            ).fetchone()[0]
            == "pending"
        )

    password_plan = service.plan(admin, password="correct password", now=now)
    with pytest.raises(FactoryResetError, match="reauthentication"):
        service.apply(
            admin,
            plan_token=password_plan.token,
            confirmation=FACTORY_RESET_CONFIRMATION,
            password="wrong password",
            now=now,
        )

    expired = service.plan(admin, password="correct password", now=now)
    with pytest.raises(FactoryResetError, match="expired"):
        service.apply(
            admin,
            plan_token=expired.token,
            confirmation=FACTORY_RESET_CONFIRMATION,
            password="correct password",
            now=now + timedelta(minutes=11),
        )
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT status FROM factory_reset_plans WHERE id = ?",
                (expired.plan_id,),
            ).fetchone()[0]
            == "expired"
        )

    stale = service.plan(admin, password="correct password", now=now)
    AppRepository(database).create(
        owner_id=1,
        name="Changed After Plan",
        slug="changed-after-plan",
    )
    with pytest.raises(FactoryResetError, match="stale"):
        service.apply(
            admin,
            plan_token=stale.token,
            confirmation=FACTORY_RESET_CONFIRMATION,
            password="correct password",
            now=now,
        )
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT status FROM factory_reset_plans WHERE id = ?",
                (stale.plan_id,),
            ).fetchone()[0]
            == "cancelled"
        )


def test_success_creates_protected_backup_and_fresh_bootstrap_state(
    tmp_path: Path,
) -> None:
    database, config, admin, _app_id = _state(tmp_path)
    prior = BackupService(database, config).create(name="prior-backup")
    root_config = config.paths.data_dir / "operator.toml"
    root_config.write_text("[app]\nmode='production'\n", encoding="utf-8")
    cache = config.paths.uv_cache_dir / "keep.bin"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(b"cache")
    (config.paths.caddy_config_path.parent / "process.json").write_text(
        "{}\n",
        encoding="utf-8",
    )
    now = datetime(2026, 7, 3, 12, tzinfo=UTC)

    service = _service(database, config)
    plan = service.plan(admin, password="correct password", now=now)
    result = service.apply(
        admin,
        plan_token=plan.token,
        confirmation=FACTORY_RESET_CONFIRMATION,
        password="correct password",
        now=now,
    )
    assert result.bootstrap_required  # type: ignore[attr-defined]
    backup = result.backup  # type: ignore[attr-defined]
    assert backup.purpose is ArchivePurpose.FACTORY_RESET
    assert backup.protected_until == "2027-01-02T12:00:00Z"
    assert BackupService(database, config).verify(backup.name).valid
    assert BackupService(database, config).verify(prior.name).valid
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 0
        event = connection.execute(
            """
            SELECT backup_name, protected_until, outcome, details_json
            FROM factory_reset_events
            """
        ).fetchone()
        request = connection.execute(
            "SELECT status, result_json FROM factory_reset_requests"
        ).fetchone()
    assert tuple(event)[:3] == (
        backup.name,
        backup.protected_until,
        "completed",
    )
    assert "bootstrap_required" in event["details_json"]
    assert request["status"] == "completed"
    assert "bootstrap_required" in request["result_json"]
    assert root_config.is_file()
    assert cache.read_bytes() == b"cache"
    for path in (
        config.paths.apps_dir,
        config.paths.attachments_dir,
        config.paths.uploads_dir,
        config.paths.deleted_apps_dir,
        config.paths.logs_dir,
        config.paths.tmp_dir,
        config.paths.caddy_config_path.parent,
    ):
        assert path.is_dir()
        assert not tuple(path.iterdir())
    with pytest.raises(FactoryResetError, match="invalid or consumed"):
        service.apply(
            admin,
            plan_token=plan.token,
            confirmation=FACTORY_RESET_CONFIRMATION,
            password="correct password",
            now=now,
        )
    bootstrapped = AuthenticationService(database, config.security).bootstrap_admin(
        username="new-admin",
        email="new-admin@example.test",
        password="a new secure password",
    )
    assert bootstrapped.role is Role.ADMIN


def test_protected_factory_backup_recovers_the_prior_installation(
    tmp_path: Path,
) -> None:
    database, config, admin, app_id = _state(tmp_path)
    now = datetime(2026, 7, 3, 12, tzinfo=UTC)
    result = _plan_and_apply(_service(database, config), admin, now=now)
    RestoreService(database, config).apply(
        result.backup.name,  # type: ignore[attr-defined]
        confirmed=True,
    )
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2
        restored = connection.execute(
            "SELECT slug, observed_state FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()
    assert tuple(restored) == ("sample", "stopped")
    assert (config.paths.apps_dir / "sample/versions/000001/source/app.py").is_file()


def test_backup_failure_leaves_original_installation_usable(
    tmp_path: Path,
) -> None:
    database, config, admin, app_id = _state(tmp_path)
    service = _service(
        database,
        config,
        backups=cast(BackupService, FailingBackups()),
    )
    now = datetime(2026, 7, 3, 12, tzinfo=UTC)
    plan = service.plan(admin, password="correct password", now=now)
    with pytest.raises(BackupError, match="injected mandatory backup failure"):
        service.apply(
            admin,
            plan_token=plan.token,
            confirmation=FACTORY_RESET_CONFIRMATION,
            password="correct password",
            now=now,
        )
    assert AppRepository(database).get(app_id) is not None
    assert (config.paths.apps_dir / "sample/versions/000001/source/app.py").is_file()
    with database.connect() as connection:
        request = connection.execute(
            "SELECT status FROM factory_reset_requests"
        ).fetchone()
        event = connection.execute(
            "SELECT outcome, backup_name FROM factory_reset_events"
        ).fetchone()
    assert request["status"] == "failed"
    assert tuple(event) == ("failed", "")


def test_backup_verification_failure_aborts_before_process_or_state_removal(
    tmp_path: Path,
) -> None:
    database, config, admin, app_id = _state(tmp_path)
    service = _service(
        database,
        config,
        backups=cast(
            BackupService,
            VerifyFailingBackups(BackupService(database, config)),
        ),
    )
    now = datetime(2026, 7, 3, 12, tzinfo=UTC)
    plan = service.plan(admin, password="correct password", now=now)
    with pytest.raises(BackupError, match="verification failure"):
        service.apply(
            admin,
            plan_token=plan.token,
            confirmation=FACTORY_RESET_CONFIRMATION,
            password="correct password",
            now=now,
        )
    assert AppRepository(database).get(app_id) is not None
    assert (config.paths.apps_dir / "sample/versions/000001/source/app.py").is_file()
    reset_archives = [
        item
        for item in BackupService(database, config).list()
        if item.valid and item.purpose is ArchivePurpose.FACTORY_RESET
    ]
    assert len(reset_archives) == 1
    assert reset_archives[0].protected_until is not None


def test_owned_children_and_caddy_stop_only_after_mandatory_backup(
    tmp_path: Path,
) -> None:
    database, config, admin, app_id = _state(tmp_path)
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            UPDATE runtime_processes
            SET pid = 12345, create_time = 1.0, executable = '/owned/python',
                command_fingerprint = 'owned'
            WHERE app_id = ?
            """,
            (app_id,),
        )
        Database.touch_state(connection)
    processes = OwnedProcesses(database, config)
    caddy = OwnedCaddy()
    service = FactoryResetService(
        database,
        config,
        ResetPlatform(),
        passwords=cast(PasswordService, StaticPasswords()),
        processes=cast(object, processes),  # type: ignore[arg-type]
        caddy=cast(object, caddy),  # type: ignore[arg-type]
    )
    now = datetime(2026, 7, 3, 12, tzinfo=UTC)
    _plan_and_apply(service, admin, now=now)
    assert processes.stopped == [app_id]
    assert processes.factory_backup_seen_before_stop
    assert caddy.stopped
    reset_archives = [
        item
        for item in BackupService(database, config).list()
        if item.valid and item.purpose is ArchivePurpose.FACTORY_RESET
    ]
    assert len(reset_archives) == 1
    with sqlite3.connect(reset_archives[0].path / "state/waloader.db") as connection:
        desired = connection.execute(
            "SELECT desired_state FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()[0]
    assert desired == "running"


def test_switch_failure_rolls_back_every_item_and_keeps_protected_backup(
    tmp_path: Path,
) -> None:
    database, config, admin, app_id = _state(tmp_path)

    def fail(item: str) -> None:
        if item == "attachments":
            raise RuntimeError("injected switch failure")

    service = _service(database, config, after_switch=fail)
    now = datetime(2026, 7, 3, 12, tzinfo=UTC)
    plan = service.plan(admin, password="correct password", now=now)
    with pytest.raises(RuntimeError, match="injected switch failure"):
        service.apply(
            admin,
            plan_token=plan.token,
            confirmation=FACTORY_RESET_CONFIRMATION,
            password="correct password",
            now=now,
        )
    assert database.integrity_check() == "ok"
    assert AppRepository(database).get(app_id) is not None
    assert (config.paths.apps_dir / "sample/versions/000001/source/app.py").is_file()
    factory_backups = [
        item
        for item in BackupService(database, config).list()
        if item.valid and item.purpose is ArchivePurpose.FACTORY_RESET
    ]
    assert len(factory_backups) == 1
    assert factory_backups[0].protected_until is not None
    assert not (config.paths.data_dir / ".factory-reset-switch.json").exists()
    assert not tuple(config.paths.data_dir.glob(".factory-reset-stage-*"))
    assert not tuple(config.paths.data_dir.glob(".factory-reset-rollback-*"))


def test_durable_switch_recovery_restores_original_partial_state(
    tmp_path: Path,
) -> None:
    _database, config, _admin, _app_id = _state(tmp_path)
    stage = config.paths.data_dir / ".factory-reset-stage-test"
    rollback = config.paths.data_dir / ".factory-reset-rollback-test"
    stage.mkdir()
    rollback.mkdir()
    originals = {
        item: (config.paths.data_dir / item).exists()
        for item in (
            "waloader.db",
            "apps",
            "attachments",
            "uploads",
            "deleted-apps",
            "logs",
            "tmp",
            "caddy",
        )
    }
    original_apps = config.paths.apps_dir
    original_apps.replace(rollback / "apps")
    (stage / "apps").mkdir()
    (stage / "apps" / "fresh.txt").write_text("fresh\n", encoding="utf-8")
    (stage / "apps").replace(original_apps)
    (config.paths.data_dir / ".factory-reset-switch.json").write_text(
        json.dumps(
            {
                "format_version": 1,
                "phase": "switching",
                "stage": stage.name,
                "rollback": rollback.name,
                "originals": originals,
                "request_id": "request",
            }
        ),
        encoding="utf-8",
    )

    assert recover_interrupted_factory_reset(config)
    assert (config.paths.apps_dir / "sample/versions/000001/source/app.py").is_file()
    assert not (config.paths.apps_dir / "fresh.txt").exists()
    assert not stage.exists()
    assert not rollback.exists()


def test_retention_never_deletes_protected_or_invalid_archives_early(
    tmp_path: Path,
) -> None:
    database, base, _admin, _app_id = _state(tmp_path)
    config = replace(
        base,
        retention=replace(base.retention, backup_days=1),
    )
    backups = BackupService(database, config)
    created = datetime.now(UTC)
    protected = backups.create(
        name="protected-reset",
        purpose=ArchivePurpose.FACTORY_RESET,
        protected_until=created + timedelta(days=300),
    )
    backups.create(name="newest")
    assert backups.apply_retention(now=created + timedelta(days=200)) == ()
    assert protected.path.is_dir()
    deleted = backups.apply_retention(now=created + timedelta(days=400))
    assert deleted == ("protected-reset",)

    invalid = backups.create(name="invalid-protection")
    manifest_path = invalid.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["protected_until"] = "not-a-time"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    assert not next(item for item in backups.list() if item.name == invalid.name).valid
    backups.apply_retention(now=created + timedelta(days=800))
    assert invalid.path.is_dir()


def test_online_request_is_durable_but_does_not_reset_inside_caller(
    tmp_path: Path,
) -> None:
    database, config, admin, app_id = _state(tmp_path)
    now = datetime(2026, 7, 3, 12, tzinfo=UTC)
    service = _service(database, config)
    plan = service.plan(admin, password="correct password", now=now)
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            INSERT INTO controller_leases(name, owner_id, heartbeat_at, expires_at)
            VALUES ('controller', 'owner', ?, ?)
            """,
            (
                now.isoformat().replace("+00:00", "Z"),
                (now + timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
            ),
        )
        Database.touch_state(connection)
    # The lease mutation deliberately makes the first plan stale.
    with pytest.raises(FactoryResetError, match="controller must be stopped"):
        service.apply(
            admin,
            plan_token=plan.token,
            confirmation=FACTORY_RESET_CONFIRMATION,
            password="correct password",
            now=now,
        )
    with pytest.raises(FactoryResetError, match="stale"):
        service.request_online(
            admin,
            plan_token=plan.token,
            confirmation=FACTORY_RESET_CONFIRMATION,
            password="correct password",
            now=now,
        )
    plan = service.plan(admin, password="correct password", now=now)
    request = service.request_online(
        admin,
        plan_token=plan.token,
        confirmation=FACTORY_RESET_CONFIRMATION,
        password="correct password",
        now=now,
    )
    assert request.status == "pending"
    assert service.next_pending_request() == request
    assert AppRepository(database).get(app_id) is not None
    assert not any(
        item.purpose is ArchivePurpose.FACTORY_RESET
        for item in BackupService(database, config).list()
    )
