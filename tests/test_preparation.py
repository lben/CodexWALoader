from __future__ import annotations

import json
from pathlib import Path

import pytest

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.services.authorization import Principal
from waloader.services.preparation import CandidatePreparationService
from waloader.services.uv import (
    CommandResult,
    PreparedEnvironment,
    UvError,
    UvService,
)


class SuccessfulUv(UvService):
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
        environment_dir.mkdir(parents=True)
        working = environment_dir.parent / "build-source"
        working.mkdir()
        return PreparedEnvironment(
            environment_dir=environment_dir,
            python=environment_dir / "bin/python",
            working_source_dir=working,
            lock_generated=True,
            tests_run=run_tests,
            results=(CommandResult(("uv", "sync"), 0, "", ""),),
        )


class FailingUv(SuccessfulUv):
    def prepare_candidate(
        self,
        *,
        source_dir: Path,
        environment_dir: Path,
        sdk_project_dir: Path,
        run_tests: bool = True,
        timeout: float = 600,
    ) -> PreparedEnvironment:
        del source_dir, environment_dir, sdk_project_dir, run_tests, timeout
        raise UvError("install failed with redacted diagnostics")


def _setup(tmp_path: Path) -> tuple[Database, object, Principal]:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    owner = UserRepository(database).create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    AppRepository(database).create(
        owner_id=owner.id,
        name="Sample",
        slug="sample",
    )
    return database, config, Principal(owner.id, Role.APP_OWNER)


def _bundle() -> bytes:
    return (
        b"````waloader-metadata\n"
        b'{"format_version":1,"entrypoint":"app.py"}\n'
        b"````\n"
        b"````waloader-file\n"
        b'{"path":"app.py"}\n'
        b"print('sample')\n"
        b"````\n"
    )


def test_candidate_preparation_records_environment(tmp_path: Path) -> None:
    database, config, principal = _setup(tmp_path)
    uv = SuccessfulUv(config, current_platform())
    service = CandidatePreparationService(
        database,
        config,
        current_platform(),
        uv_service=uv,
    )
    result = service.prepare(
        principal=principal,
        app_id=1,
        bundle_payload=_bundle(),
        sdk_project_dir=Path("sdk"),
    )
    metadata = json.loads(
        (result.version.environment_dir.parent / "environment.json").read_text()
    )
    assert metadata["tests_run"] is True
    assert metadata["commands"] == [["uv", "sync"]]
    with database.connect() as connection:
        row = connection.execute(
            "SELECT status, environment_json FROM app_versions WHERE id = ?",
            (result.version.id,),
        ).fetchone()
    assert row["status"] == "ready"
    assert json.loads(row["environment_json"]) == metadata


def test_candidate_preparation_records_redacted_failure(tmp_path: Path) -> None:
    database, config, principal = _setup(tmp_path)
    service = CandidatePreparationService(
        database,
        config,
        current_platform(),
        uv_service=FailingUv(config, current_platform()),
    )
    with pytest.raises(UvError, match="install failed"):
        service.prepare(
            principal=principal,
            app_id=1,
            bundle_payload=_bundle(),
            sdk_project_dir=Path("sdk"),
        )
    with database.connect() as connection:
        row = connection.execute(
            "SELECT status, environment_json FROM app_versions"
        ).fetchone()
    assert row["status"] == "preparation_failed"
    assert json.loads(row["environment_json"])["error"] == (
        "install failed with redacted diagnostics"
    )
