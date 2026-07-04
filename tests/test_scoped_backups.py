from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_backups import representative_state
from waloader.config import AppConfig, load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import ArchiveScope, ArchiveSelection, Role
from waloader.paths import ensure_owned_directories
from waloader.services.archive_records import read_records, record_block
from waloader.services.backups import (
    BackupError,
    BackupService,
    RestoreService,
    _manifest_hash,
)


def _add_unselected_app(database: Database, state: Path, owner_id: int) -> int:
    app = AppRepository(database).create(
        owner_id=owner_id,
        name="Other App",
        slug="other-app",
    )
    source = state / "apps" / "other-app" / "versions" / "000001" / "source"
    source.mkdir(parents=True)
    (source / "app.py").write_text("print('other')\n", encoding="utf-8")
    return app.id


def _copy_to_target(
    source: Path,
    tmp_path: Path,
) -> tuple[Database, AppConfig, str]:
    target_config = load_config(
        environ={"WALOADER_DATA_DIR": str(tmp_path / "target state")}
    )
    ensure_owned_directories(target_config.paths)
    target_database = Database(target_config.paths.database_path)
    target_database.migrate()
    target_admin = UserRepository(target_database).create(
        username="target-admin",
        email="target-admin@example.test",
        role=Role.ADMIN,
        password_hash="admin-hash",
    )
    UserRepository(target_database).create(
        username="owner",
        email="target-owner@example.test",
        role=Role.APP_OWNER,
        password_hash="owner-hash",
    )
    destination = target_config.paths.backups_dir / source.name
    shutil.copytree(source, destination)
    return target_database, target_config, str(target_admin.id)


def test_scoped_archives_contain_exact_logical_categories(tmp_path: Path) -> None:
    database, config, app_id = representative_state(tmp_path)
    with database.connect() as connection:
        owner_id = int(
            connection.execute(
                "SELECT owner_id FROM apps WHERE id = ?",
                (app_id,),
            ).fetchone()[0]
        )
    _add_unselected_app(database, config.paths.data_dir, owner_id)
    backups = BackupService(database, config)

    platform = backups.create(
        name="platform-only",
        selection=ArchiveSelection(ArchiveScope.PLATFORM),
    )
    assert platform.scope is ArchiveScope.PLATFORM
    platform_records = read_records(
        platform.path / "state" / "records.json",
        expected_scope=ArchiveScope.PLATFORM,
        max_rows=config.archives.max_record_rows,
    )
    assert record_block(platform_records, "apps") == {}
    assert record_block(platform_records, "platform")["users"]
    assert not (platform.path / "state/waloader.db").exists()
    assert not (platform.path / "state/apps").exists()

    definitions = backups.create(
        name="sample-definition",
        selection=ArchiveSelection(ArchiveScope.APPS, ("sample",)),
    )
    definition_records = read_records(
        definitions.path / "state" / "records.json",
        expected_scope=ArchiveScope.APPS,
        max_rows=config.archives.max_record_rows,
    )
    definition_apps = record_block(definition_records, "apps")
    assert [row["slug"] for row in definition_apps["apps"]] == ["sample"]
    assert definition_apps["dataset_versions"] == []
    assert definition_apps["app_users"] == []
    assert definition_apps["user_attachments"] == []
    assert not (definitions.path / "state/apps/sample/datasets").exists()
    assert not (definitions.path / "state/attachments").exists()
    assert not (definitions.path / "state/uploads").exists()
    assert not (definitions.path / "state/apps/other-app").exists()

    with_data = backups.create(
        name="sample-with-data",
        selection=ArchiveSelection(ArchiveScope.APPS_WITH_DATA, ("sample",)),
    )
    data_records = read_records(
        with_data.path / "state" / "records.json",
        expected_scope=ArchiveScope.APPS_WITH_DATA,
        max_rows=config.archives.max_record_rows,
    )
    data_apps = record_block(data_records, "apps")
    assert len(data_apps["dataset_versions"]) == 1
    assert len(data_apps["app_users"]) == 1
    assert len(data_apps["user_attachments"]) == 1
    assert (with_data.path / "state/apps/sample/datasets").is_dir()
    assert (
        with_data.path / "state/attachments/apps/sample/users/1/evidence.txt"
    ).is_file()
    assert not (with_data.path / "state/apps/other-app").exists()

    selected_apps = backups.create(
        name="selected-app-definitions",
        selection=ArchiveSelection(
            ArchiveScope.APPS,
            ("sample", "other-app"),
        ),
    )
    assert set(selected_apps.selected_apps) == {"sample", "other-app"}

    all_apps = backups.create(
        name="all-app-definitions",
        selection=ArchiveSelection(ArchiveScope.APPS, all_apps=True),
    )
    assert set(all_apps.selected_apps) == {"sample", "other-app"}


