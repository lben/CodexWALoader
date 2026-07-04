"""Verified directory backups and staged, rollback-safe restore."""

from __future__ import annotations

import builtins
import hashlib
import json
import platform
import re
import shutil
import sqlite3
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import cast
from urllib.parse import urlsplit

from waloader import __version__
from waloader.config import AppConfig
from waloader.db import Database
from waloader.domain import (
    ArchiveConflict,
    ArchiveImportMode,
    ArchiveImportPlan,
    ArchivePurpose,
    ArchiveScope,
    ArchiveSelection,
)
from waloader.paths import (
    PathSafetyError,
    normalize_relative_path,
    portable_collision_key,
)
from waloader.services.archive_imports import (
    ArchiveImportError,
    PrepareImportedApp,
    SelectiveArchiveImporter,
)
from waloader.services.archive_records import (
    ArchiveRecordError,
    export_records,
    read_records,
    record_block,
    write_records,
)
from waloader.services.bundles import BundleFile, ParsedBundle
from waloader.services.dependencies import (
    DependencyPolicyError,
    validate_dependencies,
)
from waloader.services.ports import PortAllocator
from waloader.services.slugs import SlugError, generate_slug

LEGACY_BACKUP_FORMAT_VERSION = 1
BACKUP_FORMAT_VERSION = 2
_STATE_DIRECTORIES = ("apps", "attachments", "uploads", "deleted-apps")


class BackupError(RuntimeError):
    """Raised when backup or restore validation cannot be satisfied."""


@dataclass(frozen=True, slots=True)
class BackupInfo:
    name: str
    path: Path
    created_at: str
    state_generation: int
    size_bytes: int
    valid: bool
    error: str = ""
    archive_id: str = ""
    format_version: int = LEGACY_BACKUP_FORMAT_VERSION
    purpose: ArchivePurpose = ArchivePurpose.MANUAL
    scope: ArchiveScope = ArchiveScope.FULL
    selected_apps: tuple[str, ...] = ()
    includes_app_data: bool = True
    protected_until: str | None = None


@dataclass(frozen=True, slots=True)
class RestorePlan:
    backup: BackupInfo
    target_data_dir: Path
    safety_backup_required: bool
    external_prerequisites: tuple[str, ...]
    replaced_items: tuple[str, ...]
    import_plan: ArchiveImportPlan | None = None


