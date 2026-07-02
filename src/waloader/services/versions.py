"""Immutable WALoader-native child app versions."""

from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from waloader.config import AppConfig
from waloader.db import AppRepository, Database
from waloader.services.authorization import AuthorizationService, Principal
from waloader.services.bundles import (
    BundleLimits,
    ParsedBundle,
    parse_bundle,
    reconstruct_bundle,
    validate_attachments,
)
from waloader.services.dependencies import DependencySummary, validate_dependencies
from waloader.services.dependency_approvals import DependencyApprovalService


class VersionError(RuntimeError):
    """Raised when an immutable candidate version cannot be created."""


@dataclass(frozen=True, slots=True)
class CandidateVersion:
    id: int
    app_id: int
    version_number: int
    version_dir: Path
    source_dir: Path
    entrypoint: Path
    environment_dir: Path
    manifest: dict[str, object]
    dependencies: DependencySummary


class AppVersionService:
    def __init__(self, database: Database, config: AppConfig) -> None:
        self.database = database
        self.config = config
        self.apps = AppRepository(database)
        self.authorization = AuthorizationService(database)
        self.limits = BundleLimits.from_config(config.uploads)

    def create_candidate(
        self,
        *,
        principal: Principal,
        app_id: int,
        bundle_payload: bytes,
        attachment_uploads: dict[str, bytes] | None = None,
    ) -> CandidateVersion:
        """Validate and atomically place an immutable candidate on disk."""
        self.authorization.require_app_owner(principal, app_id)
        app = self.apps.get(app_id)
        if app is None:
            raise VersionError("app does not exist")
        bundle = parse_bundle(bundle_payload, self.limits)
        attachments = validate_attachments(
            bundle,
            attachment_uploads or {},
            self.limits,
        )
        dependency_summary = validate_dependencies(
            bundle,
            self.config.dependencies_policy,
            approved_names=DependencyApprovalService(self.database).approved_names(),
        )

        version_id, version_number, relative_source = self._reserve_version(
            app_id=app_id,
            app_slug=app.slug,
            created_by=principal.user_id,
            bundle=bundle,
        )
        app_dir = self.config.paths.apps_dir / app.slug
        version_dir = app_dir / "versions" / f"{version_number:06d}"
        temporary_version = (
            self.config.paths.tmp_dir
            / f"version-{app.id}-{version_number}-{uuid.uuid4().hex}"
        )
        try:
            source_dir = temporary_version / "source"
            file_manifest = reconstruct_bundle(bundle, attachments, source_dir)
            temporary_version.mkdir(parents=True, exist_ok=True)
            (temporary_version / "uploaded_bundle.md").write_bytes(bundle.original)
            manifest = self._manifest(
                app_id=app_id,
                app_slug=app.slug,
                version_number=version_number,
                created_by=principal.user_id,
                bundle=bundle,
                files=file_manifest["files"],
                dependencies=dependency_summary,
            )
            (temporary_version / "manifest.json").write_text(
                json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            version_dir.parent.mkdir(parents=True, exist_ok=True)
            if version_dir.exists():
                raise VersionError("reserved version directory already exists")
            temporary_version.replace(version_dir)
            self._mark_prepared(
                version_id=version_id,
                manifest=manifest,
                relative_source=relative_source,
            )
        except BaseException:
            shutil.rmtree(temporary_version, ignore_errors=True)
            self._mark_failed(version_id)
            raise

        final_source = version_dir / "source"
        return CandidateVersion(
            id=version_id,
            app_id=app_id,
            version_number=version_number,
            version_dir=version_dir,
            source_dir=final_source,
            entrypoint=final_source / bundle.entrypoint,
            environment_dir=(
                app_dir / "runtime" / "versions" / f"{version_number:06d}" / ".venv"
            ),
            manifest=manifest,
            dependencies=dependency_summary,
        )

    def _reserve_version(
        self,
        *,
        app_id: int,
        app_slug: str,
        created_by: int,
        bundle: ParsedBundle,
    ) -> tuple[int, int, str]:
        with self.database.transaction(immediate=True) as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(version_number), 0) + 1 FROM app_versions "
                "WHERE app_id = ?",
                (app_id,),
            ).fetchone()
            version_number = int(row[0])
            relative_source = f"apps/{app_slug}/versions/{version_number:06d}/source"
            cursor = connection.execute(
                """
                INSERT INTO app_versions(
                    app_id, version_number, status, bundle_sha256, manifest_json,
                    sdk_version, source_relative_path, created_by
                ) VALUES (?, ?, 'staging', ?, '{}', '0.1', ?, ?)
                """,
                (
                    app_id,
                    version_number,
                    bundle.upload_sha256,
                    relative_source,
                    created_by,
                ),
            )
            Database.touch_state(connection)
            version_id = cursor.lastrowid
        if version_id is None:
            raise VersionError("database did not allocate a version identifier")
        return int(version_id), version_number, relative_source

    def _mark_prepared(
        self,
        *,
        version_id: int,
        manifest: dict[str, object],
        relative_source: str,
    ) -> None:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE app_versions
                SET status = 'prepared', manifest_json = ?, source_relative_path = ?
                WHERE id = ?
                """,
                (
                    json.dumps(manifest, separators=(",", ":"), sort_keys=True),
                    relative_source,
                    version_id,
                ),
            )
            Database.touch_state(connection)

    def _mark_failed(self, version_id: int) -> None:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                "UPDATE app_versions SET status = 'bundle_failed' WHERE id = ?",
                (version_id,),
            )
            Database.touch_state(connection)

    @staticmethod
    def _manifest(
        *,
        app_id: int,
        app_slug: str,
        version_number: int,
        created_by: int,
        bundle: ParsedBundle,
        files: object,
        dependencies: DependencySummary,
    ) -> dict[str, object]:
        value: dict[str, object] = {
            "manifest_version": 1,
            "bundle_format_version": bundle.format_version,
            "app_id": app_id,
            "app_slug": app_slug,
            "version_number": version_number,
            "entrypoint": bundle.entrypoint,
            "upload_sha256": bundle.upload_sha256,
            "created_by": created_by,
            "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "sdk_version": "0.1",
            "dependencies": {
                "names": list(dependencies.names),
                "has_pyproject": dependencies.has_pyproject,
                "has_lock": dependencies.has_lock,
            },
            "files": files,
        }
        canonical = json.dumps(value, separators=(",", ":"), sort_keys=True).encode()
        value["manifest_sha256"] = hashlib.sha256(canonical).hexdigest()
        return value
