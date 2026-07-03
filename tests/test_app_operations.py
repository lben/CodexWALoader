from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.services.app_operations import AppOperationError, AppOperationService
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.health import HealthResult


class FakeProcesses:
    def __init__(self) -> None:
        self.running = False
        self.version_id: int | None = None
        self.starts: list[dict[str, object]] = []
        self.stops = 0
        self.marked = 0

    def get(self, _app_id: int) -> object | None:
        return SimpleNamespace(version_id=self.version_id) if self.running else None

    def start(self, **kwargs: object) -> None:
        self.starts.append(kwargs)
        self.version_id = int(kwargs["version_id"])
        self.running = True

    def stop(self, _app_id: int, *, timeout: float) -> None:
        del timeout
        self.stops += 1
        self.running = False

    def mark_running(self, _app_id: int) -> None:
        self.marked += 1


class Healthy:
    @staticmethod
    def check(_app_id: int, **_kwargs: object) -> HealthResult:
        return HealthResult(True, True, True, True, "")


class FakeCaddy:
    validated = 0
    reloaded = 0

    def validate(self) -> None:
        self.validated += 1

    def reload(self) -> None:
        self.reloaded += 1


def setup(
    tmp_path: Path,
) -> tuple[Database, object, Principal, Principal, int, FakeProcesses]:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    users = UserRepository(database)
    owner = users.create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    other = users.create(
        username="other",
        email="other@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    app = AppRepository(database).create(
        owner_id=owner.id,
        name="Sample",
        slug="sample",
        authentication_required=True,
    )
    source = config.paths.apps_dir / "sample/versions/000001/source"
    source.mkdir(parents=True)
    (source / "app.py").write_text("print('app')\n")
    runtime = config.paths.apps_dir / "sample/runtime/versions/000001"
    python = runtime / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("python\n")
    with database.transaction(immediate=True) as connection:
        cursor = connection.execute(
            """
            INSERT INTO app_versions(
                app_id, version_number, status, bundle_sha256, manifest_json,
                sdk_version, source_relative_path, created_by
            ) VALUES (?, 1, 'deployed', 'hash', ?, '0.1',
                      'apps/sample/versions/000001/source', ?)
            """,
            (app.id, json.dumps({"entrypoint": "app.py"}), owner.id),
        )
        connection.execute(
            """
            UPDATE apps SET current_version = 1, allocated_port = 8601,
                observed_state = 'stopped', desired_state = 'stopped'
            WHERE id = ?
            """,
            (app.id,),
        )
    processes = FakeProcesses()
    return (
        database,
        config,
        Principal(owner.id, Role.APP_OWNER),
        Principal(other.id, Role.APP_OWNER),
        int(cursor.lastrowid),
        processes,
    )


def test_owner_inspection_resume_stop_and_redacted_logs(tmp_path: Path) -> None:
    database, config, owner, other, _version_id, processes = setup(tmp_path)
    app_id = AppRepository(database).get_by_slug("sample").id  # type: ignore[union-attr]
    service = AppOperationService(
        database,
        config,  # type: ignore[arg-type]
        current_platform(),
        processes=processes,  # type: ignore[arg-type]
        health=Healthy(),  # type: ignore[arg-type]
        caddy=FakeCaddy(),  # type: ignore[arg-type]
    )
    assert service.list_apps(owner)[0].slug == "sample"
    with pytest.raises(AuthorizationError):
        service.get(other, app_id)
    assert service.versions(owner, app_id)[0].version_number == 1
    url = service.resume(owner, app_id)
    assert url == "http://localhost:8601"
    command = list(processes.starts[0]["command"])
    assert any(str(item).endswith("waloader_gate.py") for item in command)
    assert processes.marked == 1
    assert service.resume(owner, app_id) == url
    assert len(processes.starts) == 1
    service.stop(owner, app_id)
    assert processes.stops == 1

    log = config.paths.logs_dir / "apps/sample/000001/runtime.log"  # type: ignore[attr-defined]
    log.parent.mkdir(parents=True)
    log.write_text("https://user:secret@example.test/a?token=hidden\n")
    redacted = service.read_log(owner, app_id)
    assert "secret" not in redacted
    assert "hidden" not in redacted
    assert "[REDACTED]" in redacted


def test_resume_requires_retained_environment(tmp_path: Path) -> None:
    database, config, owner, _other, _version_id, processes = setup(tmp_path)
    app = AppRepository(database).get_by_slug("sample")
    assert app is not None
    python = config.paths.apps_dir / "sample/runtime/versions/000001/.venv/bin/python"  # type: ignore[attr-defined]
    python.unlink()
    service = AppOperationService(
        database,
        config,  # type: ignore[arg-type]
        current_platform(),
        processes=processes,  # type: ignore[arg-type]
    )
    with pytest.raises(AppOperationError, match="environment is missing"):
        service.resume(owner, app.id)
