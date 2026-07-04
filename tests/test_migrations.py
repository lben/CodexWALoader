from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path
from typing import cast

import psutil
import pytest

from tests.test_backups import representative_state
from waloader.config import AppConfig, load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.platform import PlatformAdapter
from waloader.services.authorization import Principal
from waloader.services.backups import BackupError, RestoreService
from waloader.services.migrations import MigrationError, MigrationService
from waloader.services.ports import PortAllocator
from waloader.services.uv import PreparedEnvironment, UvError, UvService


class MigrationPlatform(PlatformAdapter):
    name = "migration-test"

    def spawn_kwargs(self) -> dict[str, object]:
        return {}

    def graceful_stop(self, process: psutil.Process) -> None:
        del process

    def virtualenv_python(self, environment_dir: Path) -> Path:
        return environment_dir / "bin" / "python"

    def is_port_available(self, host: str, port: int) -> bool:
        del host, port
        return True


class FailingUv:
    def prepare_candidate(
        self,
        *,
        source_dir: Path,
        environment_dir: Path,
        sdk_project_dir: Path,
        run_tests: bool = True,
        timeout: float = 600,
    ) -> object:
        del source_dir, sdk_project_dir, run_tests, timeout
        environment_dir.mkdir(parents=True)
        (environment_dir / "partial").write_text("partial\n", encoding="utf-8")
        raise UvError("injected preparation failure")


class SuccessfulUv:
    def prepare_candidate(
        self,
        *,
        source_dir: Path,
        environment_dir: Path,
        sdk_project_dir: Path,
        run_tests: bool = True,
        timeout: float = 600,
    ) -> PreparedEnvironment:
        del sdk_project_dir, timeout
        python = environment_dir / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text("test interpreter\n", encoding="utf-8")
        working_source = environment_dir.parent / "build-source"
        shutil.copytree(source_dir, working_source)
        return PreparedEnvironment(
            environment_dir,
            python,
            working_source,
            False,
            run_tests,
            (),
        )


def _admin(database: Database, username: str) -> Principal:
    user = UserRepository(database).create(
        username=username,
        email=f"{username}@example.test",
        role=Role.ADMIN,
        password_hash="admin-hash",
    )
    return Principal(user.id, Role.ADMIN)


