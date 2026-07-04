from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from waloader.config import AppConfig, load_config
from waloader.db import AppRepository, Database, SettingsRepository, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.services.backups import (
    BackupError,
    BackupService,
    RestoreService,
    _manifest_hash,
)

_DATASET_BYTES = b"id\n1\n"
_DATASET_HASH = hashlib.sha256(_DATASET_BYTES).hexdigest()
_ATTACHMENT_BYTES = b"evidence"
_ATTACHMENT_HASH = hashlib.sha256(_ATTACHMENT_BYTES).hexdigest()


def representative_state(
    tmp_path: Path,
) -> tuple[Database, AppConfig, int]:
    config = load_config(
        environ={
            "WALOADER_DATA_DIR": str(tmp_path / "state"),
            "WALOADER_UV_CONFIG_FILE": str(tmp_path / "private" / "uv.toml"),
        }
    )
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    owner = UserRepository(database).create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    app = AppRepository(database).create(
        owner_id=owner.id,
        name="Sample",
        slug="sample",
    )
    with database.transaction(immediate=True) as connection:
        version = connection.execute(
            """
            INSERT INTO app_versions(
                app_id, version_number, status, bundle_sha256, manifest_json,
                sdk_version, source_relative_path, created_by
            ) VALUES (?, 1, 'deployed', 'hash', '{"entrypoint":"app.py"}',
                      '0.1', 'apps/sample/versions/000001/source', ?)
            """,
            (app.id, owner.id),
        )
        concept = connection.execute(
            "INSERT INTO dataset_concepts(app_id, name) VALUES (?, 'positions')",
            (app.id,),
        )
        app_user = connection.execute(
            """
            INSERT INTO app_users(app_id, username, email, password_hash)
            VALUES (?, 'alice', 'alice@example.test', 'child-hash')
            """,
            (app.id,),
        )
        connection.execute(
            """
            INSERT INTO dataset_versions(
                concept_id, version_number, relative_path, original_name,
                extension, sheet_name, sha256, size_bytes, schema_json,
                uploaded_by
            ) VALUES (?, 1,
                      'apps/sample/datasets/1/000001/dataset.csv',
                      'positions.csv', '.csv', NULL, ?, ?,
                      '{"columns":[],"sheet_name":null}', ?)
            """,
            (
                concept.lastrowid,
                _DATASET_HASH,
                len(_DATASET_BYTES),
                owner.id,
            ),
        )
        connection.execute(
            "UPDATE dataset_concepts SET current_version = 1 WHERE id = ?",
            (concept.lastrowid,),
        )
        connection.execute(
            """
            INSERT INTO user_attachments(
                app_user_id, upload_name, relative_path, content_type,
                sha256, size_bytes, uploaded_by
            ) VALUES (?, 'evidence.txt',
                      'attachments/apps/sample/users/1/evidence.txt',
                      'text/plain', ?, ?, ?)
            """,
            (
                app_user.lastrowid,
                _ATTACHMENT_HASH,
                len(_ATTACHMENT_BYTES),
                owner.id,
            ),
        )
        connection.execute(
            """
            INSERT INTO runtime_processes(
                app_id, version_id, pid, create_time, executable,
                command_fingerprint, port, observed_state
            ) VALUES (?, ?, NULL, NULL, '', '', 8601, 'running')
            """,
            (app.id, version.lastrowid),
        )
        connection.execute(
            """
            UPDATE apps SET current_version = 1, desired_state = 'running',
                observed_state = 'running', allocated_port = 8601
            WHERE id = ?
            """,
            (app.id,),
        )
        Database.touch_state(connection)

    version_dir = config.paths.apps_dir / "sample" / "versions" / "000001"
    (version_dir / "source" / "runtime").mkdir(parents=True)
    (version_dir / "source" / "app.py").write_text("print('original')\n")
    (version_dir / "source" / "runtime" / "kept.py").write_text("kept\n")
    (version_dir / "manifest.json").write_text('{"entrypoint":"app.py"}\n')
    (version_dir / "uploaded_bundle.md").write_text("bundle\n")
    runtime = config.paths.apps_dir / "sample" / "runtime" / "versions" / "1"
    runtime.mkdir(parents=True)
    (runtime / "large-environment.bin").write_bytes(b"excluded")
    dataset = (
        config.paths.apps_dir / "sample" / "datasets" / "1" / "000001" / "dataset.csv"
    )
    dataset.parent.mkdir(parents=True)
    dataset.write_bytes(_DATASET_BYTES)
    attachment = (
        config.paths.attachments_dir
        / "apps"
        / "sample"
        / "users"
        / "1"
        / "evidence.txt"
    )
    attachment.parent.mkdir(parents=True)
    attachment.write_bytes(_ATTACHMENT_BYTES)
    (config.paths.uploads_dir / "retained.bin").write_bytes(b"upload")
    (config.paths.logs_dir / "runtime.log").write_text("excluded log\n")
    return database, config, app.id


