"""Bundle-to-tested-candidate orchestration before runtime deployment."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from waloader.config import AppConfig
from waloader.db import Database
from waloader.platform import PlatformAdapter
from waloader.services.authorization import Principal
from waloader.services.uv import PreparedEnvironment, UvError, UvService
from waloader.services.versions import AppVersionService, CandidateVersion


@dataclass(frozen=True, slots=True)
class PreparedCandidate:
    version: CandidateVersion
    environment: PreparedEnvironment


class CandidatePreparationService:
    """Reusable validation, reconstruction, install, and test preparation."""

    def __init__(
        self,
        database: Database,
        config: AppConfig,
        platform: PlatformAdapter,
        *,
        uv_service: UvService | None = None,
    ) -> None:
        self.database = database
        self.versions = AppVersionService(database, config)
        self.uv = uv_service or UvService(config, platform)

    def prepare(
        self,
        *,
        principal: Principal,
        app_id: int,
        bundle_payload: bytes,
        sdk_project_dir: Path,
        attachment_uploads: dict[str, bytes] | None = None,
        run_tests: bool = True,
    ) -> PreparedCandidate:
        candidate = self.versions.create_candidate(
            principal=principal,
            app_id=app_id,
            bundle_payload=bundle_payload,
            attachment_uploads=attachment_uploads,
        )
        self._set_status(candidate.id, "installing")
        try:
            environment = self.uv.prepare_candidate(
                source_dir=candidate.source_dir,
                environment_dir=candidate.environment_dir,
                sdk_project_dir=sdk_project_dir,
                run_tests=run_tests,
            )
        except UvError as exc:
            self._set_status(
                candidate.id,
                "preparation_failed",
                {"error": str(exc)},
            )
            raise
        environment_metadata: dict[str, object] = {
            "environment": str(environment.environment_dir),
            "working_source": str(environment.working_source_dir),
            "lock_generated": environment.lock_generated,
            "tests_run": environment.tests_run,
            "commands": [list(result.command) for result in environment.results],
        }
        metadata_path = candidate.environment_dir.parent / "environment.json"
        metadata_path.parent.mkdir(parents=True, exist_ok=True)
        metadata_path.write_text(
            json.dumps(environment_metadata, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        self._set_status(
            candidate.id,
            "ready",
            environment_metadata,
        )
        return PreparedCandidate(version=candidate, environment=environment)

    def _set_status(
        self,
        version_id: int,
        status: str,
        environment: dict[str, object] | None = None,
    ) -> None:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                "UPDATE app_versions SET status = ?, environment_json = ? WHERE id = ?",
                (
                    status,
                    json.dumps(
                        environment or {},
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                    version_id,
                ),
            )
            Database.touch_state(connection)
