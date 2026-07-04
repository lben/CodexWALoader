"""Planning and rollback-safe application of selective archive records."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

from waloader.config import AppConfig
from waloader.db import Database
from waloader.domain import ArchiveConflict, ArchiveScope
from waloader.paths import PathSafetyError, normalize_relative_path
from waloader.services.archive_records import record_block
from waloader.services.slugs import SlugError, generate_slug


class ArchiveImportError(RuntimeError):
    """Raised when selective archive state cannot be safely applied."""


@dataclass(frozen=True, slots=True)
class AppTarget:
    source_id: int
    source_slug: str
    source_name: str
    source_owner_id: int
    target_owner_id: int
    target_slug: str
    target_name: str
    deleted: bool


PrepareImportedApp = Callable[
    [
        AppTarget,
        Path,
        Mapping[str, list[dict[str, object]]],
    ],
    Mapping[int, Mapping[str, object]],
]


class SelectiveArchiveImporter:
    def __init__(self, database: Database, config: AppConfig) -> None:
        self.database = database
        self.config = config

    def platform_conflicts(
        self,
        records: Mapping[str, object],
    ) -> tuple[ArchiveConflict, ...]:
        platform = record_block(records, "platform")
        if not platform:
            return (
                ArchiveConflict(
                    "records",
                    "platform",
                    "missing",
                    "use-valid-platform-archive",
                ),
            )
        with self.database.connect() as connection:
            app_count = int(
                connection.execute("SELECT COUNT(*) FROM apps").fetchone()[0]
            )
        if app_count:
            return (
                ArchiveConflict(
                    "target-apps",
                    "platform replacement",
                    str(app_count),
                    "use-empty-target-or-full-restore",
                ),
            )
        return ()

    def record_completed_import(
        self,
        *,
        archive_id: str,
        archive_name: str,
        manifest_sha256: str,
        scope: ArchiveScope,
        requested_by: int | None = None,
    ) -> None:
        with self.database.transaction(immediate=True) as connection:
            self._record_import(
                connection,
                archive_id=archive_id,
                archive_name=archive_name,
                manifest_sha256=manifest_sha256,
                scope=scope,
                requested_by=requested_by,
            )
            Database.touch_state(connection)

    def app_targets(
        self,
        records: Mapping[str, object],
        *,
        owner_map: Mapping[str, str] | None = None,
        slug_map: Mapping[str, str] | None = None,
        name_map: Mapping[str, str] | None = None,
    ) -> tuple[tuple[AppTarget, ...], tuple[ArchiveConflict, ...]]:
        block = record_block(records, "apps")
        owners = {int(cast(int, row["id"])): row for row in block["owners"]}
        source_apps = block["apps"]
        owner_mapping = {
            key.casefold(): value for key, value in (owner_map or {}).items()
        }
        slug_mapping = {
            key.casefold(): value for key, value in (slug_map or {}).items()
        }
        name_mapping = {
            key.casefold(): value for key, value in (name_map or {}).items()
        }
        conflicts: list[ArchiveConflict] = []
        targets: list[AppTarget] = []
        with self.database.connect() as connection:
            users = {
                str(row["username"]).casefold(): row
                for row in connection.execute(
                    "SELECT id, username, role, active FROM users"
                )
            }
            existing_slugs = {
                str(row["slug"]).casefold()
                for row in connection.execute("SELECT slug FROM apps")
            }
            existing_names = {
                str(row["name"]).casefold()
                for row in connection.execute("SELECT name FROM apps")
            }
            existing_notification_keys = {
                str(row["failure_event_key"])
                for row in connection.execute(
                    "SELECT failure_event_key FROM notifications"
                )
            }
        target_slugs: set[str] = set()
        target_names: set[str] = set()
        source_slugs = {str(row["slug"]).casefold() for row in source_apps}
        source_owner_names = {
            str(row["username"]).casefold() for row in owners.values()
        }
        unknown_owner_maps = set(owner_mapping) - source_owner_names
        unknown_slug_maps = set(slug_mapping) - source_slugs
        unknown_name_maps = set(name_mapping) - source_slugs
        for unknown in sorted(unknown_owner_maps):
            conflicts.append(
                ArchiveConflict(
                    "owner-map",
                    unknown,
                    "unknown source owner",
                    "remove-unknown-mapping",
                )
            )
        for unknown in sorted(unknown_slug_maps | unknown_name_maps):
            conflicts.append(
                ArchiveConflict(
                    "app-map",
                    unknown,
                    "unknown source app",
                    "remove-unknown-mapping",
                )
            )
        for source in source_apps:
            source_id = _positive_int(source["id"], "app id")
            source_owner_id = _positive_int(source["owner_id"], "owner id")
            source_slug = _text(source["slug"], "app slug")
            source_name = _text(source["name"], "app name")
            owner = owners.get(source_owner_id)
            if owner is None:
                conflicts.append(
                    ArchiveConflict(
                        "owner",
                        str(source_owner_id),
                        "missing archive owner",
                        "use-valid-archive",
                    )
                )
                continue
            source_owner = _text(owner["username"], "owner username")
            target_owner_name = owner_mapping.get(
                source_owner.casefold(),
                source_owner,
            )
            target_owner = users.get(target_owner_name.casefold())
            if (
                target_owner is None
                or not bool(target_owner["active"])
                or str(target_owner["role"]) not in {"admin", "app_owner"}
            ):
                conflicts.append(
                    ArchiveConflict(
                        "owner",
                        source_owner,
                        target_owner_name,
                        "map-to-active-admin-or-owner",
                    )
                )
                continue
            target_slug = slug_mapping.get(source_slug.casefold(), source_slug)
            target_name = name_mapping.get(source_slug.casefold(), source_name)
            try:
                if generate_slug(target_slug) != target_slug:
                    raise SlugError("slug is not canonical")
            except SlugError:
                conflicts.append(
                    ArchiveConflict(
                        "slug",
                        source_slug,
                        target_slug,
                        "choose-canonical-unreserved-slug",
                    )
                )
                continue
            if not target_name.strip() or target_name != target_name.strip():
                conflicts.append(
                    ArchiveConflict(
                        "name",
                        source_name,
                        target_name,
                        "choose-nonempty-trimmed-name",
                    )
                )
                continue
            slug_key = target_slug.casefold()
            name_key = target_name.casefold()
            if slug_key in existing_slugs or slug_key in target_slugs:
                conflicts.append(
                    ArchiveConflict(
                        "slug",
                        source_slug,
                        target_slug,
                        "choose-new-slug",
                    )
                )
            if name_key in existing_names or name_key in target_names:
                conflicts.append(
                    ArchiveConflict(
                        "name",
                        source_name,
                        target_name,
                        "choose-new-name",
                    )
                )
            for target_path in (
                self.config.paths.apps_dir / target_slug,
                self.config.paths.attachments_dir / "apps" / target_slug,
                self.config.paths.uploads_dir / "apps" / target_slug,
            ):
                if target_path.exists():
                    conflicts.append(
                        ArchiveConflict(
                            "target-path",
                            source_slug,
                            target_path.name,
                            "choose-new-slug-or-remove-orphaned-path",
                        )
                    )
            for notification in block["notifications"]:
                if (
                    _positive_int(notification["app_id"], "app id") == source_id
                    and str(notification["failure_event_key"])
                    in existing_notification_keys
                ):
                    conflicts.append(
                        ArchiveConflict(
                            "notification",
                            str(notification["failure_event_key"]),
                            "existing target notification",
                            "remove-target-conflict-or-use-definition-only",
                        )
                    )
            target_slugs.add(slug_key)
            target_names.add(name_key)
            targets.append(
                AppTarget(
                    source_id=source_id,
                    source_slug=source_slug,
                    source_name=source_name,
                    source_owner_id=source_owner_id,
                    target_owner_id=int(target_owner["id"]),
                    target_slug=target_slug,
                    target_name=target_name,
                    deleted=source["deleted_at"] is not None,
                )
            )
        return tuple(targets), tuple(conflicts)

    def apply_platform(
        self,
        records: Mapping[str, object],
        *,
        archive_id: str,
        archive_name: str,
        manifest_sha256: str,
    ) -> None:
        conflicts = self.platform_conflicts(records)
        if conflicts:
            raise ArchiveImportError(conflicts[0].resolution_required)
        block = record_block(records, "platform")
        with self.database.transaction(immediate=True) as connection:
            connection.execute("DELETE FROM sessions")
            connection.execute("DELETE FROM dependency_approvals")
            connection.execute("DELETE FROM settings")
            connection.execute(
                """
                DELETE FROM audit_events
                WHERE target_type IN (
                    '', 'user', 'setting', 'operator', 'dependency'
                )
                """
            )
            connection.execute("DELETE FROM maintenance_jobs")
            connection.execute("DELETE FROM factory_reset_events")
            connection.execute("DELETE FROM users")
            for row in block["users"]:
                connection.execute(
                    """
                    INSERT INTO users(
                        id, username, email, role, password_hash, active,
                        failed_login_count, failed_login_window_started_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, NULL, ?, ?)
                    """,
                    (
                        row["id"],
                        row["username"],
                        row["email"],
                        row["role"],
                        row["password_hash"],
                        row["active"],
                        row["created_at"],
                        row["updated_at"],
                    ),
                )
            for row in block["settings"]:
                connection.execute(
                    """
                    INSERT INTO settings(key, value_json, updated_by, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        row["key"],
                        row["value_json"],
                        row["updated_by"],
                        row["updated_at"],
                    ),
                )
            for row in block["dependency_approvals"]:
                connection.execute(
                    """
                    INSERT INTO dependency_approvals(
                        normalized_name, approved_by, approved_at
                    ) VALUES (?, ?, ?)
                    """,
                    (
                        row["normalized_name"],
                        row["approved_by"],
                        row["approved_at"],
                    ),
                )
            for row in block["audit_events"]:
                connection.execute(
                    """
                    INSERT INTO audit_events(
                        actor_id, action, target_type, target_id, outcome,
                        details_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["actor_id"],
                        row["action"],
                        row["target_type"],
                        row["target_id"],
                        row["outcome"],
                        row["details_json"],
                        row["created_at"],
                    ),
                )
            for row in block["maintenance_jobs"]:
                connection.execute(
                    """
                    INSERT INTO maintenance_jobs(
                        name, last_started_at, last_completed_at,
                        last_status, result_json
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    tuple(
                        row[key]
                        for key in (
                            "name",
                            "last_started_at",
                            "last_completed_at",
                            "last_status",
                            "result_json",
                        )
                    ),
                )
            for row in block["factory_reset_events"]:
                connection.execute(
                    """
                    INSERT INTO factory_reset_events(
                        id, backup_name, protected_until, outcome,
                        details_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    tuple(
                        row[key]
                        for key in (
                            "id",
                            "backup_name",
                            "protected_until",
                            "outcome",
                            "details_json",
                            "created_at",
                        )
                    ),
                )
            self._record_import(
                connection,
                archive_id=archive_id,
                archive_name=archive_name,
                manifest_sha256=manifest_sha256,
                scope=ArchiveScope.PLATFORM,
                requested_by=None,
            )
            Database.touch_state(connection)

    def apply_apps(
        self,
        records: Mapping[str, object],
        *,
        archive_path: Path,
        archive_id: str,
        archive_name: str,
        manifest_sha256: str,
        scope: ArchiveScope,
        owner_map: Mapping[str, str] | None = None,
        slug_map: Mapping[str, str] | None = None,
        name_map: Mapping[str, str] | None = None,
        after_switch: Callable[[str], None] | None = None,
        reserve_port: Callable[[sqlite3.Connection, int], int] | None = None,
        prepare_app: PrepareImportedApp | None = None,
    ) -> tuple[str, ...]:
        targets, conflicts = self.app_targets(
            records,
            owner_map=owner_map,
            slug_map=slug_map,
            name_map=name_map,
        )
        if conflicts:
            raise ArchiveImportError(conflicts[0].resolution_required)
        block = record_block(records, "apps")
        stage = self.config.paths.tmp_dir / f"archive-import-{uuid.uuid4().hex}"
        stage.mkdir(parents=True)
        moved: list[Path] = []
        try:
            for target in targets:
                source = archive_path / "state" / "apps" / target.source_slug
                staged = stage / "apps" / target.target_slug
                if not source.is_dir() or source.is_symlink():
                    raise ArchiveImportError(
                        f"archive app files are missing: {target.source_slug}"
                    )
                _copy_tree(source, staged)
                upload_source = (
                    archive_path / "state" / "uploads" / "apps" / target.source_slug
                )
                if upload_source.exists():
                    _copy_tree(
                        upload_source,
                        stage / "uploads" / "apps" / target.target_slug,
                    )
            with self.database.transaction(immediate=True) as connection:
                duplicate = connection.execute(
                    """
                    SELECT status FROM archive_imports
                    WHERE archive_id = ? AND manifest_sha256 = ?
                    """,
                    (archive_id, manifest_sha256),
                ).fetchone()
                if duplicate is not None:
                    raise ArchiveImportError("archive was already imported")
                app_ids: dict[int, int] = {}
                version_ids: dict[int, int] = {}
                concept_ids: dict[int, int] = {}
                app_user_ids: dict[int, int] = {}
                for target in targets:
                    target_app_id = self._insert_app(
                        connection,
                        target,
                        block,
                    )
                    app_ids[target.source_id] = target_app_id
                    self._insert_versions(
                        connection,
                        target,
                        target_app_id,
                        block,
                        version_ids,
                    )
                    self._insert_deployments(
                        connection,
                        target,
                        target_app_id,
                        block,
                        version_ids,
                    )
                    self._insert_concepts(
                        connection,
                        target,
                        target_app_id,
                        block,
                        concept_ids,
                    )
                    self._insert_app_users(
                        connection,
                        target,
                        target_app_id,
                        block,
                        app_user_ids,
                    )
                    self._insert_attachments(
                        connection,
                        target,
                        block,
                        app_user_ids,
                        stage,
                        archive_path,
                    )
                    self._insert_notifications(
                        connection,
                        target,
                        target_app_id,
                        block,
                    )
                    self._insert_app_audit(
                        connection,
                        target,
                        target_app_id,
                        block,
                    )
                    source_app = self._source_app(block, target.source_id)
                    current = source_app["current_version"]
                    connection.execute(
                        """
                        UPDATE apps
                        SET current_version = ?,
                            desired_state = CASE
                                WHEN deleted_at IS NULL THEN 'stopped'
                                ELSE 'deleted'
                            END,
                            observed_state = CASE
                                WHEN deleted_at IS NULL THEN 'stopped'
                                ELSE 'deleted'
                            END
                        WHERE id = ?
                        """,
                        (current, target_app_id),
                    )
                    current_version_id = None
                    if current is not None:
                        source_version = next(
                            (
                                row
                                for row in block["app_versions"]
                                if _positive_int(row["app_id"], "app id")
                                == target.source_id
                                and row["version_number"] == current
                            ),
                            None,
                        )
                        if source_version is not None:
                            current_version_id = version_ids[
                                _positive_int(source_version["id"], "version id")
                            ]
                    allocated_port = (
                        reserve_port(connection, target_app_id)
                        if reserve_port is not None and not target.deleted
                        else None
                    )
                    connection.execute(
                        """
                        INSERT INTO runtime_processes(
                            app_id, version_id, pid, create_time, executable,
                            command_fingerprint, port, observed_state
                        ) VALUES (?, ?, NULL, NULL, '', '', ?, ?)
                        """,
                        (
                            target_app_id,
                            current_version_id,
                            allocated_port,
                            "deleted" if target.deleted else "stopped",
                        ),
                    )
                    app_stage = stage / "apps" / target.target_slug
                    app_destination = (
                        self.config.paths.deleted_apps_dir
                        / f"{target_app_id}-{target.target_slug}"
                        if target.deleted
                        else self.config.paths.apps_dir / target.target_slug
                    )
                    self._publish(app_stage, app_destination, moved, after_switch)
                    if prepare_app is not None and not target.deleted:
                        prepared = prepare_app(target, app_destination, block)
                        for source_version_id, metadata in prepared.items():
                            target_version_id = version_ids.get(source_version_id)
                            if target_version_id is None:
                                raise ArchiveImportError(
                                    "prepared archive version is unknown"
                                )
                            connection.execute(
                                """
                                UPDATE app_versions
                                SET status = 'ready', environment_json = ?
                                WHERE id = ?
                                """,
                                (
                                    json.dumps(
                                        metadata,
                                        separators=(",", ":"),
                                        sort_keys=True,
                                    ),
                                    target_version_id,
                                ),
                            )
                    attachment_stage = (
                        stage / "attachments" / "apps" / target.target_slug
                    )
                    if attachment_stage.exists():
                        self._publish(
                            attachment_stage,
                            self.config.paths.attachments_dir
                            / "apps"
                            / target.target_slug,
                            moved,
                            after_switch,
                        )
                    upload_stage = stage / "uploads" / "apps" / target.target_slug
                    if upload_stage.exists():
                        self._publish(
                            upload_stage,
                            self.config.paths.uploads_dir / "apps" / target.target_slug,
                            moved,
                            after_switch,
                        )
                requested_by = targets[0].target_owner_id if targets else None
                self._verify_imported_apps(
                    connection,
                    archive_path=archive_path,
                    block=block,
                    targets=targets,
                    target_app_ids=app_ids,
                )
                self._record_import(
                    connection,
                    archive_id=archive_id,
                    archive_name=archive_name,
                    manifest_sha256=manifest_sha256,
                    scope=scope,
                    requested_by=requested_by,
                )
                Database.touch_state(connection)
        except BaseException:
            for path in reversed(moved):
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
            raise
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        return tuple(target.target_slug for target in targets)

    def _verify_imported_apps(
        self,
        connection: sqlite3.Connection,
        *,
        archive_path: Path,
        block: Mapping[str, list[dict[str, object]]],
        targets: tuple[AppTarget, ...],
        target_app_ids: Mapping[int, int],
    ) -> None:
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ArchiveImportError("final import relationship verification failed")
        for target in targets:
            target_app_id = target_app_ids[target.source_id]
            row = connection.execute(
                """
                SELECT owner_id, slug, name, observed_state
                FROM apps WHERE id = ?
                """,
                (target_app_id,),
            ).fetchone()
            expected_state = "deleted" if target.deleted else "stopped"
            if (
                row is None
                or int(row["owner_id"]) != target.target_owner_id
                or str(row["slug"]) != target.target_slug
                or str(row["name"]) != target.target_name
                or str(row["observed_state"]) != expected_state
            ):
                raise ArchiveImportError("final import ownership verification failed")
            destination = (
                self.config.paths.deleted_apps_dir
                / f"{target_app_id}-{target.target_slug}"
                if target.deleted
                else self.config.paths.apps_dir / target.target_slug
            )
            _verify_tree(
                archive_path / "state" / "apps" / target.source_slug,
                destination,
                allow_runtime=not target.deleted,
            )
            upload_source = (
                archive_path / "state" / "uploads" / "apps" / target.source_slug
            )
            upload_target = self.config.paths.uploads_dir / "apps" / target.target_slug
            if upload_source.exists():
                _verify_tree(upload_source, upload_target)
            elif upload_target.exists():
                raise ArchiveImportError(
                    "final import upload verification found unexpected files"
                )
            self._verify_imported_record_files(
                connection,
                target_app_id=target_app_id,
                target_slug=target.target_slug,
                app_destination=destination,
                deleted=target.deleted,
            )

    def _verify_imported_record_files(
        self,
        connection: sqlite3.Connection,
        *,
        target_app_id: int,
        target_slug: str,
        app_destination: Path,
        deleted: bool,
    ) -> None:
        dataset_rows = connection.execute(
            """
            SELECT dv.relative_path, dv.size_bytes, dv.sha256
            FROM dataset_versions AS dv
            JOIN dataset_concepts AS dc ON dc.id = dv.concept_id
            WHERE dc.app_id = ?
            """,
            (target_app_id,),
        ).fetchall()
        user_ids = {
            int(row["id"])
            for row in connection.execute(
                "SELECT id FROM app_users WHERE app_id = ?",
                (target_app_id,),
            )
        }
        attachment_rows = connection.execute(
            """
            SELECT ua.relative_path, ua.size_bytes, ua.sha256
            FROM user_attachments AS ua
            JOIN app_users AS au ON au.id = ua.app_user_id
            WHERE au.app_id = ?
            """,
            (target_app_id,),
        ).fetchall()
        for row in dataset_rows:
            try:
                relative = normalize_relative_path(str(row["relative_path"]))
            except PathSafetyError as exc:
                raise ArchiveImportError("final import record path is unsafe") from exc
            parts = PurePosixPath(relative).parts
            file_path = (
                app_destination / Path(*parts[2:])
                if deleted and parts[:2] == ("apps", target_slug)
                else self.config.paths.data_dir / Path(*parts)
            )
            if (
                not file_path.is_file()
                or file_path.is_symlink()
                or file_path.stat().st_size != int(row["size_bytes"])
                or _sha256(file_path) != str(row["sha256"])
            ):
                raise ArchiveImportError("final import record file verification failed")
        for row in attachment_rows:
            try:
                relative = normalize_relative_path(str(row["relative_path"]))
            except PathSafetyError as exc:
                raise ArchiveImportError("final import record path is unsafe") from exc
            file_path = self.config.paths.data_dir / Path(
                *PurePosixPath(relative).parts
            )
            if (
                not file_path.is_file()
                or file_path.is_symlink()
                or file_path.stat().st_size != int(row["size_bytes"])
                or _sha256(file_path) != str(row["sha256"])
            ):
                raise ArchiveImportError("final import record file verification failed")
        attachment_root = (
            self.config.paths.attachments_dir / "apps" / target_slug / "users"
        )
        actual_attachments = (
            {
                item.relative_to(self.config.paths.data_dir).as_posix()
                for item in attachment_root.rglob("*")
                if item.is_file()
            }
            if attachment_root.exists()
            else set()
        )
        declared_attachments = {str(row["relative_path"]) for row in attachment_rows}
        if actual_attachments != declared_attachments:
            raise ArchiveImportError("final import attachment-set verification failed")
        if any(
            int(row["app_user_id"]) not in user_ids
            for row in connection.execute(
                """
                SELECT ua.app_user_id
                FROM user_attachments AS ua
                JOIN app_users AS au ON au.id = ua.app_user_id
                WHERE au.app_id = ?
                """,
                (target_app_id,),
            )
        ):
            raise ArchiveImportError("final import attachment ownership is invalid")

    @staticmethod
    def _source_app(
        block: Mapping[str, list[dict[str, object]]],
        source_id: int,
    ) -> dict[str, object]:
        row = next(
            (
                item
                for item in block["apps"]
                if _positive_int(item["id"], "app id") == source_id
            ),
            None,
        )
        if row is None:
            raise ArchiveImportError("archive app record is missing")
        return row

    def _insert_app(
        self,
        connection: sqlite3.Connection,
        target: AppTarget,
        block: Mapping[str, list[dict[str, object]]],
    ) -> int:
        row = self._source_app(block, target.source_id)
        cursor = connection.execute(
            """
            INSERT INTO apps(
                owner_id, name, slug, description, authentication_required,
                current_version, desired_state, observed_state, allocated_port,
                deleted_at, hard_delete_after, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, NULL, ?, ?, ?, ?)
            """,
            (
                target.target_owner_id,
                target.target_name,
                target.target_slug,
                row["description"],
                row["authentication_required"],
                "deleted" if target.deleted else "stopped",
                "deleted" if target.deleted else "stopped",
                row["deleted_at"],
                row["hard_delete_after"],
                row["created_at"],
                row["updated_at"],
            ),
        )
        if cursor.lastrowid is None:
            raise ArchiveImportError("target did not allocate an app identifier")
        return int(cursor.lastrowid)

    def _insert_versions(
        self,
        connection: sqlite3.Connection,
        target: AppTarget,
        target_app_id: int,
        block: Mapping[str, list[dict[str, object]]],
        version_ids: dict[int, int],
    ) -> None:
        for row in block["app_versions"]:
            if _positive_int(row["app_id"], "app id") != target.source_id:
                continue
            source_path = _text(row["source_relative_path"], "source path")
            relative = _replace_slug_path(
                source_path,
                "apps",
                target.source_slug,
                target.target_slug,
            )
            cursor = connection.execute(
                """
                INSERT INTO app_versions(
                    app_id, version_number, status, bundle_sha256,
                    manifest_json, sdk_version, source_relative_path,
                    created_by, created_at, environment_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '{}')
                """,
                (
                    target_app_id,
                    row["version_number"],
                    "preparation_required",
                    row["bundle_sha256"],
                    row["manifest_json"],
                    row["sdk_version"],
                    relative,
                    target.target_owner_id,
                    row["created_at"],
                ),
            )
            if cursor.lastrowid is None:
                raise ArchiveImportError("target did not allocate a version identifier")
            version_ids[_positive_int(row["id"], "version id")] = int(cursor.lastrowid)

    @staticmethod
    def _insert_deployments(
        connection: sqlite3.Connection,
        target: AppTarget,
        target_app_id: int,
        block: Mapping[str, list[dict[str, object]]],
        version_ids: Mapping[int, int],
    ) -> None:
        for row in block["deployments"]:
            if _positive_int(row["app_id"], "app id") != target.source_id:
                continue
            source_version = _positive_int(row["version_id"], "version id")
            connection.execute(
                """
                INSERT INTO deployments(
                    app_id, version_id, kind, status, error_code,
                    redacted_diagnostics, started_at, completed_at,
                    runtime_command_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    target_app_id,
                    version_ids[source_version],
                    row["kind"],
                    row["status"],
                    row["error_code"],
                    row["redacted_diagnostics"],
                    row["started_at"],
                    row["completed_at"],
                ),
            )

    @staticmethod
    def _insert_concepts(
        connection: sqlite3.Connection,
        target: AppTarget,
        target_app_id: int,
        block: Mapping[str, list[dict[str, object]]],
        concept_ids: dict[int, int],
    ) -> None:
        for row in block["dataset_concepts"]:
            if _positive_int(row["app_id"], "app id") != target.source_id:
                continue
            cursor = connection.execute(
                """
                INSERT INTO dataset_concepts(
                    app_id, name, current_version, created_at
                ) VALUES (?, ?, NULL, ?)
                """,
                (target_app_id, row["name"], row["created_at"]),
            )
            if cursor.lastrowid is None:
                raise ArchiveImportError("target did not allocate a concept identifier")
            source_concept_id = _positive_int(row["id"], "concept id")
            target_concept_id = int(cursor.lastrowid)
            concept_ids[source_concept_id] = target_concept_id
            for version in block["dataset_versions"]:
                if (
                    _positive_int(version["concept_id"], "concept id")
                    != source_concept_id
                ):
                    continue
                relative = _replace_slug_path(
                    _text(version["relative_path"], "dataset path"),
                    "apps",
                    target.source_slug,
                    target.target_slug,
                )
                connection.execute(
                    """
                    INSERT INTO dataset_versions(
                        concept_id, version_number, relative_path,
                        original_name, extension, sheet_name, sha256,
                        size_bytes, schema_json, uploaded_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_concept_id,
                        version["version_number"],
                        relative,
                        version["original_name"],
                        version["extension"],
                        version["sheet_name"],
                        version["sha256"],
                        version["size_bytes"],
                        version["schema_json"],
                        target.target_owner_id,
                        version["created_at"],
                    ),
                )
            connection.execute(
                """
                UPDATE dataset_concepts SET current_version = ?
                WHERE id = ?
                """,
                (row["current_version"], target_concept_id),
            )

    @staticmethod
    def _insert_app_users(
        connection: sqlite3.Connection,
        target: AppTarget,
        target_app_id: int,
        block: Mapping[str, list[dict[str, object]]],
        app_user_ids: dict[int, int],
    ) -> None:
        for row in block["app_users"]:
            if _positive_int(row["app_id"], "app id") != target.source_id:
                continue
            cursor = connection.execute(
                """
                INSERT INTO app_users(
                    app_id, username, email, password_hash, observations,
                    active, failed_login_count, failed_login_window_started_at,
                    deleted_at, created_at, updated_at, auth_version
                ) VALUES (?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?, ?)
                """,
                (
                    target_app_id,
                    row["username"],
                    row["email"],
                    row["password_hash"],
                    row["observations"],
                    row["active"],
                    row["deleted_at"],
                    row["created_at"],
                    row["updated_at"],
                    row["auth_version"],
                ),
            )
            if cursor.lastrowid is None:
                raise ArchiveImportError(
                    "target did not allocate an app-user identifier"
                )
            app_user_ids[_positive_int(row["id"], "app-user id")] = int(
                cursor.lastrowid
            )

    @staticmethod
    def _insert_attachments(
        connection: sqlite3.Connection,
        target: AppTarget,
        block: Mapping[str, list[dict[str, object]]],
        app_user_ids: Mapping[int, int],
        stage: Path,
        archive_path: Path,
    ) -> None:
        source_users = {
            _positive_int(row["id"], "app-user id")
            for row in block["app_users"]
            if _positive_int(row["app_id"], "app id") == target.source_id
        }
        for row in block["user_attachments"]:
            source_user = _positive_int(row["app_user_id"], "app-user id")
            if source_user not in source_users:
                continue
            target_user = app_user_ids[source_user]
            source_relative = _text(row["relative_path"], "attachment path")
            normalized = normalize_relative_path(source_relative)
            parts = PurePosixPath(normalized).parts
            expected = (
                "attachments",
                "apps",
                target.source_slug,
                "users",
                str(source_user),
            )
            if tuple(parts[:5]) != expected or len(parts) < 6:
                raise ArchiveImportError("archive attachment path is inconsistent")
            tail = parts[5:]
            target_relative = PurePosixPath(
                "attachments",
                "apps",
                target.target_slug,
                "users",
                str(target_user),
                *tail,
            ).as_posix()
            source_file = archive_path / "state" / Path(*parts)
            target_file = stage / Path(*PurePosixPath(target_relative).parts)
            if not source_file.is_file() or source_file.is_symlink():
                raise ArchiveImportError("archive attachment file is missing")
            target_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, target_file)
            connection.execute(
                """
                INSERT INTO user_attachments(
                    app_user_id, upload_name, relative_path, content_type,
                    sha256, size_bytes, uploaded_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    target_user,
                    row["upload_name"],
                    target_relative,
                    row["content_type"],
                    row["sha256"],
                    row["size_bytes"],
                    target.target_owner_id,
                    row["created_at"],
                ),
            )

    @staticmethod
    def _insert_notifications(
        connection: sqlite3.Connection,
        target: AppTarget,
        target_app_id: int,
        block: Mapping[str, list[dict[str, object]]],
    ) -> None:
        for row in block["notifications"]:
            if _positive_int(row["app_id"], "app id") != target.source_id:
                continue
            connection.execute(
                """
                INSERT INTO notifications(
                    app_id, failure_event_key, kind, status, recipient,
                    error, sent_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    target_app_id,
                    row["failure_event_key"],
                    row["kind"],
                    row["status"],
                    row["recipient"],
                    row["error"],
                    row["sent_at"],
                    row["created_at"],
                ),
            )

    @staticmethod
    def _insert_app_audit(
        connection: sqlite3.Connection,
        target: AppTarget,
        target_app_id: int,
        block: Mapping[str, list[dict[str, object]]],
    ) -> None:
        for row in block["audit_events"]:
            if row["target_type"] != "app" or str(row["target_id"]) != str(
                target.source_id
            ):
                continue
            connection.execute(
                """
                INSERT INTO audit_events(
                    actor_id, action, target_type, target_id, outcome,
                    details_json, created_at
                ) VALUES (?, ?, 'app', ?, ?, ?, ?)
                """,
                (
                    target.target_owner_id,
                    row["action"],
                    str(target_app_id),
                    row["outcome"],
                    row["details_json"],
                    row["created_at"],
                ),
            )

    @staticmethod
    def _publish(
        source: Path,
        destination: Path,
        moved: list[Path],
        after_switch: Callable[[str], None] | None,
    ) -> None:
        if destination.exists():
            raise ArchiveImportError(f"target path already exists: {destination.name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.replace(destination)
        moved.append(destination)
        if after_switch is not None:
            after_switch(destination.as_posix())

    @staticmethod
    def _record_import(
        connection: sqlite3.Connection,
        *,
        archive_id: str,
        archive_name: str,
        manifest_sha256: str,
        scope: ArchiveScope,
        requested_by: int | None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO archive_imports(
                archive_id, manifest_sha256, archive_name, scope,
                status, requested_by, details_json, completed_at
            ) VALUES (?, ?, ?, ?, 'completed', ?, '{}',
                      strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            """,
            (
                archive_id,
                manifest_sha256,
                archive_name,
                scope.value,
                requested_by,
            ),
        )


def _copy_tree(source: Path, destination: Path) -> None:
    if source.is_symlink():
        raise ArchiveImportError("archive source directory is a symlink")
    destination.mkdir(parents=True, exist_ok=False)
    for item in source.rglob("*"):
        relative = item.relative_to(source)
        target = destination / relative
        if item.is_symlink():
            raise ArchiveImportError("archive contains a symlink")
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
        else:
            raise ArchiveImportError("archive contains a special filesystem entry")


def _verify_tree(
    source: Path,
    destination: Path,
    *,
    allow_runtime: bool = False,
) -> None:
    if (
        not source.is_dir()
        or source.is_symlink()
        or not destination.is_dir()
        or destination.is_symlink()
    ):
        raise ArchiveImportError("final import directory verification failed")
    expected = {
        item.relative_to(source).as_posix(): item
        for item in source.rglob("*")
        if item.is_file()
    }
    actual = {
        item.relative_to(destination).as_posix(): item
        for item in destination.rglob("*")
        if item.is_file()
        and not (
            allow_runtime
            and item.relative_to(destination).parts
            and item.relative_to(destination).parts[0] == "runtime"
        )
    }
    if set(expected) != set(actual):
        raise ArchiveImportError("final import file-set verification failed")
    for relative, source_file in expected.items():
        target_file = actual[relative]
        if (
            target_file.is_symlink()
            or target_file.stat().st_size != source_file.stat().st_size
            or _sha256(target_file) != _sha256(source_file)
        ):
            raise ArchiveImportError(
                f"final import file verification failed: {relative}"
            )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _replace_slug_path(
    value: str, root: str, source_slug: str, target_slug: str
) -> str:
    try:
        normalized = normalize_relative_path(value)
    except PathSafetyError as exc:
        raise ArchiveImportError(f"archive record path is unsafe: {value}") from exc
    parts = PurePosixPath(normalized).parts
    if len(parts) < 3 or parts[:2] != (root, source_slug):
        raise ArchiveImportError("archive record path does not match selected app")
    return PurePosixPath(root, target_slug, *parts[2:]).as_posix()


def _positive_int(value: object, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ArchiveImportError(f"archive {name} is invalid")
    return value


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ArchiveImportError(f"archive {name} is invalid")
    return value