def test_full_archive_scrubs_ephemeral_runtime_and_session_state(
    tmp_path: Path,
) -> None:
    database, config, app_id = representative_state(tmp_path)
    with database.transaction(immediate=True) as connection:
        owner_id = int(
            connection.execute(
                "SELECT owner_id FROM apps WHERE id = ?",
                (app_id,),
            ).fetchone()[0]
        )
        connection.execute(
            """
            INSERT INTO sessions(id, user_id, token_hash, expires_at)
            VALUES ('session', ?, 'token-hash', '2099-01-01T00:00:00Z')
            """,
            (owner_id,),
        )
        connection.execute(
            """
            UPDATE runtime_processes
            SET pid = 1234, create_time = 12.5, executable = '/old/python',
                command_fingerprint = 'old', port = 8601
            WHERE app_id = ?
            """,
            (app_id,),
        )
    archive = BackupService(database, config).create(name="scrubbed")
    snapshot = sqlite3.connect(archive.path / "state/waloader.db")
    try:
        assert snapshot.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        runtime = snapshot.execute(
            "SELECT pid, create_time, executable, command_fingerprint, port, "
            "observed_state FROM runtime_processes"
        ).fetchone()
        assert runtime == (None, None, "", "", None, "stopped")
        app = snapshot.execute(
            "SELECT desired_state, observed_state, allocated_port FROM apps"
        ).fetchone()
        assert app == ("running", "stopped", None)
    finally:
        snapshot.close()


def test_app_with_data_import_remaps_relationships_and_files(
    tmp_path: Path,
) -> None:
    source_database, source_config, source_app_id = representative_state(
        tmp_path / "source"
    )
    archive = BackupService(source_database, source_config).create(
        name="app-transfer",
        selection=ArchiveSelection(ArchiveScope.APPS_WITH_DATA, ("sample",)),
    )
    target_database, target_config, _admin_id = _copy_to_target(
        archive.path,
        tmp_path,
    )
    restore = RestoreService(target_database, target_config)
    plan = restore.plan("app-transfer")
    assert plan.import_plan is not None
    assert plan.import_plan.applicable
    restore.apply("app-transfer", confirmed=True)

    with target_database.connect() as connection:
        app = connection.execute(
            "SELECT id, owner_id, current_version, observed_state FROM apps "
            "WHERE slug = 'sample'"
        ).fetchone()
        owner = connection.execute(
            "SELECT id FROM users WHERE username = 'owner'"
        ).fetchone()
        concept = connection.execute(
            "SELECT id, current_version FROM dataset_concepts WHERE app_id = ?",
            (app["id"],),
        ).fetchone()
        dataset = connection.execute(
            "SELECT concept_id, relative_path FROM dataset_versions"
        ).fetchone()
        app_user = connection.execute("SELECT id, app_id FROM app_users").fetchone()
        attachment = connection.execute(
            "SELECT app_user_id, relative_path FROM user_attachments"
        ).fetchone()
        imported = connection.execute(
            "SELECT archive_id, status FROM archive_imports"
        ).fetchone()
    assert int(app["owner_id"]) == int(owner["id"])
    assert int(app["id"]) != source_app_id or int(owner["id"]) != 1
    assert tuple(app)[2:] == (1, "stopped")
    assert int(dataset["concept_id"]) == int(concept["id"])
    assert int(concept["current_version"]) == 1
    assert int(app_user["app_id"]) == int(app["id"])
    assert int(attachment["app_user_id"]) == int(app_user["id"])
    assert str(dataset["relative_path"]).startswith("apps/sample/")
    assert str(attachment["relative_path"]).startswith("attachments/apps/sample/")
    assert (
        target_config.paths.apps_dir / "sample/versions/000001/source/app.py"
    ).is_file()
    assert (
        target_config.paths.attachments_dir
        / Path(*str(attachment["relative_path"]).split("/")[1:])
    ).is_file()
    assert tuple(imported) == (archive.archive_id, "completed")

    with pytest.raises(BackupError, match="duplicate-import"):
        restore.apply("app-transfer", confirmed=True)


