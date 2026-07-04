from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from tests.test_backups import representative_state
from waloader.domain import ArchiveScope, ArchiveSelection
from waloader.services.archive_records import ArchiveRecordError, read_records
from waloader.services.backups import (
    BACKUP_FORMAT_VERSION,
    BackupError,
    BackupService,
    _manifest_hash,
)


def _records(tmp_path: Path) -> tuple[dict[str, object], dict[str, object]]:
    database, config, _app_id = representative_state(tmp_path)
    backups = BackupService(database, config)
    platform = backups.create(
        name="platform-validation",
        selection=ArchiveSelection(ArchiveScope.PLATFORM),
    )
    apps = backups.create(
        name="app-validation",
        selection=ArchiveSelection(ArchiveScope.APPS, ("sample",)),
    )
    return (
        json.loads((platform.path / "state/records.json").read_text()),
        json.loads((apps.path / "state/records.json").read_text()),
    )


def _write(path: Path, value: object) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def test_record_reader_rejects_malformed_root_and_contract(
    tmp_path: Path,
) -> None:
    platform, _apps = _records(tmp_path / "source")
    path = tmp_path / "records.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ArchiveRecordError, match="cannot be read"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=100)

    _write(path, [])
    with pytest.raises(ArchiveRecordError, match="root"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=100)

    missing = copy.deepcopy(platform)
    missing.pop("scope")
    _write(path, missing)
    with pytest.raises(ArchiveRecordError, match="unknown or missing fields"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=100)

    unsupported = copy.deepcopy(platform)
    unsupported["record_format_version"] = 99
    _write(path, unsupported)
    with pytest.raises(ArchiveRecordError, match="unsupported"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=100)

    wrong_scope = copy.deepcopy(platform)
    wrong_scope["scope"] = "apps"
    _write(path, wrong_scope)
    with pytest.raises(ArchiveRecordError, match="scope"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=100)


def test_record_reader_rejects_table_row_and_scope_leakage(tmp_path: Path) -> None:
    platform, apps = _records(tmp_path / "source")
    path = tmp_path / "records.json"

    invalid_tables = copy.deepcopy(platform)
    invalid_tables["platform"]["unexpected"] = []
    _write(path, invalid_tables)
    with pytest.raises(ArchiveRecordError, match="unknown or missing tables"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=100)

    invalid_array = copy.deepcopy(platform)
    invalid_array["platform"]["users"] = {}
    _write(path, invalid_array)
    with pytest.raises(ArchiveRecordError, match="must be an array"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=100)

    invalid_row = copy.deepcopy(platform)
    invalid_row["platform"]["users"][0].pop("email")
    _write(path, invalid_row)
    with pytest.raises(ArchiveRecordError, match="unknown or missing fields"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=100)

    nested = copy.deepcopy(platform)
    nested["platform"]["users"][0]["email"] = {"nested": True}
    _write(path, nested)
    with pytest.raises(ArchiveRecordError, match="nested value"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=100)

    leaked_apps = copy.deepcopy(platform)
    leaked_apps["apps"] = apps["apps"]
    _write(path, leaked_apps)
    with pytest.raises(ArchiveRecordError, match="platform archive contains app"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=100)

    _write(path, platform)
    with pytest.raises(ArchiveRecordError, match="logical-record limit"):
        read_records(path, expected_scope=ArchiveScope.PLATFORM, max_rows=0)


def test_v2_manifest_metadata_contract_is_strict(tmp_path: Path) -> None:
    database, config, _app_id = representative_state(tmp_path)
    backups = BackupService(database, config)
    archive = backups.create(name="metadata-contract")
    base = json.loads((archive.path / "manifest.json").read_text())

    cases: list[tuple[dict[str, object], str]] = []
    bad_id = copy.deepcopy(base)
    bad_id["archive_id"] = "not-a-uuid"
    cases.append((bad_id, "identifier"))
    bad_purpose = copy.deepcopy(base)
    bad_purpose["purpose"] = "unknown"
    cases.append((bad_purpose, "purpose or scope"))
    bad_data = copy.deepcopy(base)
    bad_data["includes_app_data"] = False
    cases.append((bad_data, "contradicts"))
    bad_apps = copy.deepcopy(base)
    bad_apps["selected_apps"] = "sample"
    cases.append((bad_apps, "selected-app declaration"))
    bad_descriptor = copy.deepcopy(base)
    bad_descriptor["selected_apps"][0]["source_id"] = 0
    cases.append((bad_descriptor, "invalid values"))
    blank_owner = copy.deepcopy(base)
    blank_owner["selected_apps"][0]["owner_username"] = ""
    cases.append((blank_owner, "invalid values"))
    duplicates = copy.deepcopy(base)
    duplicates["selected_apps"].append(copy.deepcopy(duplicates["selected_apps"][0]))
    cases.append((duplicates, "not unique"))
    bad_protection = copy.deepcopy(base)
    bad_protection["protected_until"] = "not-a-time"
    cases.append((bad_protection, "protection timestamp"))
    bad_factory = copy.deepcopy(base)
    bad_factory["purpose"] = "factory-reset"
    bad_factory["scope"] = "platform"
    bad_factory["includes_app_data"] = False
    bad_factory["selected_apps"] = []
    cases.append((bad_factory, "must use full"))
    bad_included = copy.deepcopy(base)
    bad_included["included"] = ["sqlite"]
    cases.append((bad_included, "included-category"))
    bad_excluded = copy.deepcopy(base)
    bad_excluded["excluded"] = []
    cases.append((bad_excluded, "excluded-category"))
    bad_prerequisites = copy.deepcopy(base)
    bad_prerequisites["external_prerequisites"] = [
        "https://operator:secret@example.test/uv.toml"
    ]
    cases.append((bad_prerequisites, "URL credentials"))
    bad_migrations = copy.deepcopy(base)
    bad_migrations["schema_migrations"] = ["001_initial.sql", "001_initial.sql"]
    cases.append((bad_migrations, "not unique"))
    bad_created = copy.deepcopy(base)
    bad_created["created_at"] = "not-a-time"
    cases.append((bad_created, "creation timestamp"))
    bad_generation = copy.deepcopy(base)
    bad_generation["state_generation"] = -1
    cases.append((bad_generation, "state generation"))
    bad_platform = copy.deepcopy(base)
    bad_platform["platform"] = ""
    cases.append((bad_platform, "platform declaration"))

    for manifest, message in cases:
        with pytest.raises(BackupError, match=message):
            backups._verified_metadata(manifest, BACKUP_FORMAT_VERSION)


def test_full_archive_rejects_unsafe_structured_database_paths(
    tmp_path: Path,
) -> None:
    database, config, _app_id = representative_state(tmp_path)
    backups = BackupService(database, config)
    archive = backups.create(name="unsafe-full-record")
    snapshot_path = archive.path / "state/waloader.db"
    snapshot = sqlite3.connect(snapshot_path)
    try:
        snapshot.execute("UPDATE app_versions SET source_relative_path = '../outside'")
        snapshot.commit()
    finally:
        snapshot.close()
    manifest_path = archive.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload = snapshot_path.read_bytes()
    manifest["files"]["state/waloader.db"] = {
        "size_bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    manifest["size_bytes"] = sum(
        item["size_bytes"] for item in manifest["files"].values()
    )
    manifest["manifest_sha256"] = _manifest_hash(manifest)
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(BackupError, match="unsafe backup version source"):
        backups.verify(archive.name)
