"""Portable installation and child-app migration over verified archives."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path, PurePosixPath

from waloader.config import AppConfig
from waloader.db import AuditRepository, Database
from waloader.domain import (
    ArchiveConflict,
    ArchivePurpose,
    ArchiveScope,
    ArchiveSelection,
)
from waloader.paths import PathSafetyError, normalize_relative_path
from waloader.platform import PlatformAdapter
from waloader.services.archive_imports import AppTarget
from waloader.services.archive_records import read_records, record_block
from waloader.services.authorization import AuthorizationService, Principal
from waloader.services.backups import (
    BackupInfo,
    BackupService,
    RestorePlan,
    RestoreService,
)
from waloader.services.ports import PortAllocator
from waloader.services.uv import UvService


class MigrationError(RuntimeError):
    """Raised when a requested portable migration is invalid."""


class MigrationService:
    """Admin-authorized migration commands composed from archive services."""

    def __init__(
        self,
        database: Database,
        config: AppConfig,
        platform: PlatformAdapter,
        *,
        sdk_project_dir: Path | None,
        backups: BackupService | None = None,
        restores: RestoreService | None = None,
        ports: PortAllocator | None = None,
        uv_service: UvService | None = None,
    ) -> None:
        self.database = database
        self.config = config
        self.sdk_project_dir = sdk_project_dir
        self.backups = backups or BackupService(database, config)
        self.restores = restores or RestoreService(database, config)
        self.ports = ports or PortAllocator(database, config.ports, platform)
        self.uv = uv_service or UvService(config, platform)
        self.authorization = AuthorizationService(database)
        self.audit = AuditRepository(database)

    def export_installation(
        self,
        principal: Principal,
        *,
        name: str | None = None,
    ) -> BackupInfo:
        self.authorization.require_admin(principal)
        info = self.backups.create(
            name=name,
            selection=ArchiveSelection(ArchiveScope.FULL),
            purpose=ArchivePurpose.MIGRATION,
        )
        self._audit(
            principal,
            "migration.installation.export",
            info,
        )
        return info

    def export_apps(
        self,
        principal: Principal,
        *,
        app_slugs: Sequence[str] = (),
        app_ids: Sequence[int] = (),
        all_apps: bool = False,
        include_data: bool = False,
        name: str | None = None,
    ) -> BackupInfo:
        self.authorization.require_admin(principal)
        scope = ArchiveScope.APPS_WITH_DATA if include_data else ArchiveScope.APPS
        resolved_slugs = self._resolve_app_ids(app_ids)
        try:
            selection = ArchiveSelection(
                scope,
                (*app_slugs, *resolved_slugs),
                all_apps=all_apps,
            )
        except ValueError as exc:
            raise MigrationError(str(exc)) from exc
        info = self.backups.create(
            name=name,
            selection=selection,
            purpose=ArchivePurpose.MIGRATION,
        )
        self._audit(principal, "migration.apps.export", info)
        return info

    def _resolve_app_ids(self, app_ids: Sequence[int]) -> tuple[str, ...]:
        if not app_ids:
            return ()
        if any(
            not isinstance(app_id, int) or isinstance(app_id, bool) or app_id <= 0
            for app_id in app_ids
        ):
            raise MigrationError("app IDs must be positive integers")
        if len(set(app_ids)) != len(app_ids):
            raise MigrationError("app IDs must be unique")
        placeholders = ",".join("?" for _value in app_ids)
        with self.database.connect() as connection:
            rows = connection.execute(
                f"SELECT id, slug FROM apps WHERE id IN ({placeholders})",
                tuple(app_ids),
            ).fetchall()
        by_id = {int(row["id"]): str(row["slug"]) for row in rows}
        missing = [str(app_id) for app_id in app_ids if app_id not in by_id]
        if missing:
            raise MigrationError(f"unknown app ID: {', '.join(missing)}")
        return tuple(by_id[app_id] for app_id in app_ids)

    def verify_installation(
        self,
        principal: Principal,
        name: str,
    ) -> BackupInfo:
        self.authorization.require_admin(principal)
        info = self._require_installation_archive(name)
        self._audit(principal, "migration.installation.verify", info)
        return info

    def verify_apps(self, principal: Principal, name: str) -> BackupInfo:
        self.authorization.require_admin(principal)
        info = self._require_app_archive(name)
        self._audit(principal, "migration.apps.verify", info)
        return info

    def plan_installation(
        self,
        principal: Principal,
        name: str,
    ) -> RestorePlan:
        self.authorization.require_admin(principal)
        info = self._require_installation_archive(name)
        plan = self.restores.plan(info.name)
        target_count = self._target_app_count()
        if target_count and plan.import_plan is not None:
            plan = replace(
                plan,
                import_plan=replace(
                    plan.import_plan,
                    conflicts=(
                        *plan.import_plan.conflicts,
                        ArchiveConflict(
                            "target-apps",
                            "whole-installation",
                            str(target_count),
                            "use-clean-target-with-no-child-apps",
                        ),
                    ),
                ),
            )
        self._audit(principal, "migration.installation.plan", info)
        return plan

    def plan_apps(
        self,
        principal: Principal,
        name: str,
        *,
        owner_map: Mapping[str, str] | None = None,
        slug_map: Mapping[str, str] | None = None,
        name_map: Mapping[str, str] | None = None,
    ) -> RestorePlan:
        self.authorization.require_admin(principal)
        info = self._require_app_archive(name)
        plan = self.restores.plan(
            info.name,
            owner_map=owner_map,
            slug_map=slug_map,
            name_map=name_map,
        )
        owner_conflicts = self._explicit_owner_conflicts(info, owner_map)
        if owner_conflicts and plan.import_plan is not None:
            plan = replace(
                plan,
                import_plan=replace(
                    plan.import_plan,
                    conflicts=(*plan.import_plan.conflicts, *owner_conflicts),
                ),
            )
        self._audit(principal, "migration.apps.plan", info)
        return plan

    def import_installation(
        self,
        principal: Principal,
        name: str,
        *,
        confirmed: bool,
        prepare: bool = False,
    ) -> RestorePlan:
        self.authorization.require_admin(principal)
        info = self._require_installation_archive(name)
        preview = self.restores.plan(info.name)
        if preview.import_plan is not None and any(
            conflict.kind == "duplicate-import"
            for conflict in preview.import_plan.conflicts
        ):
            raise MigrationError("duplicate-import: archive was already imported")
        self._require_clean_target()

        def finalize_import() -> None:
            if prepare:
                self._prepare_full_installation()
            self._audit_after_full_import("migration.installation.import", info)

        plan = self.restores.apply(
            info.name,
            confirmed=confirmed,
            port_allocator=self.ports,
            prepare_full=finalize_import,
        )
        return plan

    def import_apps(
        self,
        principal: Principal,
        name: str,
        *,
        confirmed: bool,
        owner_map: Mapping[str, str] | None = None,
        slug_map: Mapping[str, str] | None = None,
        name_map: Mapping[str, str] | None = None,
        prepare: bool = False,
    ) -> RestorePlan:
        self.authorization.require_admin(principal)
        info = self._require_app_archive(name)
        owner_conflicts = self._explicit_owner_conflicts(info, owner_map)
        if owner_conflicts:
            required = ", ".join(item.source_value for item in owner_conflicts)
            raise MigrationError(
                f"explicit target owner mapping is required for: {required}"
            )
        preview = self.restores.plan(
            info.name,
            owner_map=owner_map,
            slug_map=slug_map,
            name_map=name_map,
        )
        if preview.import_plan is not None and any(
            conflict.kind == "duplicate-import"
            for conflict in preview.import_plan.conflicts
        ):
            raise MigrationError("duplicate-import: archive was already imported")
        plan = self.restores.apply(
            info.name,
            confirmed=confirmed,
            owner_map=owner_map,
            slug_map=slug_map,
            name_map=name_map,
            port_allocator=self.ports,
            prepare_app=self._prepare_app if prepare else None,
        )
        self._audit(principal, "migration.apps.import", info)
        return plan

    def _require_installation_archive(self, name: str) -> BackupInfo:
        info = self.backups.verify(name)
        if (
            info.format_version < 2
            or info.purpose is not ArchivePurpose.MIGRATION
            or info.scope is not ArchiveScope.FULL
        ):
            raise MigrationError(
                "installation migration requires a format-v2 full migration archive"
            )
        return info

    def _explicit_owner_conflicts(
        self,
        info: BackupInfo,
        owner_map: Mapping[str, str] | None,
    ) -> tuple[ArchiveConflict, ...]:
        records = read_records(
            info.path / "state" / "records.json",
            expected_scope=info.scope,
            max_rows=self.config.archives.max_record_rows,
        )
        block = record_block(records, "apps")
        mapped = {source.casefold() for source in (owner_map or {})}
        owners = sorted(
            {
                str(row["username"])
                for row in block["owners"]
                if str(row["username"]).casefold() not in mapped
            },
            key=str.casefold,
        )
        return tuple(
            ArchiveConflict(
                "owner-map-required",
                owner,
                "",
                "select-target-owner-with-owner-map",
            )
            for owner in owners
        )

    def _require_app_archive(self, name: str) -> BackupInfo:
        info = self.backups.verify(name)
        if (
            info.format_version < 2
            or info.purpose is not ArchivePurpose.MIGRATION
            or info.scope not in {ArchiveScope.APPS, ArchiveScope.APPS_WITH_DATA}
        ):
            raise MigrationError(
                "app migration requires a format-v2 app migration archive"
            )
        return info

    def _require_clean_target(self) -> None:
        app_count = self._target_app_count()
        if app_count:
            raise MigrationError(
                "whole-installation migration requires a target with no child apps"
            )

    def _target_app_count(self) -> int:
        with self.database.connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM apps").fetchone()[0])

    def _prepare_app(
        self,
        target: AppTarget,
        app_destination: Path,
        block: Mapping[str, list[dict[str, object]]],
    ) -> Mapping[int, Mapping[str, object]]:
        source_app = next(
            (
                row
                for row in block["apps"]
                if _positive_int(row.get("id"), "app id") == target.source_id
            ),
            None,
        )
        if source_app is None:
            raise MigrationError("archive app record is missing")
        current = source_app.get("current_version")
        if current is None:
            return {}
        version = next(
            (
                row
                for row in block["app_versions"]
                if _positive_int(row.get("app_id"), "version app id")
                == target.source_id
                and _positive_int(row.get("version_number"), "version number")
                == _positive_int(current, "current version")
            ),
            None,
        )
        if version is None:
            raise MigrationError("archive current app version is missing")
        source_id = _positive_int(version.get("id"), "version id")
        source_dir = _target_source_path(
            app_destination,
            target.source_slug,
            version.get("source_relative_path"),
        )
        metadata = self._prepare_version(
            app_destination,
            _positive_int(current, "current version"),
            source_dir,
        )
        return {source_id: metadata}

    def _prepare_full_installation(self) -> None:
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT av.id, a.slug, a.current_version, av.source_relative_path
                FROM apps AS a
                JOIN app_versions AS av
                  ON av.app_id = a.id AND av.version_number = a.current_version
                WHERE a.deleted_at IS NULL AND a.current_version IS NOT NULL
                ORDER BY a.id
                """
            ).fetchall()
        for row in rows:
            slug = str(row["slug"])
            app_destination = self.config.paths.apps_dir / slug
            source_dir = self.config.paths.data_dir / _portable_path(
                row["source_relative_path"],
                "version source path",
            )
            metadata = self._prepare_version(
                app_destination,
                _positive_int(row["current_version"], "current version"),
                source_dir,
            )
            with self.database.transaction(immediate=True) as connection:
                connection.execute(
                    """
                    UPDATE app_versions
                    SET status = 'ready', environment_json = ?
                    WHERE id = ?
                    """,
                    (
                        json.dumps(metadata, separators=(",", ":"), sort_keys=True),
                        int(row["id"]),
                    ),
                )
                Database.touch_state(connection)

    def _prepare_version(
        self,
        app_destination: Path,
        version_number: int,
        source_dir: Path,
    ) -> dict[str, object]:
        if not source_dir.is_dir() or source_dir.is_symlink():
            raise MigrationError("imported current-version source is missing")
        if self.sdk_project_dir is None:
            raise MigrationError("the WALoader SDK project is required for preparation")
        runtime = app_destination / "runtime" / "versions" / f"{version_number:06d}"
        prepared = self.uv.prepare_candidate(
            source_dir=source_dir,
            environment_dir=runtime / ".venv",
            sdk_project_dir=self.sdk_project_dir,
            run_tests=True,
        )
        metadata: dict[str, object] = {
            "prepared_after_import": True,
            "lock_generated": prepared.lock_generated,
            "tests_run": prepared.tests_run,
        }
        (runtime / "environment.json").write_text(
            json.dumps(metadata, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return metadata

    def _audit(
        self,
        principal: Principal,
        action: str,
        info: BackupInfo,
    ) -> None:
        self.audit.record(
            actor_id=principal.user_id,
            action=action,
            target_type="archive",
            target_id=info.name,
            outcome="success",
            details={
                "archive_id": info.archive_id,
                "scope": info.scope.value,
                "selected_apps": list(info.selected_apps),
            },
        )

    def _audit_after_full_import(self, action: str, info: BackupInfo) -> None:
        self.audit.record(
            action=action,
            target_type="archive",
            target_id=info.name,
            outcome="success",
            details={
                "archive_id": info.archive_id,
                "scope": info.scope.value,
                "target_authorized_before_replacement": True,
            },
        )


def _target_source_path(
    app_destination: Path,
    source_slug: str,
    raw_path: object,
) -> Path:
    portable = _portable_path(raw_path, "version source path")
    parts = PurePosixPath(portable).parts
    if parts[:2] != ("apps", source_slug) or len(parts) < 3:
        raise MigrationError("archive version source does not belong to its app")
    return app_destination.joinpath(*parts[2:])


def _portable_path(value: object, label: str) -> Path:
    if not isinstance(value, str):
        raise MigrationError(f"{label} is invalid")
    try:
        normalized = normalize_relative_path(value)
    except PathSafetyError as exc:
        raise MigrationError(f"{label} is unsafe") from exc
    return Path(*PurePosixPath(normalized).parts)


def _positive_int(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise MigrationError(f"{label} is invalid")
    return value
