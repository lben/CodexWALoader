from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from waloader.config import AppConfig, load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.runtime import (
    RuntimeCommand,
    RuntimeCommandError,
    RuntimeCommandUnavailable,
)
from waloader.runtime.supervisor import WALoaderSupervisor
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.controller_requests import ControllerRequestService
from waloader.services.deployments import DeploymentResult
from waloader.services.maintenance import MaintenanceResult


def setup_runtime(
    tmp_path: Path,
) -> tuple[
    Database,
    AppConfig,
    Principal,
    Principal,
    Principal,
    int,
    WALoaderSupervisor,
]:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    config = replace(
        config,
        runtime=replace(
            config.runtime,
            command_poll_seconds=0.01,
            command_timeout_seconds=2.0,
        ),
    )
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
    admin = users.create(
        username="admin",
        email="admin@example.test",
        role=Role.ADMIN,
        password_hash="hash",
    )
    app = AppRepository(database).create(
        owner_id=owner.id,
        name="Sample",
        slug="sample",
    )
    supervisor = WALoaderSupervisor(
        database,
        config,
        current_platform(),
        config_path=None,
    )
    supervisor.controller.maintenance = None
    supervisor.controller.notifications = None
    return (
        database,
        config,
        Principal(owner.id, Role.APP_OWNER),
        Principal(other.id, Role.APP_OWNER),
        Principal(admin.id, Role.ADMIN),
        app.id,
        supervisor,
    )


def run_controller(
    supervisor: WALoaderSupervisor,
) -> tuple[threading.Event, list[BaseException], threading.Thread]:
    stopped = threading.Event()
    failures: list[BaseException] = []

    def loop() -> None:
        try:
            while not stopped.is_set():
                supervisor.controller.run_once()
                time.sleep(0.005)
        except BaseException as exc:
            failures.append(exc)

    supervisor.controller.start()
    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return stopped, failures, thread


def stop_controller(
    supervisor: WALoaderSupervisor,
    stopped: threading.Event,
    failures: list[BaseException],
    thread: threading.Thread,
) -> None:
    stopped.set()
    thread.join(timeout=2)
    supervisor.controller.close()
    assert not thread.is_alive()
    assert failures == []


def test_requests_require_live_controller_and_owner_scope(tmp_path: Path) -> None:
    database, config, owner, other, _admin, app_id, _supervisor = setup_runtime(
        tmp_path
    )
    requests = ControllerRequestService(database, config)
    with pytest.raises(RuntimeCommandUnavailable, match="waloader serve"):
        requests.stop(owner, app_id)
    with pytest.raises(AuthorizationError, match="app-owner"):
        requests.stop(other, app_id)
    with database.connect() as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM runtime_commands").fetchone()[0]
            == 0
        )