def test_backup_is_complete_portable_verified_and_corruption_rejected(
    tmp_path: Path,
) -> None:
    database, config, _app_id = representative_state(tmp_path)
    service = BackupService(database, config)
    info = service.create(name="baseline")
    assert info.valid
    assert service.verify("baseline") == info
    assert not (info.path / "state/apps/sample/runtime").exists()
    assert (
        info.path / "state/apps/sample/versions/000001/source/runtime/kept.py"
    ).is_file()
    assert not (info.path / "state/logs").exists()
    manifest = json.loads((info.path / "manifest.json").read_text())
    assert manifest["external_prerequisites"] == [str(tmp_path / "private" / "uv.toml")]
    portable = json.loads((info.path / "state/config.json").read_text())
    assert portable["paths"] == {"data_dir": "."}

    target = info.path / "state/apps/sample/versions/000001/source/app.py"
    target.write_text("corrupt\n")
    with pytest.raises(BackupError, match="checksum"):
        service.verify("baseline")
    incomplete = config.paths.backups_dir / ".incomplete-test"
    incomplete.mkdir()
    assert all(item.name != incomplete.name for item in service.list())


def test_recovery_drill_restores_database_files_and_desired_state(
    tmp_path: Path,
) -> None:
    database, source_config, app_id = representative_state(tmp_path)
    source_backup = BackupService(database, source_config).create(name="baseline")
    shutil.rmtree(source_config.paths.apps_dir)
    shutil.rmtree(source_config.paths.attachments_dir)

    target_config = load_config(
        environ={"WALOADER_DATA_DIR": str(tmp_path / "recovered elsewhere")}
    )
    ensure_owned_directories(target_config.paths)
    target_database = Database(target_config.paths.database_path)
    target_database.migrate()
    shutil.copytree(
        source_backup.path,
        target_config.paths.backups_dir / "baseline",
    )
    target_backups = BackupService(target_database, target_config)
    restore = RestoreService(target_database, target_config)
    preview = restore.plan("baseline")
    assert preview.external_prerequisites == (str(tmp_path / "private" / "uv.toml"),)
    plan = restore.apply(
        "baseline",
        confirmed=True,
    )
    assert plan.backup.name == "baseline"
    with target_database.connect() as connection:
        username = connection.execute(
            "SELECT username FROM users WHERE email = 'owner@example.test'"
        ).fetchone()[0]
        app = connection.execute(
            "SELECT desired_state, observed_state FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()
        runtime = connection.execute(
            "SELECT pid, observed_state FROM runtime_processes WHERE app_id = ?",
            (app_id,),
        ).fetchone()
        version_hash = connection.execute(
            "SELECT bundle_sha256 FROM app_versions WHERE app_id = ?",
            (app_id,),
        ).fetchone()[0]
        concept_version = connection.execute(
            "SELECT current_version FROM dataset_concepts WHERE app_id = ?",
            (app_id,),
        ).fetchone()[0]
        attachment_hash = connection.execute(
            "SELECT sha256 FROM user_attachments"
        ).fetchone()[0]
    assert username == "owner"
    assert tuple(app) == ("running", "stopped")
    assert tuple(runtime) == (None, "stopped")
    assert version_hash == "hash"
    assert concept_version == 1
    assert attachment_hash == _ATTACHMENT_HASH
    source = target_config.paths.apps_dir / "sample/versions/000001/source/app.py"
    attachment = (
        target_config.paths.attachments_dir / "apps/sample/users/1/evidence.txt"
    )
    assert source.read_text() == "print('original')\n"
    assert attachment.read_bytes() == _ATTACHMENT_BYTES
    dataset = target_config.paths.apps_dir / "sample/datasets/1/000001/dataset.csv"
    assert dataset.read_bytes() == _DATASET_BYTES
    assert len([item for item in target_backups.list() if item.valid]) == 2


def test_failed_restore_switch_rolls_back_existing_installation(tmp_path: Path) -> None:
    database, config, _app_id = representative_state(tmp_path)
    BackupService(database, config).create(name="baseline")
    with database.transaction(immediate=True) as connection:
        connection.execute(
            "UPDATE users SET username = 'keep-me' WHERE username = 'owner'"
        )
        Database.touch_state(connection)
    current_file = config.paths.apps_dir / "sample/versions/000001/source/app.py"
    current_file.write_text("keep current\n")

    def fail_after_database(item: str) -> None:
        if item == "waloader.db":
            raise RuntimeError("injected switch failure")

    with pytest.raises(RuntimeError, match="injected"):
        RestoreService(
            database,
            config,
            after_switch=fail_after_database,
        ).apply("baseline", confirmed=True)
    with database.connect() as connection:
        username = connection.execute(
            "SELECT username FROM users WHERE email = 'owner@example.test'"
        ).fetchone()[0]
    assert username == "keep-me"
    assert current_file.read_text() == "keep current\n"


def test_changed_generation_and_retention_keep_newest_valid_backup(
    tmp_path: Path,
) -> None:
    database, base, _app_id = representative_state(tmp_path)
    config = replace(base, retention=replace(base.retention, backup_days=1))
    service = BackupService(database, config)
    first = service.create(name="first")
    assert service.create_if_changed() is None
    SettingsRepository(database).set("test", True, actor_id=None)
    second = service.create(name="second")
    deleted = service.apply_retention(
        now=datetime.now(UTC) + timedelta(days=2),
    )
    assert deleted == (first.name,)
    assert second.path.is_dir()


def test_backup_safety_rejections_and_restore_stop_preconditions(
    tmp_path: Path,
) -> None:
    database, config, app_id = representative_state(tmp_path)
    service = BackupService(database, config)
    baseline = service.create(name="baseline")
    with pytest.raises(BackupError, match="already exists"):
        service.create(name="baseline")
    with pytest.raises(BackupError, match="name is unsafe"):
        service.create(name=".hidden")
    with pytest.raises(BackupError, match="confirmation"):
        RestoreService(database, config).apply("baseline", confirmed=False)

    link = config.paths.apps_dir / "sample" / "unsafe-link"
    link.symlink_to(config.paths.logs_dir, target_is_directory=True)
    with pytest.raises(BackupError, match="symlink"):
        service.create(name="symlinked")
    link.unlink()

    future = datetime.now(UTC) + timedelta(hours=1)
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            INSERT INTO controller_leases(name, owner_id, heartbeat_at, expires_at)
            VALUES ('controller', 'live', ?, ?)
            """,
            (datetime.now(UTC).isoformat(), future.isoformat()),
        )
    with pytest.raises(BackupError, match="controller"):
        RestoreService(database, config).apply("baseline", confirmed=True)
    with database.transaction(immediate=True) as connection:
        connection.execute("DELETE FROM controller_leases")
        connection.execute(
            "UPDATE runtime_processes SET pid = 123 WHERE app_id = ?",
            (app_id,),
        )
    with pytest.raises(BackupError, match="child apps"):
        RestoreService(database, config).apply("baseline", confirmed=True)

    manifest = json.loads((baseline.path / "manifest.json").read_text())
    manifest["schema_migrations"].append("999_future.sql")
    manifest["manifest_sha256"] = _manifest_hash(manifest)
    (baseline.path / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    )
    with pytest.raises(BackupError, match="newer"):
        RestoreService(database, config).plan("baseline")