def test_definition_only_import_excludes_child_data(tmp_path: Path) -> None:
    source_database, source_config, _app_id = representative_state(tmp_path / "source")
    archive = BackupService(source_database, source_config).create(
        name="definition-transfer",
        selection=ArchiveSelection(ArchiveScope.APPS, ("sample",)),
    )
    target_database, target_config, _admin_id = _copy_to_target(
        archive.path,
        tmp_path,
    )
    RestoreService(target_database, target_config).apply(
        "definition-transfer",
        confirmed=True,
    )
    with target_database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 1
        assert (
            connection.execute("SELECT COUNT(*) FROM dataset_concepts").fetchone()[0]
            == 1
        )
        assert (
            connection.execute("SELECT COUNT(*) FROM dataset_versions").fetchone()[0]
            == 0
        )
        assert connection.execute("SELECT COUNT(*) FROM app_users").fetchone()[0] == 0
    assert not (target_config.paths.apps_dir / "sample/datasets").exists()
    assert not (target_config.paths.attachments_dir / "apps/sample").exists()


def test_app_import_conflicts_require_explicit_owner_slug_and_name_mapping(
    tmp_path: Path,
) -> None:
    source_database, source_config, _app_id = representative_state(tmp_path / "source")
    archive = BackupService(source_database, source_config).create(
        name="conflict-transfer",
        selection=ArchiveSelection(ArchiveScope.APPS, ("sample",)),
    )
    target_database, target_config, _admin_id = _copy_to_target(
        archive.path,
        tmp_path,
    )
    with target_database.connect() as connection:
        target_owner = int(
            connection.execute(
                "SELECT id FROM users WHERE username = 'owner'"
            ).fetchone()[0]
        )
    AppRepository(target_database).create(
        owner_id=target_owner,
        name="Sample",
        slug="sample",
    )
    restore = RestoreService(target_database, target_config)
    conflict_plan = restore.plan("conflict-transfer")
    assert conflict_plan.import_plan is not None
    assert {item.kind for item in conflict_plan.import_plan.conflicts} == {
        "name",
        "slug",
    }

    mapped = restore.plan(
        "conflict-transfer",
        owner_map={"owner": "owner"},
        slug_map={"sample": "sample-imported"},
        name_map={"sample": "Sample Imported"},
    )
    assert mapped.import_plan is not None
    assert mapped.import_plan.applicable
    restore.apply(
        "conflict-transfer",
        confirmed=True,
        owner_map={"owner": "owner"},
        slug_map={"sample": "sample-imported"},
        name_map={"sample": "Sample Imported"},
    )
    with target_database.connect() as connection:
        imported = connection.execute(
            "SELECT name, slug, observed_state FROM apps WHERE slug = 'sample-imported'"
        ).fetchone()
    assert tuple(imported) == ("Sample Imported", "sample-imported", "stopped")
    assert (target_config.paths.apps_dir / "sample-imported").is_dir()