def test_stop_is_queued_and_only_controller_applies_state(tmp_path: Path) -> None:
    database, config, owner, _other, _admin, app_id, supervisor = setup_runtime(
        tmp_path
    )
    stopped, failures, thread = run_controller(supervisor)
    try:
        ControllerRequestService(database, config).stop(owner, app_id)
    finally:
        stop_controller(supervisor, stopped, failures, thread)
    with database.connect() as connection:
        app = connection.execute(
            "SELECT desired_state, observed_state FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()
        command = connection.execute(
            "SELECT command, status, requested_by FROM runtime_commands"
        ).fetchone()
    assert tuple(app) == ("stopped", "stopped")
    assert tuple(command) == ("app.stop", "completed", owner.user_id)


def test_deploy_uploads_are_staged_consumed_and_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database, config, owner, _other, _admin, app_id, supervisor = setup_runtime(
        tmp_path
    )
    seen: dict[str, Any] = {}

    class FakeDeployments:
        @staticmethod
        def result_for_command(_command_id: int) -> None:
            return None

        def deploy(self, **kwargs: object) -> DeploymentResult:
            seen.update(kwargs)
            return DeploymentResult(
                deployment_id=11,
                app_id=app_id,
                version_id=12,
                version_number=1,
                port=8601,
                url="http://localhost:8601",
                rolled_back=False,
            )

    monkeypatch.setattr(supervisor, "deployments", FakeDeployments())
    stopped, failures, thread = run_controller(supervisor)
    try:
        result = ControllerRequestService(database, config).deploy(
            principal=owner,
            app_id=app_id,
            bundle_payload=b"bundle bytes",
            sdk_project_dir=Path("ignored-by-client"),
            attachment_uploads={"fixture.bin": b"attachment bytes"},
            kind="create",
        )
    finally:
        stop_controller(supervisor, stopped, failures, thread)
    assert result.url == "http://localhost:8601"
    assert seen["bundle_payload"] == b"bundle bytes"
    assert seen["attachment_uploads"] == {"fixture.bin": b"attachment bytes"}
    staging_root = config.paths.tmp_dir / "runtime-commands"  # type: ignore[attr-defined]
    assert not staging_root.exists() or not tuple(staging_root.iterdir())


def test_hard_delete_command_survives_target_cascade(tmp_path: Path) -> None:
    database, config, _owner, _other, admin, app_id, supervisor = setup_runtime(
        tmp_path
    )
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            UPDATE apps
            SET desired_state = 'deleted', observed_state = 'deleted',
                deleted_at = '2026-01-01T00:00:00Z',
                hard_delete_after = '2026-01-01T00:00:00Z'
            WHERE id = ?
            """,
            (app_id,),
        )
    stopped, failures, thread = run_controller(supervisor)
    try:
        assert ControllerRequestService(database, config).hard_delete(
            principal=admin,
            app_id=app_id,
            confirmed=True,
        )
    finally:
        stop_controller(supervisor, stopped, failures, thread)
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT 1 FROM apps WHERE id = ?",
                (app_id,),
            ).fetchone()
            is None
        )
        command = connection.execute(
            "SELECT app_id, status FROM runtime_commands "
            "WHERE command = 'app.hard_delete'"
        ).fetchone()
    assert tuple(command) == (None, "completed")


def test_request_facade_maps_every_controller_operation(tmp_path: Path) -> None:
    database, config, owner, _other, admin, app_id, _supervisor = setup_runtime(
        tmp_path
    )
    requests = ControllerRequestService(database, config)
    seen: list[tuple[str, int | None, dict[str, object] | None]] = []

    class FakeCommands:
        current = ""

        def enqueue(self, **kwargs: object) -> int:
            self.current = str(kwargs["command"])
            seen.append(
                (
                    self.current,
                    kwargs.get("app_id"),  # type: ignore[arg-type]
                    kwargs.get("payload"),  # type: ignore[arg-type]
                )
            )
            assert kwargs["require_live_controller"] is True
            return len(seen)

        def wait(self, *_args: object, **_kwargs: object) -> dict[str, object]:
            return {
                "app.resume": {"url": "http://resume"},
                "app.restart": {"url": "http://restart"},
                "reconcile": {"1": "stopped"},
                "app.soft_delete": {"deleted": True},
                "app.restore": {"restored": True},
                "app.hard_delete": {"deleted": True},
                "maintenance.run": {"ran": True},
            }[self.current]

    requests.commands = FakeCommands()  # type: ignore[assignment]
    assert requests.resume(owner, app_id) == "http://resume"
    assert requests.restart(owner, app_id) == "http://restart"
    assert requests.reconcile(admin) == {"1": "stopped"}
    requests.soft_delete(principal=owner, app_id=app_id, confirmed=True)
    requests.restore(principal=owner, app_id=app_id, confirmed=True)
    assert requests.hard_delete(principal=admin, app_id=app_id, confirmed=True)
    assert requests.run_maintenance(admin) == {"ran": True}
    assert [item[0] for item in seen] == [
        "app.resume",
        "app.restart",
        "reconcile",
        "app.soft_delete",
        "app.restore",
        "app.hard_delete",
        "maintenance.run",
    ]


def test_request_upload_limits_are_checked_before_staging(tmp_path: Path) -> None:
    database, config, owner, _other, _admin, app_id, _supervisor = setup_runtime(
        tmp_path
    )
    limited = replace(
        config,
        uploads=replace(
            config.uploads,
            max_markdown_bundle_mb=1,
            max_bundle_attachments=1,
            max_bundle_attachment_mb=1,
            max_bundle_attachment_total_mb=1,
        ),
    )
    requests = ControllerRequestService(database, limited)
    with pytest.raises(RuntimeCommandError, match="Markdown bundle"):
        requests.deploy(
            principal=owner,
            app_id=app_id,
            bundle_payload=b"x" * (1024 * 1024 + 1),
            sdk_project_dir=Path("ignored"),
        )
    with pytest.raises(RuntimeCommandError, match="too many"):
        requests.deploy(
            principal=owner,
            app_id=app_id,
            bundle_payload=b"bundle",
            sdk_project_dir=Path("ignored"),
            attachment_uploads={"one": b"1", "two": b"2"},
        )
    with pytest.raises(RuntimeCommandError, match="attachment exceeds"):
        requests.deploy(
            principal=owner,
            app_id=app_id,
            bundle_payload=b"bundle",
            sdk_project_dir=Path("ignored"),
            attachment_uploads={"one": b"x" * (1024 * 1024 + 1)},
        )


def test_supervisor_handlers_cover_authorized_lifecycle_and_maintenance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _database, _config, owner, _other, admin, app_id, supervisor = setup_runtime(
        tmp_path
    )

    class FakeOperations:
        def resume(self, _principal: Principal, _app_id: int) -> str:
            return "http://resume"

        def restart(self, _principal: Principal, _app_id: int) -> str:
            return "http://restart"

    lifecycle_calls: list[str] = []

    class FakeLifecycle:
        def soft_delete(self, **_kwargs: object) -> None:
            lifecycle_calls.append("soft_delete")

        def restore(self, **_kwargs: object) -> None:
            lifecycle_calls.append("restore")

        def hard_delete(self, **_kwargs: object) -> bool:
            lifecycle_calls.append("hard_delete")
            return True

    class FakeMaintenance:
        def run_due(self, *, force: bool) -> MaintenanceResult:
            assert force
            return MaintenanceResult("backup", ("old",), (app_id,), 3)

    monkeypatch.setattr(supervisor, "operations", FakeOperations())
    monkeypatch.setattr(supervisor, "lifecycle", FakeLifecycle())
    monkeypatch.setattr(supervisor, "maintenance", FakeMaintenance())

    def command(
        name: str,
        principal: Principal,
        payload: dict[str, object] | None = None,
    ) -> RuntimeCommand:
        return RuntimeCommand(
            id=1,
            idempotency_key=name,
            app_id=(
                app_id if name not in {"maintenance.run", "app.hard_delete"} else None
            ),
            command=name,
            payload=payload or {},
            requested_by=principal.user_id,
        )

    assert supervisor._resume(command("app.resume", owner)) == {"url": "http://resume"}
    assert supervisor._restart(command("app.restart", owner)) == {
        "url": "http://restart"
    }
    assert supervisor._soft_delete(
        command("app.soft_delete", owner, {"confirmed": True})
    ) == {"deleted": True}
    assert supervisor._restore(command("app.restore", owner, {"confirmed": True})) == {
        "restored": True
    }
    assert supervisor._hard_delete(
        command(
            "app.hard_delete",
            admin,
            {"app_id": app_id, "confirmed": True},
        )
    ) == {"deleted": True}
    assert supervisor._run_maintenance(
        command("maintenance.run", admin, {"force": True})
    ) == {
        "ran": True,
        "backup_created": "backup",
        "backups_deleted": ["old"],
        "apps_hard_deleted": [app_id],
        "logs_deleted": 3,
    }
    assert lifecycle_calls == ["soft_delete", "restore", "hard_delete"]