def _target(
    root: Path,
) -> tuple[Database, AppConfig, Principal, int]:
    config = load_config(environ={"WALOADER_DATA_DIR": str(root / "target é state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    principal = _admin(database, "target-admin")
    owner = UserRepository(database).create(
        username="target-owner",
        email="target-owner@example.test",
        role=Role.APP_OWNER,
        password_hash="owner-hash",
    )
    return database, config, principal, owner.id


def _service(
    database: Database,
    config: AppConfig,
    *,
    uv_service: UvService | None = None,
) -> MigrationService:
    return MigrationService(
        database,
        config,
        MigrationPlatform(),
        sdk_project_dir=Path("sdk"),
        uv_service=uv_service,
    )


def test_child_app_export_accepts_stable_source_id_and_rejects_unknown_id(
    tmp_path: Path,
) -> None:
    database, config, app_id = representative_state(tmp_path)
    admin = _admin(database, "source-admin")
    service = _service(database, config)

    archive = service.export_apps(
        admin,
        app_ids=(app_id,),
        name="selected-by-id",
    )

    assert archive.selected_apps == ("sample",)
    with pytest.raises(MigrationError, match="unknown app ID"):
        service.export_apps(admin, app_ids=(app_id + 10_000,))


def test_app_migration_plan_reports_target_dependency_policy_conflicts(
    tmp_path: Path,
) -> None:
    source_database, source_config, _app_id = representative_state(tmp_path / "source")
    source_dir = source_config.paths.apps_dir / "sample/versions/000001/source"
    (source_dir / "pyproject.toml").write_text(
        "[project]\nname = 'sample'\nversion = '0.1.0'\n"
        "dependencies = ['requests>=2']\n",
        encoding="utf-8",
    )
    source_admin = _admin(source_database, "source-admin")
    archive = _service(source_database, source_config).export_apps(
        source_admin,
        app_slugs=("sample",),
        name="dependency-policy",
    )
    target_database, target_config, target_admin, _owner_id = _target(tmp_path)
    target_config = replace(
        target_config,
        dependencies_policy=replace(
            target_config.dependencies_policy,
            require_admin_approval_for_new_dependencies=True,
        ),
    )
    shutil.copytree(
        archive.path,
        target_config.paths.backups_dir / archive.name,
    )
    service = _service(target_database, target_config)

    blocked = service.plan_apps(
        target_admin,
        archive.name,
        owner_map={"owner": "target-owner"},
    )
    assert blocked.import_plan is not None
    assert blocked.import_plan.unsupported_dependencies == (
        "sample/version-1: dependency requires admin approval: requests",
    )
    assert {item.kind for item in blocked.import_plan.conflicts} == {
        "dependency-policy"
    }

    with target_database.transaction(immediate=True) as connection:
        connection.execute(
            """
            INSERT INTO dependency_approvals(
                normalized_name, approved_by, approved_at
            ) VALUES ('requests', ?, '2026-07-03T00:00:00Z')
            """,
            (target_admin.user_id,),
        )
    allowed = service.plan_apps(
        target_admin,
        archive.name,
        owner_map={"owner": "target-owner"},
    )
    assert allowed.import_plan is not None
    assert allowed.import_plan.applicable
    assert allowed.import_plan.unsupported_dependencies == ()


def test_child_app_migration_remaps_ids_allocates_port_and_preserves_roots(
    tmp_path: Path,
) -> None:
    source_database, source_config, source_app_id = representative_state(
        tmp_path / "source ü root"
    )
    source_admin = _admin(source_database, "source-admin")
    source = _service(source_database, source_config)
    definition = source.export_apps(
        source_admin,
        app_slugs=("sample",),
        name="sample-definition-migration",
    )
    assert not definition.includes_app_data
    archive = source.export_apps(
        source_admin,
        app_slugs=("sample",),
        include_data=True,
        name="sample-data-migration",
    )

    target_database, target_config, target_admin, target_owner_id = _target(tmp_path)
    unrelated = AppRepository(target_database).create(
        owner_id=target_owner_id,
        name="Unrelated",
        slug="unrelated",
    )
    unrelated_root = target_config.paths.apps_dir / "unrelated"
    unrelated_root.mkdir(parents=True)
    (unrelated_root / "keep.txt").write_text("keep\n", encoding="utf-8")
    allocator = PortAllocator(
        target_database,
        target_config.ports,
        MigrationPlatform(),
    )
    unrelated_port = allocator.reserve(unrelated.id)
    shutil.copytree(
        archive.path,
        target_config.paths.backups_dir / archive.name,
    )

    target = _service(target_database, target_config)
    verified = target.verify_apps(target_admin, archive.name)
    assert verified.archive_id == archive.archive_id
    unmapped = target.plan_apps(target_admin, archive.name)
    assert unmapped.import_plan is not None
    assert "owner-map-required" in {
        conflict.kind for conflict in unmapped.import_plan.conflicts
    }
    plan = target.plan_apps(
        target_admin,
        archive.name,
        owner_map={"owner": "target-owner"},
    )
    assert plan.import_plan is not None
    assert plan.import_plan.applicable
    assert plan.import_plan.replaced_items == ()
    assert "app_definitions" in plan.import_plan.included_categories
    assert any("apps/sample" in item for item in plan.import_plan.target_paths)
    assert any(item.startswith("apps: ") for item in plan.import_plan.id_remapping)
    assert plan.import_plan.unsupported_dependencies == ()
    target.import_apps(
        target_admin,
        archive.name,
        confirmed=True,
        owner_map={"owner": "target-owner"},
    )

    with target_database.connect() as connection:
        imported = connection.execute(
            """
            SELECT id, owner_id, allocated_port, desired_state, observed_state
            FROM apps WHERE slug = 'sample'
            """
        ).fetchone()
        runtime = connection.execute(
            "SELECT pid, port, observed_state FROM runtime_processes WHERE app_id = ?",
            (imported["id"],),
        ).fetchone()
        relations = (
            int(
                connection.execute("SELECT COUNT(*) FROM dataset_versions").fetchone()[
                    0
                ]
            ),
            int(connection.execute("SELECT COUNT(*) FROM app_users").fetchone()[0]),
            int(
                connection.execute("SELECT COUNT(*) FROM user_attachments").fetchone()[
                    0
                ]
            ),
        )
        version_status = connection.execute(
            "SELECT status FROM app_versions WHERE app_id = ?",
            (imported["id"],),
        ).fetchone()[0]
    assert int(imported["id"]) != source_app_id
    assert int(imported["owner_id"]) == target_owner_id
    assert int(imported["allocated_port"]) == unrelated_port + 1
    assert tuple(imported)[3:] == ("stopped", "stopped")
    assert tuple(runtime) == (None, unrelated_port + 1, "stopped")
    assert relations == (1, 1, 1)
    assert version_status == "preparation_required"
    assert (unrelated_root / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert (
        target_config.paths.apps_dir / "sample/versions/000001/source/app.py"
    ).is_file()
    assert (
        source_config.paths.apps_dir / "sample/versions/000001/source/app.py"
    ).is_file()

    with pytest.raises(MigrationError, match="duplicate-import"):
        target.import_apps(
            target_admin,
            archive.name,
            confirmed=True,
            owner_map={"owner": "target-owner"},
        )


def test_app_migration_final_verification_failure_rolls_back(
    tmp_path: Path,
) -> None:
    source_database, source_config, _source_app_id = representative_state(
        tmp_path / "source"
    )
    source_admin = _admin(source_database, "source-admin")
    archive = _service(source_database, source_config).export_apps(
        source_admin,
        app_slugs=("sample",),
        name="final-verification-failure",
    )
    target_database, target_config, target_admin, _owner_id = _target(tmp_path)
    shutil.copytree(
        archive.path,
        target_config.paths.backups_dir / archive.name,
    )

    def corrupt_after_publish(path: str) -> None:
        if path.endswith("/apps/sample"):
            (
                target_config.paths.apps_dir / "sample/versions/000001/source/app.py"
            ).write_text("corrupted\n", encoding="utf-8")

    restores = RestoreService(
        target_database,
        target_config,
        after_switch=corrupt_after_publish,
    )
    service = MigrationService(
        target_database,
        target_config,
        MigrationPlatform(),
        sdk_project_dir=Path("sdk"),
        restores=restores,
    )
    with pytest.raises(BackupError, match="final import file verification"):
        service.import_apps(
            target_admin,
            archive.name,
            confirmed=True,
            owner_map={"owner": "target-owner"},
        )

    with target_database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 0
        assert (
            connection.execute("SELECT COUNT(*) FROM archive_imports").fetchone()[0]
            == 0
        )
    assert not (target_config.paths.apps_dir / "sample").exists()


def test_app_migration_preparation_failure_rolls_back_database_files_and_port(
    tmp_path: Path,
) -> None:
    source_database, source_config, _source_app_id = representative_state(
        tmp_path / "source"
    )
    source_admin = _admin(source_database, "source-admin")
    archive = _service(source_database, source_config).export_apps(
        source_admin,
        app_slugs=("sample",),
        name="prepare-failure",
    )
    target_database, target_config, target_admin, _owner_id = _target(tmp_path)
    shutil.copytree(
        archive.path,
        target_config.paths.backups_dir / archive.name,
    )
    service = _service(
        target_database,
        target_config,
        uv_service=cast(UvService, FailingUv()),
    )

    with pytest.raises(UvError, match="injected preparation failure"):
        service.import_apps(
            target_admin,
            archive.name,
            confirmed=True,
            owner_map={"owner": "target-owner"},
            prepare=True,
        )

    with target_database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 0
        assert (
            connection.execute("SELECT COUNT(*) FROM port_reservations").fetchone()[0]
            == 0
        )
        assert (
            connection.execute("SELECT COUNT(*) FROM archive_imports").fetchone()[0]
            == 0
        )
    assert not (target_config.paths.apps_dir / "sample").exists()


def test_app_migration_can_prepare_current_environment_before_commit(
    tmp_path: Path,
) -> None:
    source_database, source_config, _source_app_id = representative_state(
        tmp_path / "source"
    )
    source_admin = _admin(source_database, "source-admin")
    archive = _service(source_database, source_config).export_apps(
        source_admin,
        app_slugs=("sample",),
        name="prepared-app",
    )
    target_database, target_config, target_admin, _owner_id = _target(tmp_path)
    shutil.copytree(
        archive.path,
        target_config.paths.backups_dir / archive.name,
    )
    service = _service(
        target_database,
        target_config,
        uv_service=cast(UvService, SuccessfulUv()),
    )
    service.import_apps(
        target_admin,
        archive.name,
        confirmed=True,
        owner_map={"owner": "target-owner"},
        prepare=True,
    )

    with target_database.connect() as connection:
        version = connection.execute(
            "SELECT status, environment_json FROM app_versions"
        ).fetchone()
    assert version["status"] == "ready"
    assert '"prepared_after_import":true' in str(version["environment_json"])
    runtime = target_config.paths.apps_dir / "sample/runtime/versions/000001"
    assert (runtime / ".venv/bin/python").is_file()
    assert (runtime / "environment.json").is_file()


def test_whole_installation_migration_replaces_clean_target_and_allocates_ports(
    tmp_path: Path,
) -> None:
    source_database, source_config, source_app_id = representative_state(
        tmp_path / "source ü root"
    )
    source_admin = _admin(source_database, "source-admin")
    archive = _service(source_database, source_config).export_installation(
        source_admin,
        name="whole-installation",
    )

    target_config = load_config(
        environ={"WALOADER_DATA_DIR": str(tmp_path / "target é root")}
    )
    ensure_owned_directories(target_config.paths)
    target_database = Database(target_config.paths.database_path)
    target_database.migrate()
    target_admin = _admin(target_database, "temporary-target-admin")
    shutil.copytree(
        archive.path,
        target_config.paths.backups_dir / archive.name,
    )
    target = _service(target_database, target_config)
    plan = target.plan_installation(target_admin, archive.name)
    assert plan.import_plan is not None
    assert plan.import_plan.applicable
    target.import_installation(
        target_admin,
        archive.name,
        confirmed=True,
    )

    with target_database.connect() as connection:
        users = {
            str(row["username"])
            for row in connection.execute("SELECT username FROM users")
        }
        app = connection.execute(
            """
            SELECT id, allocated_port, desired_state, observed_state
            FROM apps WHERE slug = 'sample'
            """
        ).fetchone()
        runtime = connection.execute(
            "SELECT pid, port, observed_state FROM runtime_processes WHERE app_id = ?",
            (app["id"],),
        ).fetchone()
        version = connection.execute(
            "SELECT status, environment_json FROM app_versions WHERE app_id = ?",
            (app["id"],),
        ).fetchone()
        imported = connection.execute(
            "SELECT archive_id, scope, status FROM archive_imports "
            "WHERE archive_id = ?",
            (archive.archive_id,),
        ).fetchone()
    assert users == {"owner", "source-admin"}
    assert int(app["id"]) == source_app_id
    assert int(app["allocated_port"]) == target_config.ports.child_app_start
    assert tuple(app)[2:] == ("running", "stopped")
    assert tuple(runtime) == (
        None,
        target_config.ports.child_app_start,
        "stopped",
    )
    assert tuple(version) == ("preparation_required", "{}")
    assert tuple(imported) == (archive.archive_id, "full", "completed")
    assert (
        target_config.paths.apps_dir / "sample/versions/000001/source/app.py"
    ).is_file()
    assert (
        target_config.paths.apps_dir / "sample/datasets/1/000001/dataset.csv"
    ).is_file()
    with pytest.raises(Exception, match="duplicate-import"):
        target.import_installation(
            Principal(source_admin.user_id, Role.ADMIN),
            archive.name,
            confirmed=True,
        )


def test_whole_installation_preparation_failure_restores_original_target(
    tmp_path: Path,
) -> None:
    source_database, source_config, _source_app_id = representative_state(
        tmp_path / "source"
    )
    source_admin = _admin(source_database, "source-admin")
    archive = _service(source_database, source_config).export_installation(
        source_admin,
        name="whole-rollback",
    )
    target_config = load_config(
        environ={"WALOADER_DATA_DIR": str(tmp_path / "rollback target")}
    )
    ensure_owned_directories(target_config.paths)
    target_database = Database(target_config.paths.database_path)
    target_database.migrate()
    target_admin = _admin(target_database, "temporary-target-admin")
    shutil.copytree(
        archive.path,
        target_config.paths.backups_dir / archive.name,
    )
    service = _service(
        target_database,
        target_config,
        uv_service=cast(UvService, FailingUv()),
    )

    with pytest.raises(UvError, match="injected preparation failure"):
        service.import_installation(
            target_admin,
            archive.name,
            confirmed=True,
            prepare=True,
        )

    with target_database.connect() as connection:
        assert [
            row["username"] for row in connection.execute("SELECT username FROM users")
        ] == ["temporary-target-admin"]
        assert connection.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 0
        assert (
            connection.execute("SELECT COUNT(*) FROM archive_imports").fetchone()[0]
            == 0
        )
    assert not (target_config.paths.apps_dir / "sample").exists()
    assert (target_config.paths.backups_dir / archive.name).is_dir()