def test_platform_restore_replaces_platform_state_only_on_empty_target(
    tmp_path: Path,
) -> None:
    source_database, source_config, _app_id = representative_state(tmp_path / "source")
    archive = BackupService(source_database, source_config).create(
        name="platform-transfer",
        selection=ArchiveSelection(ArchiveScope.PLATFORM),
    )
    blocked_database, blocked_config, _blocked_admin = _copy_to_target(
        archive.path,
        tmp_path / "blocked",
    )
    with blocked_database.connect() as connection:
        blocked_owner = int(
            connection.execute(
                "SELECT id FROM users WHERE username = 'owner'"
            ).fetchone()[0]
        )
    AppRepository(blocked_database).create(
        owner_id=blocked_owner,
        name="Existing",
        slug="existing",
    )
    blocked_plan = RestoreService(blocked_database, blocked_config).plan(
        "platform-transfer"
    )
    assert blocked_plan.import_plan is not None
    assert blocked_plan.import_plan.conflicts[0].kind == "target-apps"

    target_database, target_config, _admin_id = _copy_to_target(
        archive.path,
        tmp_path,
    )
    RestoreService(target_database, target_config).apply(
        "platform-transfer",
        confirmed=True,
    )
    with target_database.connect() as connection:
        users = connection.execute(
            "SELECT username FROM users ORDER BY username"
        ).fetchall()
        assert [row["username"] for row in users] == ["owner"]
        assert connection.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 0

    with target_database.connect() as connection:
        owner_id = int(
            connection.execute(
                "SELECT id FROM users WHERE username = 'owner'"
            ).fetchone()[0]
        )
    AppRepository(target_database).create(
        owner_id=owner_id,
        name="Target",
        slug="target",
    )
    plan = RestoreService(target_database, target_config).plan("platform-transfer")
    assert plan.import_plan is not None
    assert not plan.import_plan.applicable
    assert plan.import_plan.conflicts[0].kind == "duplicate-import"


def test_selective_import_switch_failure_rolls_back_database_and_files(
    tmp_path: Path,
) -> None:
    source_database, source_config, _app_id = representative_state(tmp_path / "source")
    archive = BackupService(source_database, source_config).create(
        name="rollback-transfer",
        selection=ArchiveSelection(ArchiveScope.APPS_WITH_DATA, ("sample",)),
    )
    target_database, target_config, _admin_id = _copy_to_target(
        archive.path,
        tmp_path,
    )

    def fail(_item: str) -> None:
        raise RuntimeError("injected import switch failure")

    with pytest.raises(RuntimeError, match="injected"):
        RestoreService(
            target_database,
            target_config,
            after_switch=fail,
        ).apply("rollback-transfer", confirmed=True)
    with target_database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM apps").fetchone()[0] == 0
        assert (
            connection.execute("SELECT COUNT(*) FROM archive_imports").fetchone()[0]
            == 0
        )
    assert not (target_config.paths.apps_dir / "sample").exists()


def test_selective_verifier_rejects_excluded_and_unsafe_logical_data(
    tmp_path: Path,
) -> None:
    database, config, _app_id = representative_state(tmp_path)
    backups = BackupService(database, config)
    definition = backups.create(
        name="definition-tamper",
        selection=ArchiveSelection(ArchiveScope.APPS, ("sample",)),
    )
    leaked = definition.path / "state/apps/sample/datasets/leak.csv"
    leaked.parent.mkdir(parents=True)
    leaked.write_bytes(b"secret")
    manifest_path = definition.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"]["state/apps/sample/datasets/leak.csv"] = {
        "size_bytes": 6,
        "sha256": hashlib.sha256(b"secret").hexdigest(),
    }
    manifest["size_bytes"] += 6
    manifest["manifest_sha256"] = _manifest_hash(manifest)
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(BackupError, match="excluded file"):
        backups.verify("definition-tamper")

    with_data = backups.create(
        name="records-tamper",
        selection=ArchiveSelection(ArchiveScope.APPS_WITH_DATA, ("sample",)),
    )
    records_path = with_data.path / "state/records.json"
    records = json.loads(records_path.read_text(encoding="utf-8"))
    records["apps"]["dataset_versions"][0]["relative_path"] = "../outside.csv"
    encoded = json.dumps(records, indent=2, sort_keys=True) + "\n"
    records_path.write_text(encoded, encoding="utf-8")
    manifest_path = with_data.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"]["state/records.json"] = {
        "size_bytes": len(encoded.encode()),
        "sha256": hashlib.sha256(encoded.encode()).hexdigest(),
    }
    manifest["size_bytes"] = sum(
        item["size_bytes"] for item in manifest["files"].values()
    )
    manifest["manifest_sha256"] = _manifest_hash(manifest)
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(BackupError, match="unsafe backup dataset path"):
        backups.verify("records-tamper")

    collision = backups.create(
        name="collision-tamper",
        selection=ArchiveSelection(ArchiveScope.APPS, ("sample",)),
    )
    collision_file = collision.path / "state/apps/sample/versions/000001/source/APP.PY"
    collision_file.write_bytes(b"collision")
    manifest_path = collision.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    relative = "state/apps/sample/versions/000001/source/APP.PY"
    manifest["files"][relative] = {
        "size_bytes": len(b"collision"),
        "sha256": hashlib.sha256(b"collision").hexdigest(),
    }
    manifest["size_bytes"] += len(b"collision")
    manifest["manifest_sha256"] = _manifest_hash(manifest)
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(BackupError, match="portable path collision"):
        backups.verify("collision-tamper")