class BackupService:
    def __init__(self, database: Database, config: AppConfig) -> None:
        self.database = database
        self.config = config

    def create(
        self,
        *,
        name: str | None = None,
        selection: ArchiveSelection | None = None,
        purpose: ArchivePurpose = ArchivePurpose.MANUAL,
        protected_until: datetime | None = None,
    ) -> BackupInfo:
        """Create and verify one scoped archive before atomic publication."""
        selected = selection or ArchiveSelection(ArchiveScope.FULL)
        now = datetime.now(UTC)
        archive_id = str(uuid.uuid4())
        backup_name = ""
        destination: Path | None = None
        staging = self.config.paths.backups_dir / f".incomplete-{uuid.uuid4().hex}"
        staging.mkdir(parents=True, exist_ok=False)
        try:
            with self.database.maintenance():
                generation = self._generation()
                backup_name = _backup_name(
                    name,
                    now,
                    generation,
                    scope=selected.scope,
                )
                destination = self.config.paths.backups_dir / backup_name
                if destination.exists():
                    raise BackupError(f"backup already exists: {backup_name}")
                state = staging / "state"
                state.mkdir()
                _write_json(state / "config.json", self._portable_config())
                with self.database.connect() as connection:
                    app_rows = self._selected_app_rows(connection, selected)
                    descriptors = self._app_descriptors(connection, app_rows)
                    if selected.scope is ArchiveScope.FULL:
                        self._backup_database(state / "waloader.db")
                        self._scrub_full_database(state / "waloader.db")
                        self._copy_state(state)
                        migrations = self._schema_migrations(state / "waloader.db")
                    else:
                        records = export_records(
                            connection,
                            selected,
                            tuple(int(row["id"]) for row in app_rows),
                        )
                        write_records(state / "records.json", records)
                        self._copy_selective_state(
                            state,
                            app_rows,
                            include_data=selected.includes_app_data,
                        )
                        migrations = self.database.migration_status().applied
                files = _file_manifest(staging)
                self._require_archive_limits(files)
                external = self._external_prerequisites()
                manifest: dict[str, object] = {
                    "backup_format_version": BACKUP_FORMAT_VERSION,
                    "archive_id": archive_id,
                    "backup_name": backup_name,
                    "purpose": purpose.value,
                    "scope": selected.scope.value,
                    "selected_apps": descriptors,
                    "includes_app_data": selected.includes_app_data,
                    "protected_until": (
                        _time(protected_until) if protected_until is not None else None
                    ),
                    "created_at": _time(now),
                    "state_generation": generation,
                    "waloader_version": __version__,
                    "schema_migrations": list(migrations),
                    "platform": platform.platform(),
                    "python_version": platform.python_version(),
                    "included": self._included_categories(selected),
                    "excluded": self._excluded_categories(selected),
                    "external_prerequisites": list(external),
                    "files": files,
                    "size_bytes": sum(
                        _integer(value["size_bytes"], "file size")
                        for value in files.values()
                    ),
                }
                manifest["manifest_sha256"] = _manifest_hash(manifest)
                _write_json(staging / "manifest.json", manifest)
                self.verify_path(staging, expected_name=backup_name)
                staging.replace(destination)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        assert destination is not None
        info = self.verify(backup_name)
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO backups(
                    backup_name, state_generation, status, manifest_sha256,
                    relative_path, size_bytes, verified_at, archive_id,
                    format_version, purpose, scope, selected_apps_json,
                    includes_app_data, protected_until
                ) VALUES (?, ?, 'valid', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(backup_name) DO UPDATE SET
                    status = 'valid',
                    manifest_sha256 = excluded.manifest_sha256,
                    size_bytes = excluded.size_bytes,
                    verified_at = excluded.verified_at,
                    archive_id = excluded.archive_id,
                    format_version = excluded.format_version,
                    purpose = excluded.purpose,
                    scope = excluded.scope,
                    selected_apps_json = excluded.selected_apps_json,
                    includes_app_data = excluded.includes_app_data,
                    protected_until = excluded.protected_until
                """,
                (
                    info.name,
                    info.state_generation,
                    _read_manifest(destination)["manifest_sha256"],
                    f"backups/{info.name}",
                    info.size_bytes,
                    _time(datetime.now(UTC)),
                    info.archive_id,
                    info.format_version,
                    info.purpose.value,
                    info.scope.value,
                    json.dumps(list(info.selected_apps), separators=(",", ":")),
                    info.includes_app_data,
                    info.protected_until,
                ),
            )
        return info

    def create_if_changed(self) -> BackupInfo | None:
        valid = [item for item in self.list() if item.valid]
        current_generation = self._generation()
        if valid and valid[0].state_generation == current_generation:
            return None
        return self.create()

    def list(self) -> tuple[BackupInfo, ...]:
        result: list[BackupInfo] = []
        for path in self.config.paths.backups_dir.iterdir():
            if not path.is_dir() or path.name.startswith("."):
                continue
            try:
                result.append(self.verify(path.name))
            except BackupError as exc:
                result.append(BackupInfo(path.name, path, "", -1, 0, False, str(exc)))
        return tuple(
            sorted(result, key=lambda item: (item.created_at, item.name), reverse=True)
        )

    def verify(self, name: str) -> BackupInfo:
        path = self.config.paths.backups_dir / _safe_backup_component(name)
        return self.verify_path(path, expected_name=name)

    def verify_path(
        self,
        path: Path,
        *,
        expected_name: str | None = None,
    ) -> BackupInfo:
        if not path.is_dir() or path.is_symlink():
            raise BackupError("backup directory is missing or unsafe")
        manifest = _read_manifest(path)
        format_version = _integer(
            manifest.get("backup_format_version"),
            "format version",
        )
        if format_version not in {
            LEGACY_BACKUP_FORMAT_VERSION,
            BACKUP_FORMAT_VERSION,
        }:
            raise BackupError("unsupported backup format")
        name = str(manifest.get("backup_name", ""))
        if expected_name is not None and name != expected_name:
            raise BackupError("backup name does not match its manifest")
        claimed = str(manifest.get("manifest_sha256", ""))
        if claimed != _manifest_hash(manifest):
            raise BackupError("backup manifest checksum is invalid")
        raw_files = manifest.get("files")
        if not isinstance(raw_files, dict):
            raise BackupError("backup file manifest is invalid")
        declared: set[str] = set()
        collision_keys: set[str] = set()
        total = 0
        for item in path.rglob("*"):
            if item.is_symlink():
                raise BackupError("backup contains a symlink")
            if not item.is_file() and not item.is_dir():
                raise BackupError("backup contains a special filesystem entry")
        for relative, metadata in raw_files.items():
            if not isinstance(relative, str) or not isinstance(metadata, dict):
                raise BackupError("backup file entry is invalid")
            _validate_backup_relative(relative)
            collision = portable_collision_key(relative)
            if collision in collision_keys:
                raise BackupError("backup contains a portable path collision")
            collision_keys.add(collision)
            file_path = path.joinpath(*PurePosixPath(relative).parts)
            if not file_path.is_file() or file_path.is_symlink():
                raise BackupError(f"backup file is missing or unsafe: {relative}")
            size = file_path.stat().st_size
            digest = _sha256(file_path)
            declared_size = _integer(metadata.get("size_bytes"), "file size")
            declared_hash = metadata.get("sha256")
            if (
                not isinstance(declared_hash, str)
                or not re.fullmatch(r"[0-9a-f]{64}", declared_hash)
                or size != declared_size
                or digest != declared_hash
            ):
                raise BackupError(f"backup file checksum failed: {relative}")
            declared.add(relative)
            total += size
            if len(declared) > self.config.archives.max_files:
                raise BackupError("backup exceeds configured file-count limit")
            if total > self.config.archives.max_archive_mb * 1024 * 1024:
                raise BackupError("backup exceeds configured aggregate size limit")
        actual = {
            item.relative_to(path).as_posix()
            for item in path.rglob("*")
            if item.is_file() and item != path / "manifest.json"
        }
        if actual != declared:
            raise BackupError("backup contains undeclared or missing files")
        metadata = self._verified_metadata(manifest, format_version)
        if metadata["scope"] is ArchiveScope.FULL:
            database_path = path / "state" / "waloader.db"
            if _integrity(database_path) != "ok":
                raise BackupError("backup database integrity check failed")
            self._verify_full_payload(
                path,
                database_path,
                selected_apps=cast(tuple[str, ...], metadata["selected_apps"]),
            )
        else:
            records_path = path / "state" / "records.json"
            try:
                records = read_records(
                    records_path,
                    expected_scope=cast(ArchiveScope, metadata["scope"]),
                    max_rows=self.config.archives.max_record_rows,
                )
            except ArchiveRecordError as exc:
                raise BackupError(str(exc)) from exc
            self._verify_selective_payload(
                path,
                records,
                scope=cast(ArchiveScope, metadata["scope"]),
                selected_apps=cast(tuple[str, ...], metadata["selected_apps"]),
                declared=declared,
            )
            if metadata["scope"] in {
                ArchiveScope.APPS,
                ArchiveScope.APPS_WITH_DATA,
            }:
                for slug in cast(tuple[str, ...], metadata["selected_apps"]):
                    app_root = path / "state" / "apps" / slug
                    if not app_root.is_dir() or app_root.is_symlink():
                        raise BackupError(
                            f"backup app files are missing or unsafe: {slug}"
                        )
        if _integer(manifest.get("size_bytes"), "aggregate size") != total:
            raise BackupError("backup aggregate size is invalid")
        return BackupInfo(
            name=name,
            path=path,
            created_at=str(manifest.get("created_at", "")),
            state_generation=_integer(
                manifest.get("state_generation"),
                "state generation",
            ),
            size_bytes=total,
            valid=True,
            archive_id=cast(str, metadata["archive_id"]),
            format_version=format_version,
            purpose=cast(ArchivePurpose, metadata["purpose"]),
            scope=cast(ArchiveScope, metadata["scope"]),
            selected_apps=cast(tuple[str, ...], metadata["selected_apps"]),
            includes_app_data=cast(bool, metadata["includes_app_data"]),
            protected_until=cast(str | None, metadata["protected_until"]),
        )

    def _verify_selective_payload(
        self,
        path: Path,
        records: Mapping[str, object],
        *,
        scope: ArchiveScope,
        selected_apps: tuple[str, ...],
        declared: set[str],
    ) -> None:
        always = {"state/config.json", "state/records.json"}
        if scope is ArchiveScope.PLATFORM:
            if declared != always:
                raise BackupError("platform backup contains non-platform files")
            return
        selected = {slug.casefold() for slug in selected_apps}
        for relative in declared - always:
            parts = PurePosixPath(relative).parts
            allowed = False
            if (
                len(parts) >= 4
                and parts[:2] == ("state", "apps")
                and parts[2].casefold() in selected
            ):
                allowed = not (scope is ArchiveScope.APPS and parts[3] == "datasets")
            elif scope is ArchiveScope.APPS_WITH_DATA and (
                len(parts) >= 5
                and parts[0] == "state"
                and parts[1] in {"attachments", "uploads"}
                and parts[2] == "apps"
                and parts[3].casefold() in selected
            ):
                allowed = True
            if not allowed:
                raise BackupError("selective backup contains an excluded file")
        block = record_block(records, "apps")
        apps = {int(cast(int, row["id"])): str(row["slug"]) for row in block["apps"]}
        if {slug.casefold() for slug in apps.values()} != selected:
            raise BackupError("selected-app records do not match the manifest")
        for row in block["app_versions"]:
            app_id = _integer(row["app_id"], "version app id")
            slug = apps.get(app_id)
            if slug is None:
                raise BackupError("archive version references an unselected app")
            source_path = _archive_record_path(
                row["source_relative_path"],
                "version source",
            )
            if source_path.parts[:2] != ("apps", slug):
                raise BackupError("archive version path does not match its app")
            source = path / "state" / Path(*source_path.parts)
            if not source.is_dir() or source.is_symlink():
                raise BackupError("archive version source directory is missing")
        concepts = {
            _integer(row["id"], "concept id"): _integer(
                row["app_id"],
                "concept app id",
            )
            for row in block["dataset_concepts"]
        }
        for row in block["dataset_versions"]:
            concept_id = _integer(row["concept_id"], "dataset concept id")
            dataset_app_id = concepts.get(concept_id)
            if dataset_app_id is None or dataset_app_id not in apps:
                raise BackupError("archive dataset references an unknown concept")
            dataset_path = _archive_record_path(
                row["relative_path"],
                "dataset path",
            )
            if dataset_path.parts[:2] != ("apps", apps[dataset_app_id]):
                raise BackupError("archive dataset path does not match its app")
            self._verify_record_file(
                path / "state" / Path(*dataset_path.parts),
                row,
            )
        users = {
            _integer(row["id"], "app-user id"): _integer(
                row["app_id"],
                "app-user app id",
            )
            for row in block["app_users"]
        }
        for row in block["user_attachments"]:
            user_id = _integer(row["app_user_id"], "attachment app-user id")
            attachment_app_id = users.get(user_id)
            if attachment_app_id is None or attachment_app_id not in apps:
                raise BackupError("archive attachment references an unknown app user")
            attachment_path = _archive_record_path(
                row["relative_path"],
                "attachment path",
            )
            expected = (
                "attachments",
                "apps",
                apps[attachment_app_id],
                "users",
                str(user_id),
            )
            if attachment_path.parts[:5] != expected:
                raise BackupError("archive attachment path does not match its app user")
            self._verify_record_file(
                path / "state" / Path(*attachment_path.parts),
                row,
            )

    def _verify_full_payload(
        self,
        archive_path: Path,
        database_path: Path,
        *,
        selected_apps: tuple[str, ...],
    ) -> None:
        uri = f"{database_path.resolve(strict=False).as_uri()}?mode=ro&immutable=1"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        try:
            apps = {
                int(row["id"]): (str(row["slug"]), row["deleted_at"] is not None)
                for row in connection.execute("SELECT id, slug, deleted_at FROM apps")
            }
            if selected_apps and {
                slug.casefold() for slug, _deleted in apps.values()
            } != {slug.casefold() for slug in selected_apps}:
                raise BackupError(
                    "full backup selected-app manifest does not match its database"
                )
            for row in connection.execute(
                """
                SELECT av.source_relative_path, av.app_id
                FROM app_versions AS av
                """
            ):
                app_id = _integer(row["app_id"], "version app id")
                if app_id not in apps:
                    raise BackupError("backup version references an unknown app")
                slug, deleted = apps[app_id]
                relative = _archive_record_path(
                    row["source_relative_path"],
                    "version source",
                )
                if relative.parts[:2] != ("apps", slug):
                    raise BackupError("backup version path does not match its app")
                source = _full_app_path(
                    archive_path,
                    relative,
                    app_id=app_id,
                    slug=slug,
                    deleted=deleted,
                )
                if not source.is_dir() or source.is_symlink():
                    raise BackupError("backup version source directory is missing")
            concepts = {
                int(row["id"]): int(row["app_id"])
                for row in connection.execute("SELECT id, app_id FROM dataset_concepts")
            }
            for row in connection.execute(
                """
                SELECT concept_id, relative_path, sha256, size_bytes
                FROM dataset_versions
                """
            ):
                concept_id = _integer(row["concept_id"], "dataset concept id")
                dataset_app_id = concepts.get(concept_id)
                if dataset_app_id is None or dataset_app_id not in apps:
                    raise BackupError("backup dataset references an unknown app")
                slug, deleted = apps[dataset_app_id]
                relative = _archive_record_path(
                    row["relative_path"],
                    "dataset path",
                )
                if relative.parts[:2] != ("apps", slug):
                    raise BackupError("backup dataset path does not match its app")
                self._verify_record_file(
                    _full_app_path(
                        archive_path,
                        relative,
                        app_id=dataset_app_id,
                        slug=slug,
                        deleted=deleted,
                    ),
                    dict(row),
                )
            app_users = {
                int(row["id"]): int(row["app_id"])
                for row in connection.execute("SELECT id, app_id FROM app_users")
            }
            for row in connection.execute(
                """
                SELECT app_user_id, relative_path, sha256, size_bytes
                FROM user_attachments
                """
            ):
                user_id = _integer(row["app_user_id"], "attachment app-user id")
                attachment_app_id = app_users.get(user_id)
                if attachment_app_id is None or attachment_app_id not in apps:
                    raise BackupError("backup attachment references an unknown app")
                slug, _deleted = apps[attachment_app_id]
                relative = _archive_record_path(
                    row["relative_path"],
                    "attachment path",
                )
                if relative.parts[:5] != (
                    "attachments",
                    "apps",
                    slug,
                    "users",
                    str(user_id),
                ):
                    raise BackupError(
                        "backup attachment path does not match its app user"
                    )
                self._verify_record_file(
                    archive_path / "state" / Path(*relative.parts),
                    dict(row),
                )
            for row in connection.execute("SELECT relative_path FROM backups"):
                relative = _archive_record_path(
                    row["relative_path"],
                    "recorded backup path",
                )
                if not relative.parts or relative.parts[0] != "backups":
                    raise BackupError("recorded backup path is outside backups")
        except sqlite3.Error as exc:
            raise BackupError(f"backup database records are invalid: {exc}") from exc
        finally:
            connection.close()

    @staticmethod
    def _verify_record_file(
        path: Path,
        row: Mapping[str, object],
    ) -> None:
        if not path.is_file() or path.is_symlink():
            raise BackupError("archive referenced file is missing")
        expected_size = _integer(row.get("size_bytes"), "record file size")
        expected_hash = row.get("sha256")
        if (
            not isinstance(expected_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_hash) is None
            or path.stat().st_size != expected_size
            or _sha256(path) != expected_hash
        ):
            raise BackupError("archive referenced file metadata is invalid")

    def apply_retention(self, *, now: datetime | None = None) -> tuple[str, ...]:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        valid = [item for item in self.list() if item.valid]
        if not valid:
            return ()
        newest = valid[0].name
        deleted: list[str] = []
        for item in valid[1:]:
            created = _parse_time(item.created_at)
            protected = (
                _parse_time(item.protected_until)
                if item.protected_until is not None
                else None
            )
            if (
                item.name != newest
                and (protected is None or protected <= current)
                and created is not None
                and (current - created).days >= self.config.retention.backup_days
            ):
                shutil.rmtree(item.path)
                deleted.append(item.name)
        if deleted:
            with self.database.transaction(immediate=True) as connection:
                connection.executemany(
                    "DELETE FROM backups WHERE backup_name = ?",
                    ((name,) for name in deleted),
                )
        return tuple(deleted)

    def _selected_app_rows(
        self,
        connection: sqlite3.Connection,
        selection: ArchiveSelection,
    ) -> tuple[sqlite3.Row, ...]:
        if selection.scope is ArchiveScope.PLATFORM:
            return ()
        if selection.scope is ArchiveScope.FULL or selection.all_apps:
            all_rows = tuple(
                connection.execute(
                    "SELECT * FROM apps ORDER BY slug COLLATE NOCASE"
                ).fetchall()
            )
            if selection.scope is not ArchiveScope.FULL and not all_rows:
                raise BackupError("app archive selects no child apps")
            return all_rows
        selected_rows: builtins.list[sqlite3.Row] = []
        for slug in selection.app_slugs:
            row = connection.execute(
                "SELECT * FROM apps WHERE slug = ? COLLATE NOCASE",
                (slug,),
            ).fetchone()
            if row is None:
                raise BackupError(f"selected app does not exist: {slug}")
            selected_rows.append(row)
        return tuple(selected_rows)

    @staticmethod
    def _app_descriptors(
        connection: sqlite3.Connection,
        app_rows: Sequence[sqlite3.Row],
    ) -> builtins.list[dict[str, object]]:
        result: builtins.list[dict[str, object]] = []
        for row in app_rows:
            owner = connection.execute(
                "SELECT username FROM users WHERE id = ?",
                (row["owner_id"],),
            ).fetchone()
            if owner is None:
                raise BackupError("selected app owner is missing")
            result.append(
                {
                    "source_id": int(row["id"]),
                    "slug": str(row["slug"]),
                    "name": str(row["name"]),
                    "owner_username": str(owner["username"]),
                    "deleted": row["deleted_at"] is not None,
                }
            )
        return result

    def _copy_selective_state(
        self,
        state: Path,
        app_rows: Sequence[sqlite3.Row],
        *,
        include_data: bool,
    ) -> None:
        for row in app_rows:
            app_id = int(row["id"])
            slug = str(row["slug"])
            source = (
                self.config.paths.deleted_apps_dir / f"{app_id}-{slug}"
                if row["deleted_at"] is not None
                else self.config.paths.apps_dir / slug
            )
            destination = state / "apps" / slug
            if source.exists():
                _copy_tree(
                    source,
                    destination,
                    exclude_runtime=True,
                    excluded_top=(() if include_data else ("datasets",)),
                )
            else:
                with self.database.connect() as connection:
                    versions = int(
                        connection.execute(
                            "SELECT COUNT(*) FROM app_versions WHERE app_id = ?",
                            (app_id,),
                        ).fetchone()[0]
                    )
                if versions:
                    raise BackupError(f"selected app files are missing: {slug}")
                destination.mkdir(parents=True)
            if not include_data:
                continue
            attachment_source = self.config.paths.attachments_dir / "apps" / slug
            if attachment_source.exists():
                _copy_tree(
                    attachment_source,
                    state / "attachments" / "apps" / slug,
                )
            upload_source = self.config.paths.uploads_dir / "apps" / slug
            if upload_source.exists():
                _copy_tree(
                    upload_source,
                    state / "uploads" / "apps" / slug,
                )

    @staticmethod
    def _included_categories(
        selection: ArchiveSelection,
    ) -> builtins.list[str]:
        categories = ["nonsecret_config"]
        if selection.scope is ArchiveScope.FULL:
            categories.extend(("sqlite", "platform_admin_state"))
        elif selection.scope is ArchiveScope.PLATFORM:
            categories.extend(("logical_records", "platform_admin_state"))
        else:
            categories.append("logical_records")
        if selection.includes_apps:
            categories.extend(
                (
                    "app_definitions",
                    "app_versions_sources_manifests",
                    "deployment_history",
                    "dataset_concepts",
                )
            )
        if selection.includes_app_data:
            categories.extend(
                (
                    "datasets",
                    "app_users_observations",
                    "user_attachments",
                    "app_scoped_uploads",
                    "notification_history",
                )
            )
        if selection.scope is ArchiveScope.FULL:
            categories.append("deleted_app_archives")
        return categories

    @staticmethod
    def _excluded_categories(
        selection: ArchiveSelection,
    ) -> builtins.list[str]:
        categories = [
            "logs",
            "sessions",
            "process_identities",
            "controller_leases",
            "runtime_commands",
            "runtime_virtual_environments",
            "uv_cache",
            "temporary_files",
            "private_file_contents",
        ]
        if not selection.includes_platform:
            categories.append("platform_admin_state")
        if not selection.includes_apps:
            categories.extend(("app_definitions", "app_data"))
        elif not selection.includes_app_data:
            categories.append("app_data")
        return categories

    def _require_archive_limits(
        self,
        files: Mapping[str, Mapping[str, object]],
    ) -> None:
        if len(files) > self.config.archives.max_files:
            raise BackupError("backup exceeds configured file-count limit")
        size = sum(
            _integer(item.get("size_bytes"), "file size") for item in files.values()
        )
        if size > self.config.archives.max_archive_mb * 1024 * 1024:
            raise BackupError("backup exceeds configured aggregate size limit")

    def _verified_metadata(
        self,
        manifest: Mapping[str, object],
        format_version: int,
    ) -> dict[str, object]:
        if format_version == LEGACY_BACKUP_FORMAT_VERSION:
            return {
                "archive_id": "",
                "purpose": ArchivePurpose.MANUAL,
                "scope": ArchiveScope.FULL,
                "selected_apps": (),
                "includes_app_data": True,
                "protected_until": None,
            }
        archive_id = manifest.get("archive_id")
        try:
            if not isinstance(archive_id, str):
                raise ValueError
            uuid.UUID(archive_id)
        except ValueError as exc:
            raise BackupError("backup archive identifier is invalid") from exc
        try:
            purpose = ArchivePurpose(str(manifest.get("purpose", "")))
            scope = ArchiveScope(str(manifest.get("scope", "")))
        except ValueError as exc:
            raise BackupError("backup purpose or scope is invalid") from exc
        includes_data = manifest.get("includes_app_data")
        if not isinstance(includes_data, bool):
            raise BackupError("backup app-data declaration is invalid")
        expected_data = scope in {ArchiveScope.FULL, ArchiveScope.APPS_WITH_DATA}
        if includes_data is not expected_data:
            raise BackupError("backup app-data declaration contradicts its scope")
        raw_apps = manifest.get("selected_apps")
        if not isinstance(raw_apps, list):
            raise BackupError("backup selected-app declaration is invalid")
        selected_apps: list[str] = []
        selected_ids: set[int] = set()
        for raw in raw_apps:
            if not isinstance(raw, dict) or set(raw) != {
                "source_id",
                "slug",
                "name",
                "owner_username",
                "deleted",
            }:
                raise BackupError("backup selected-app entry is invalid")
            source_id = raw["source_id"]
            slug = raw["slug"]
            if (
                not isinstance(source_id, int)
                or isinstance(source_id, bool)
                or source_id <= 0
                or not isinstance(slug, str)
                or not isinstance(raw["name"], str)
                or not str(raw["name"]).strip()
                or not isinstance(raw["owner_username"], str)
                or not str(raw["owner_username"]).strip()
                or not isinstance(raw["deleted"], bool)
            ):
                raise BackupError("backup selected-app entry has invalid values")
            try:
                if generate_slug(slug) != slug:
                    raise BackupError("backup selected-app slug is not canonical")
            except SlugError as exc:
                raise BackupError("backup selected-app slug is unsafe") from exc
            if source_id in selected_ids:
                raise BackupError("backup selected-app identifiers are not unique")
            selected_ids.add(source_id)
            selected_apps.append(slug)
        if len({slug.casefold() for slug in selected_apps}) != len(selected_apps):
            raise BackupError("backup selected-app slugs are not unique")
        if scope is ArchiveScope.PLATFORM and selected_apps:
            raise BackupError("platform backup selects child apps")
        if scope in {ArchiveScope.APPS, ArchiveScope.APPS_WITH_DATA} and not (
            selected_apps
        ):
            raise BackupError("app backup selects no child apps")
        protected = manifest.get("protected_until")
        if protected is not None and (
            not isinstance(protected, str) or _parse_time(protected) is None
        ):
            raise BackupError("backup protection timestamp is invalid")
        if purpose is ArchivePurpose.FACTORY_RESET and scope is not ArchiveScope.FULL:
            raise BackupError("factory-reset backup must use full scope")
        try:
            selection = (
                ArchiveSelection(scope, tuple(selected_apps))
                if scope in {ArchiveScope.APPS, ArchiveScope.APPS_WITH_DATA}
                else ArchiveSelection(scope)
            )
        except ValueError as exc:
            raise BackupError("backup selection declaration is invalid") from exc
        included = manifest.get("included")
        if included != self._included_categories(selection):
            raise BackupError("backup included-category declaration is invalid")
        excluded = manifest.get("excluded")
        if excluded != self._excluded_categories(selection):
            raise BackupError("backup excluded-category declaration is invalid")
        prerequisites = manifest.get("external_prerequisites")
        if not isinstance(prerequisites, list) or not all(
            isinstance(value, str) and value for value in prerequisites
        ):
            raise BackupError("backup external prerequisites are invalid")
        if len(set(prerequisites)) != len(prerequisites):
            raise BackupError("backup external prerequisites are not unique")
        for prerequisite in prerequisites:
            parsed = urlsplit(prerequisite)
            if parsed.username is not None or parsed.password is not None:
                raise BackupError(
                    "backup external prerequisite contains URL credentials"
                )
        migrations = manifest.get("schema_migrations")
        if not isinstance(migrations, list) or not all(
            isinstance(value, str) and value for value in migrations
        ):
            raise BackupError("backup schema migration list is invalid")
        if len(set(migrations)) != len(migrations):
            raise BackupError("backup schema migration list is not unique")
        for field in ("waloader_version", "platform", "python_version"):
            value = manifest.get(field)
            if not isinstance(value, str) or not value.strip():
                raise BackupError(f"backup {field} declaration is invalid")
        created_at = manifest.get("created_at")
        if not isinstance(created_at, str) or _parse_time(created_at) is None:
            raise BackupError("backup creation timestamp is invalid")
        if _integer(manifest.get("state_generation"), "state generation") < 0:
            raise BackupError("backup state generation is invalid")
        return {
            "archive_id": archive_id,
            "purpose": purpose,
            "scope": scope,
            "selected_apps": tuple(selected_apps),
            "includes_app_data": includes_data,
            "protected_until": protected,
        }

    def _generation(self) -> int:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT value FROM state_meta WHERE key = 'generation'"
            ).fetchone()
        if row is None:
            raise BackupError("state generation is missing")
        return int(row[0])

    def _backup_database(self, destination: Path) -> None:
        with self.database.connect() as source:
            target = sqlite3.connect(destination)
            try:
                source.backup(target)
                result = target.execute("PRAGMA integrity_check").fetchone()
                if result is None or result[0] != "ok":
                    raise BackupError("SQLite backup integrity check failed")
                target.commit()
                target.execute("PRAGMA journal_mode = DELETE")
            finally:
                target.close()

    @staticmethod
    def _scrub_full_database(path: Path) -> None:
        connection = sqlite3.connect(path)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("DELETE FROM sessions")
            connection.execute("DELETE FROM controller_leases")
            connection.execute("DELETE FROM runtime_commands")
            connection.execute("DELETE FROM factory_reset_plans")
            connection.execute("DELETE FROM factory_reset_requests")
            connection.execute(
                """
                UPDATE runtime_processes
                SET pid = NULL, create_time = NULL, executable = '',
                    command_fingerprint = '', port = NULL,
                    observed_state = CASE
                        WHEN observed_state = 'deleted' THEN 'deleted'
                        ELSE 'stopped'
                    END,
                    last_healthy_at = NULL, last_failed_at = NULL,
                    failure_reason = '', health_failure_count = 0,
                    last_health_check_at = NULL
                """
            )
            connection.execute(
                """
                UPDATE apps
                SET observed_state = CASE
                    WHEN deleted_at IS NOT NULL THEN 'deleted'
                    ELSE 'stopped'
                END,
                allocated_port = NULL
                """
            )
            connection.execute("DELETE FROM port_reservations")
            connection.commit()
            result = connection.execute("PRAGMA integrity_check").fetchone()
            if result is None or result[0] != "ok":
                raise BackupError("scrubbed backup database integrity check failed")
            connection.execute("PRAGMA journal_mode = DELETE")
        finally:
            connection.close()

    def _copy_state(self, state: Path) -> None:
        for name in _STATE_DIRECTORIES:
            source = self.config.paths.data_dir / name
            destination = state / name
            if source.exists():
                _copy_tree(
                    source,
                    destination,
                    exclude_runtime=name in {"apps", "deleted-apps"},
                )
            else:
                destination.mkdir(parents=True)

    def _portable_config(self) -> dict[str, object]:
        value = self.config.safe_dict()
        value["paths"] = {"data_dir": "."}
        uv = value.get("uv")
        if isinstance(uv, dict):
            uv["cache_dir"] = "<derived-data-dir>/uv-cache"
        return value

    def _external_prerequisites(self) -> tuple[str, ...]:
        values = (
            self.config.uv.config_file,
            self.config.uv.ssl_cert_file,
            self.config.uv.ssl_cert_dir,
        )
        return tuple(value for value in values if value)

    @staticmethod
    def _schema_migrations(database_path: Path) -> tuple[str, ...]:
        uri = f"{database_path.resolve(strict=False).as_uri()}?mode=ro&immutable=1"
        connection = sqlite3.connect(uri, uri=True)
        try:
            return tuple(
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM schema_migrations ORDER BY name"
                )
            )
        finally:
            connection.close()


class RestoreService:
    def __init__(
        self,
        database: Database,
        config: AppConfig,
        *,
        after_switch: Callable[[str], None] | None = None,
    ) -> None:
        self.database = database
        self.config = config
        self.backups = BackupService(database, config)
        self.selective = SelectiveArchiveImporter(database, config)
        self.after_switch = after_switch

    def plan(
        self,
        name: str,
        *,
        owner_map: Mapping[str, str] | None = None,
        slug_map: Mapping[str, str] | None = None,
        name_map: Mapping[str, str] | None = None,
    ) -> RestorePlan:
        info = self.backups.verify(name)
        manifest = _read_manifest(info.path)
        prerequisites = manifest.get("external_prerequisites")
        if not isinstance(prerequisites, list) or not all(
            isinstance(value, str) for value in prerequisites
        ):
            raise BackupError("backup external prerequisites are invalid")
        migrations = manifest.get("schema_migrations")
        if not isinstance(migrations, list) or not all(
            isinstance(value, str) for value in migrations
        ):
            raise BackupError("backup schema migration list is invalid")
        unsupported = set(migrations) - set(Database.available_migrations())
        if unsupported:
            raise BackupError("backup database schema is newer than this WALoader")
        free = shutil.disk_usage(self.config.paths.data_dir.parent).free
        if free < info.size_bytes * 2:
            raise BackupError("insufficient free space for staged restore")
        selection = _selection_from_info(info)
        included = manifest.get("included")
        if not isinstance(included, list) or not all(
            isinstance(value, str) for value in included
        ):
            raise BackupError("backup included-category declaration is invalid")
        conflicts: tuple[ArchiveConflict, ...] = self._duplicate_conflicts(
            info,
            str(manifest["manifest_sha256"]),
        )
        replaced_items: tuple[str, ...]
        target_paths: tuple[str, ...]
        id_remapping: tuple[str, ...] = ()
        unsupported_dependencies: tuple[str, ...] = ()
        if info.scope is ArchiveScope.FULL:
            mode = ArchiveImportMode.FULL_REPLACE
            replaced_items = ("waloader.db", *_STATE_DIRECTORIES)
            target_paths = tuple(
                str(self.config.paths.data_dir / item)
                for item in ("waloader.db", *_STATE_DIRECTORIES)
            )
        else:
            try:
                records = read_records(
                    info.path / "state" / "records.json",
                    expected_scope=info.scope,
                    max_rows=self.config.archives.max_record_rows,
                )
            except ArchiveRecordError as exc:
                raise BackupError(str(exc)) from exc
            if info.scope is ArchiveScope.PLATFORM:
                mode = ArchiveImportMode.PLATFORM_REPLACE
                replaced_items = ("platform_admin_state",)
                target_paths = (str(self.config.paths.database_path),)
                conflicts += self.selective.platform_conflicts(records)
            else:
                mode = ArchiveImportMode.APP_MERGE
                replaced_items = ()
                targets, app_conflicts = self.selective.app_targets(
                    records,
                    owner_map=owner_map,
                    slug_map=slug_map,
                    name_map=name_map,
                )
                conflicts += app_conflicts
                planned_paths: list[str] = []
                for target in targets:
                    planned_paths.append(
                        str(
                            (
                                self.config.paths.deleted_apps_dir
                                / f"<new-id>-{target.target_slug}"
                            )
                            if target.deleted
                            else self.config.paths.apps_dir / target.target_slug
                        )
                    )
                    if info.includes_app_data:
                        planned_paths.extend(
                            (
                                str(
                                    self.config.paths.attachments_dir
                                    / "apps"
                                    / target.target_slug
                                ),
                                str(
                                    self.config.paths.uploads_dir
                                    / "apps"
                                    / target.target_slug
                                ),
                            )
                        )
                target_paths = tuple(planned_paths)
                block = record_block(records, "apps")
                id_remapping = tuple(
                    f"{table}: source integer IDs -> newly allocated target IDs"
                    for table in (
                        "apps",
                        "app_versions",
                        "deployments",
                        "dataset_concepts",
                        "dataset_versions",
                        "app_users",
                        "user_attachments",
                        "notifications",
                        "audit_events",
                    )
                    if block[table]
                )
                unsupported_dependencies = self._unsupported_dependencies(
                    block,
                    info.path,
                )
                conflicts += tuple(
                    ArchiveConflict(
                        "dependency-policy",
                        dependency,
                        "unsupported by target",
                        "adjust-target-policy-or-import-a-compatible-app",
                    )
                    for dependency in unsupported_dependencies
                )
        import_plan = ArchiveImportPlan(
            archive_id=info.archive_id or f"legacy:{info.name}",
            archive_name=info.name,
            manifest_sha256=str(manifest["manifest_sha256"]),
            mode=mode,
            selection=selection,
            source_apps=info.selected_apps,
            required_bytes=info.size_bytes * 2,
            replaced_items=replaced_items,
            conflicts=conflicts,
            external_prerequisites=tuple(prerequisites),
            included_categories=tuple(included),
            target_paths=target_paths,
            id_remapping=id_remapping,
            unsupported_dependencies=unsupported_dependencies,
        )
        return RestorePlan(
            backup=info,
            target_data_dir=self.config.paths.data_dir,
            safety_backup_required=True,
            external_prerequisites=tuple(prerequisites),
            replaced_items=replaced_items,
            import_plan=import_plan,
        )

    def verify(self, name: str) -> BackupInfo:
        return self.backups.verify(name)

    def apply(
        self,
        name: str,
        *,
        confirmed: bool,
        owner_map: Mapping[str, str] | None = None,
        slug_map: Mapping[str, str] | None = None,
        name_map: Mapping[str, str] | None = None,
        port_allocator: PortAllocator | None = None,
        prepare_app: PrepareImportedApp | None = None,
        prepare_full: Callable[[], None] | None = None,
    ) -> RestorePlan:
        if not confirmed:
            raise BackupError("restore apply requires explicit confirmation")
        plan = self.plan(
            name,
            owner_map=owner_map,
            slug_map=slug_map,
            name_map=name_map,
        )
        if plan.import_plan is not None and not plan.import_plan.applicable:
            conflict = plan.import_plan.conflicts[0]
            raise BackupError(
                f"restore conflict ({conflict.kind}): {conflict.resolution_required}"
            )
        self._require_stopped()
        self.backups.create(
            name=f"pre-restore-{uuid.uuid4().hex[:12]}",
            purpose=ArchivePurpose.PRE_RESTORE,
        )
        if plan.backup.scope is ArchiveScope.PLATFORM:
            records = read_records(
                plan.backup.path / "state" / "records.json",
                expected_scope=ArchiveScope.PLATFORM,
                max_rows=self.config.archives.max_record_rows,
            )
            try:
                self.selective.apply_platform(
                    records,
                    archive_id=plan.backup.archive_id,
                    archive_name=plan.backup.name,
                    manifest_sha256=cast(
                        ArchiveImportPlan,
                        plan.import_plan,
                    ).manifest_sha256,
                )
            except (ArchiveImportError, ArchiveRecordError) as exc:
                raise BackupError(str(exc)) from exc
            return plan
        if plan.backup.scope in {
            ArchiveScope.APPS,
            ArchiveScope.APPS_WITH_DATA,
        }:
            records = read_records(
                plan.backup.path / "state" / "records.json",
                expected_scope=plan.backup.scope,
                max_rows=self.config.archives.max_record_rows,
            )
            try:
                self.selective.apply_apps(
                    records,
                    archive_path=plan.backup.path,
                    archive_id=plan.backup.archive_id,
                    archive_name=plan.backup.name,
                    manifest_sha256=cast(
                        ArchiveImportPlan,
                        plan.import_plan,
                    ).manifest_sha256,
                    scope=plan.backup.scope,
                    owner_map=owner_map,
                    slug_map=slug_map,
                    name_map=name_map,
                    after_switch=self.after_switch,
                    reserve_port=(
                        port_allocator.reserve_in_transaction
                        if port_allocator is not None
                        else None
                    ),
                    prepare_app=prepare_app,
                )
            except (ArchiveImportError, ArchiveRecordError) as exc:
                raise BackupError(str(exc)) from exc
            return plan
        return self._apply_full(
            plan,
            port_allocator=port_allocator,
            prepare_full=prepare_full,
        )

    def _apply_full(
        self,
        plan: RestorePlan,
        *,
        port_allocator: PortAllocator | None = None,
        prepare_full: Callable[[], None] | None = None,
    ) -> RestorePlan:
        stage = self.config.paths.tmp_dir / f"restore-{uuid.uuid4().hex}"
        rollback = self.config.paths.tmp_dir / f"restore-rollback-{uuid.uuid4().hex}"
        stage.mkdir(parents=True)
        rollback.mkdir(parents=True)
        switched: list[str] = []
        try:
            source_state = plan.backup.path / "state"
            shutil.copy2(source_state / "waloader.db", stage / "waloader.db")
            for item in _STATE_DIRECTORIES:
                _copy_tree(source_state / item, stage / item)
            self._prepare_database(stage / "waloader.db")
            with self.database.maintenance():
                self._require_stopped()
                self._checkpoint_current_database()
                for item in ("waloader.db", *_STATE_DIRECTORIES):
                    target = self.config.paths.data_dir / item
                    old = rollback / item
                    replacement = stage / item
                    if target.exists():
                        old.parent.mkdir(parents=True, exist_ok=True)
                        target.replace(old)
                    try:
                        replacement.replace(target)
                    except BaseException:
                        if old.exists():
                            old.replace(target)
                        raise
                    switched.append(item)
                    if self.after_switch is not None:
                        self.after_switch(item)
                for suffix in ("-wal", "-shm"):
                    Path(f"{self.config.paths.database_path}{suffix}").unlink(
                        missing_ok=True
                    )
                if _integrity(self.config.paths.database_path) != "ok":
                    raise BackupError("restored database integrity check failed")
                if port_allocator is not None:
                    with self.database.connect() as connection:
                        app_ids = tuple(
                            int(row["id"])
                            for row in connection.execute(
                                """
                                SELECT id FROM apps
                                WHERE deleted_at IS NULL
                                ORDER BY id
                                """
                            )
                        )
                    for app_id in app_ids:
                        port_allocator.reserve(app_id)
                if prepare_full is not None:
                    prepare_full()
                self._verify_full_import(plan)
                if (
                    plan.backup.archive_id
                    and plan.backup.purpose is ArchivePurpose.MIGRATION
                    and plan.import_plan is not None
                ):
                    self.selective.record_completed_import(
                        archive_id=plan.backup.archive_id,
                        archive_name=plan.backup.name,
                        manifest_sha256=plan.import_plan.manifest_sha256,
                        scope=ArchiveScope.FULL,
                    )
        except BaseException:
            self._rollback_switch(switched, rollback, stage)
            raise
        finally:
            shutil.rmtree(stage, ignore_errors=True)
            shutil.rmtree(rollback, ignore_errors=True)
        return plan

    def _unsupported_dependencies(
        self,
        block: Mapping[str, list[dict[str, object]]],
        archive_path: Path,
    ) -> tuple[str, ...]:
        with self.database.connect() as connection:
            approved = frozenset(
                str(row["normalized_name"])
                for row in connection.execute(
                    "SELECT normalized_name FROM dependency_approvals"
                )
            )
        failures: list[str] = []
        apps = {
            _integer(row["id"], "app id"): str(row["slug"]) for row in block["apps"]
        }
        for row in block["app_versions"]:
            source_path = _archive_record_path(
                row["source_relative_path"],
                "version source",
            )
            source_dir = archive_path / "state" / Path(*source_path.parts)
            try:
                files: list[BundleFile] = []
                for filename in ("pyproject.toml", "uv.lock"):
                    path = source_dir / filename
                    if not path.exists():
                        continue
                    if not path.is_file() or path.is_symlink():
                        raise DependencyPolicyError(f"{filename} is not a regular file")
                    content = path.read_text(encoding="utf-8")
                    files.append(
                        BundleFile(
                            path=filename,
                            content=content,
                            sha256=_sha256(path),
                            size_bytes=path.stat().st_size,
                        )
                    )
                bundle = ParsedBundle(
                    format_version=1,
                    entrypoint="",
                    files=tuple(files),
                    attachment_declarations=(),
                    upload_sha256="",
                    original=b"",
                )
                validate_dependencies(
                    bundle,
                    self.config.dependencies_policy,
                    approved_names=approved,
                )
            except (OSError, UnicodeError, DependencyPolicyError) as exc:
                failures.append(
                    f"{apps.get(_integer(row['app_id'], 'app id'), 'unknown')}"
                    f"/version-{row['version_number']}: {exc}"
                )
        return tuple(failures)

    def _verify_full_import(self, plan: RestorePlan) -> None:
        manifest = _read_manifest(plan.backup.path)
        files = manifest.get("files")
        if not isinstance(files, dict):
            raise BackupError("backup file manifest is invalid")
        declared_state_files = {
            relative
            for relative in files
            if isinstance(relative, str)
            and relative.startswith(
                tuple(f"state/{directory}/" for directory in _STATE_DIRECTORIES)
            )
        }
        actual_state_files: set[str] = set()
        for directory in _STATE_DIRECTORIES:
            root = self.config.paths.data_dir / directory
            for item in root.rglob("*"):
                relative = item.relative_to(root)
                if (
                    directory in {"apps", "deleted-apps"}
                    and len(relative.parts) >= 2
                    and relative.parts[1] == "runtime"
                ):
                    continue
                if item.is_symlink():
                    raise BackupError(
                        "final restore verification found a state symlink"
                    )
                if item.is_file():
                    actual_state_files.add(
                        PurePosixPath("state", directory, *relative.parts).as_posix()
                    )
        if actual_state_files != declared_state_files:
            raise BackupError("final restore file-set verification failed")
        for relative, metadata in files.items():
            if (
                not isinstance(relative, str)
                or not isinstance(metadata, dict)
                or not relative.startswith(
                    (
                        "state/apps/",
                        "state/attachments/",
                        "state/uploads/",
                        "state/deleted-apps/",
                    )
                )
            ):
                continue
            target = self.config.paths.data_dir / Path(
                *PurePosixPath(relative).parts[1:]
            )
            if (
                not target.is_file()
                or target.is_symlink()
                or target.stat().st_size
                != _integer(metadata.get("size_bytes"), "file size")
                or _sha256(target) != metadata.get("sha256")
            ):
                raise BackupError(f"final restore file verification failed: {relative}")
        with self.database.connect() as connection:
            foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
            invalid_runtime = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM runtime_processes
                    WHERE pid IS NOT NULL
                       OR observed_state NOT IN ('stopped', 'deleted')
                    """
                ).fetchone()[0]
            )
            invalid_owners = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM apps AS a
                    LEFT JOIN users AS u ON u.id = a.owner_id
                    WHERE u.id IS NULL
                    """
                ).fetchone()[0]
            )
        if foreign_keys or invalid_runtime or invalid_owners:
            raise BackupError("final restore relationship verification failed")

    def _duplicate_conflicts(
        self,
        info: BackupInfo,
        manifest_sha256: str,
    ) -> tuple[ArchiveConflict, ...]:
        if not info.archive_id:
            return ()
        with self.database.connect() as connection:
            row = connection.execute(
                """
                SELECT status FROM archive_imports
                WHERE archive_id = ? AND manifest_sha256 = ?
                """,
                (info.archive_id, manifest_sha256),
            ).fetchone()
        if row is None:
            return ()
        return (
            ArchiveConflict(
                "duplicate-import",
                info.archive_id,
                str(row["status"]),
                "archive-was-already-imported",
            ),
        )

    def _require_stopped(self) -> None:
        with self.database.connect() as connection:
            lease = connection.execute(
                "SELECT expires_at FROM controller_leases WHERE name = 'controller'"
            ).fetchone()
            active_pids = int(
                connection.execute(
                    "SELECT COUNT(*) FROM runtime_processes WHERE pid IS NOT NULL"
                ).fetchone()[0]
            )
        if lease is not None:
            expires = _parse_time(str(lease["expires_at"]))
            if expires is not None and expires > datetime.now(UTC):
                raise BackupError("controller must be stopped before restore")
        if active_pids:
            raise BackupError("all child apps must be stopped before restore")

    def _prepare_database(self, path: Path) -> None:
        Database(path).migrate()
        connection = sqlite3.connect(path)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute(
                """
                UPDATE runtime_processes
                SET pid = NULL, create_time = NULL, executable = '',
                    command_fingerprint = '', port = NULL,
                    observed_state = CASE
                        WHEN app_id IN (
                            SELECT id FROM apps WHERE deleted_at IS NOT NULL
                        ) THEN 'deleted'
                        ELSE 'stopped'
                    END,
                    failure_reason = '', health_failure_count = 0,
                    last_health_check_at = NULL
                """
            )
            connection.execute(
                """
                UPDATE apps SET observed_state = 'stopped'
                WHERE deleted_at IS NULL
                """
            )
            connection.execute(
                """
                UPDATE app_versions
                SET status = 'preparation_required', environment_json = '{}'
                WHERE app_id IN (
                    SELECT id FROM apps WHERE deleted_at IS NULL
                )
                """
            )
            connection.execute("UPDATE apps SET allocated_port = NULL")
            connection.execute("DELETE FROM port_reservations")
            connection.execute("DELETE FROM sessions")
            connection.execute("DELETE FROM runtime_commands")
            connection.execute("DELETE FROM factory_reset_plans")
            connection.execute("DELETE FROM factory_reset_requests")
            connection.execute("DELETE FROM controller_leases")
            connection.commit()
            result = connection.execute("PRAGMA integrity_check").fetchone()
            if result is None or result[0] != "ok":
                raise BackupError("staged restore database is corrupt")
        finally:
            connection.close()
        compacted = path.with_suffix(".prepared")
        source = sqlite3.connect(path)
        target = sqlite3.connect(compacted)
        try:
            source.backup(target)
            target.commit()
        finally:
            target.close()
            source.close()
        if _integrity(compacted) != "ok":
            compacted.unlink(missing_ok=True)
            raise BackupError("compacted restore database is corrupt")
        compacted.replace(path)
        for suffix in ("-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)

    def _rollback_switch(
        self,
        switched: list[str],
        rollback: Path,
        stage: Path,
    ) -> None:
        for item in reversed(switched):
            target = self.config.paths.data_dir / item
            failed = stage / f"failed-{item}"
            if item == "waloader.db":
                for suffix in ("-wal", "-shm"):
                    Path(f"{target}{suffix}").unlink(missing_ok=True)
            if target.exists():
                failed.parent.mkdir(parents=True, exist_ok=True)
                target.replace(failed)
            old = rollback / item
            if old.exists():
                old.replace(target)

    def _checkpoint_current_database(self) -> None:
        with self.database.connect() as connection:
            row = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if row is None or int(row[0]) != 0:
                raise BackupError("current database WAL checkpoint failed")
        for suffix in ("-wal", "-shm"):
            Path(f"{self.config.paths.database_path}{suffix}").unlink(missing_ok=True)


def _copy_tree(
    source: Path,
    destination: Path,
    *,
    exclude_runtime: bool = False,
    excluded_top: Sequence[str] = (),
) -> None:
    if source.is_symlink():
        raise BackupError(f"state directory is a symlink: {source}")
    destination.mkdir(parents=True, exist_ok=True)
    for item in source.rglob("*"):
        relative = item.relative_to(source)
        if relative.parts and relative.parts[0] in excluded_top:
            continue
        if (
            exclude_runtime
            and relative.parts
            and (
                relative.parts[0] == "runtime"
                or (len(relative.parts) >= 2 and relative.parts[1] == "runtime")
            )
        ):
            continue
        target = destination / relative
        if item.is_symlink():
            raise BackupError(f"state contains a symlink: {item}")
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def _file_manifest(root: Path) -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise BackupError(f"backup staging contains a symlink: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        result[relative] = {
            "size_bytes": path.stat().st_size,
            "sha256": _sha256(path),
        }
    return result


def _read_manifest(path: Path) -> dict[str, object]:
    try:
        value = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError(f"backup manifest cannot be read: {exc}") from exc
    if not isinstance(value, dict):
        raise BackupError("backup manifest root is invalid")
    return value


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _manifest_hash(manifest: dict[str, object]) -> str:
    value = {key: item for key, item in manifest.items() if key != "manifest_sha256"}
    canonical = json.dumps(value, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(canonical).hexdigest()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_backup_relative(value: str) -> None:
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or not path.parts
        or path.parts[0] != "state"
        or any(part in {"", ".", ".."} for part in path.parts)
        or "\\" in value
    ):
        raise BackupError(f"unsafe backup path: {value}")
    try:
        normalize_relative_path(value)
    except PathSafetyError as exc:
        raise BackupError(f"unsafe backup path: {value}") from exc


def _archive_record_path(value: object, name: str) -> PurePosixPath:
    if not isinstance(value, str):
        raise BackupError(f"backup {name} is invalid")
    try:
        normalized = normalize_relative_path(value)
    except PathSafetyError as exc:
        raise BackupError(f"unsafe backup {name}: {value}") from exc
    return PurePosixPath(normalized)


def _full_app_path(
    archive_path: Path,
    relative: PurePosixPath,
    *,
    app_id: int,
    slug: str,
    deleted: bool,
) -> Path:
    if deleted:
        return (
            archive_path
            / "state"
            / "deleted-apps"
            / f"{app_id}-{slug}"
            / Path(*relative.parts[2:])
        )
    return archive_path / "state" / Path(*relative.parts)


def _safe_backup_component(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value) is None:
        raise BackupError("backup name is unsafe")
    return value


def _selection_from_info(info: BackupInfo) -> ArchiveSelection:
    if info.scope in {ArchiveScope.FULL, ArchiveScope.PLATFORM}:
        return ArchiveSelection(info.scope)
    if not info.selected_apps:
        raise BackupError("app archive selects no child apps")
    return ArchiveSelection(info.scope, info.selected_apps)


def _backup_name(
    name: str | None,
    now: datetime,
    generation: int,
    *,
    scope: ArchiveScope = ArchiveScope.FULL,
) -> str:
    if name is not None:
        return _safe_backup_component(name)
    suffix = "" if scope is ArchiveScope.FULL else f"-{scope.value}"
    return f"{now.strftime('%Y%m%dT%H%M%SZ')}{suffix}-g{generation:08d}"


def _integrity(path: Path) -> str:
    try:
        uri = f"{path.resolve(strict=False).as_uri()}?mode=ro&immutable=1"
        connection = sqlite3.connect(uri, uri=True)
        try:
            row = connection.execute("PRAGMA integrity_check").fetchone()
            return str(row[0]) if row is not None else "missing"
        finally:
            connection.close()
    except sqlite3.Error as exc:
        return f"error: {exc}"


def _time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _integer(value: object, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise BackupError(f"backup {name} is invalid")
    return value