def test_archive_resource_limits_apply_to_creation_and_verification(
    tmp_path: Path,
) -> None:
    database, base, _app_id = representative_state(tmp_path)
    limited = replace(
        base,
        archives=replace(base.archives, max_files=1),
    )
    with pytest.raises(BackupError, match="file-count limit"):
        BackupService(database, limited).create(name="too-many-files")


def test_retained_app_archive_import_stays_retained(tmp_path: Path) -> None:
    source_database, source_config, source_app_id = representative_state(
        tmp_path / "source"
    )
    source_active = source_config.paths.apps_dir / "sample"
    source_deleted = source_config.paths.deleted_apps_dir / f"{source_app_id}-sample"
    source_active.replace(source_deleted)
    with source_database.transaction(immediate=True) as connection:
        connection.execute(
            """
            UPDATE apps
            SET desired_state = 'deleted', observed_state = 'deleted',
                deleted_at = '2026-01-01T00:00:00Z',
                hard_delete_after = '2027-01-01T00:00:00Z'
            WHERE id = ?
            """,
            (source_app_id,),
        )
        connection.execute(
            "UPDATE runtime_processes SET observed_state = 'deleted' WHERE app_id = ?",
            (source_app_id,),
        )
        Database.touch_state(connection)
    archive = BackupService(source_database, source_config).create(
        name="retained-transfer",
        selection=ArchiveSelection(ArchiveScope.APPS_WITH_DATA, ("sample",)),
    )
    target_database, target_config, _admin_id = _copy_to_target(
        archive.path,
        tmp_path,
    )
    RestoreService(target_database, target_config).apply(
        "retained-transfer",
        confirmed=True,
    )
    with target_database.connect() as connection:
        imported = connection.execute(
            "SELECT id, deleted_at, observed_state FROM apps WHERE slug = 'sample'"
        ).fetchone()
    assert imported["deleted_at"] is not None
    assert imported["observed_state"] == "deleted"
    assert (target_config.paths.deleted_apps_dir / f"{imported['id']}-sample").is_dir()
    assert not (target_config.paths.apps_dir / "sample").exists()


def test_format_v1_full_backup_remains_verifiable(tmp_path: Path) -> None:
    database, config, _app_id = representative_state(tmp_path)
    archive = BackupService(database, config).create(name="legacy-shape")
    manifest_path = archive.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for key in (
        "archive_id",
        "purpose",
        "scope",
        "selected_apps",
        "includes_app_data",
        "protected_until",
    ):
        manifest.pop(key)
    manifest["backup_format_version"] = 1
    manifest["manifest_sha256"] = _manifest_hash(manifest)
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    verified = BackupService(database, config).verify("legacy-shape")
    assert verified.format_version == 1
    assert verified.scope is ArchiveScope.FULL
