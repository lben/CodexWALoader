from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from waloader.config import AppConfig, load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role, RuntimeState
from waloader.paths import ensure_owned_directories
from waloader.runtime import Controller
from waloader.services.notifications import CrashNotificationService


class RecordingMail:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str, Sequence[str], str]] = []

    def send_mail(
        self,
        subject: str,
        sender: str,
        recipients: Sequence[str],
        html_body: str,
    ) -> None:
        self.calls.append((subject, sender, recipients, html_body))
        if self.fail:
            raise RuntimeError("mail system unavailable\nwith detail")


def setup(
    tmp_path: Path,
) -> tuple[Database, AppConfig, int]:
    base = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    config = replace(
        base,
        health=replace(base.health, production_grace_seconds=0),
        notifications=replace(
            base.notifications,
            enabled=True,
            adapter="corporate",
            sender_email="waloader@example.test",
            cooldown_minutes=60,
        ),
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
        name="<Important>\nApp",
        slug="important",
    )
    with database.transaction(immediate=True) as connection:
        cursor = connection.execute(
            """
            INSERT INTO app_versions(
                app_id, version_number, status, bundle_sha256, manifest_json,
                sdk_version, source_relative_path, created_by
            ) VALUES (?, 1, 'deployed', 'hash', '{}', '0.1', 'source', ?)
            """,
            (app.id, owner.id),
        )
        version_id = int(cursor.lastrowid)
        connection.execute(
            """
            INSERT INTO runtime_processes(
                app_id, version_id, pid, create_time, executable,
                command_fingerprint, port, observed_state, last_healthy_at,
                last_failed_at, failure_reason
            ) VALUES (?, ?, 999999, 1, 'python', 'hash', 8601, 'running',
                      '2026-01-01T00:00:00Z', '2026-01-01T01:00:00Z',
                      '<process exited>')
            """,
            (app.id, version_id),
        )
    return database, config, app.id


def test_only_real_crash_sends_once_and_escapes_html(tmp_path: Path) -> None:
    database, config, app_id = setup(tmp_path)
    mail = RecordingMail()
    service = CrashNotificationService(database, config, adapter=mail)
    now = datetime(2026, 1, 1, 1, 1, tzinfo=UTC)

    assert (
        service.observe_transition(
            app_id,
            RuntimeState.DEPLOYING,
            RuntimeState.FAILED,
            now=now,
        ).status
        == "not_crash"
    )
    assert mail.calls == []
    result = service.observe_transition(
        app_id,
        RuntimeState.RUNNING,
        RuntimeState.FAILED,
        now=now,
    )
    assert result.status == "sent"
    assert len(mail.calls) == 1
    subject, sender, recipients, body = mail.calls[0]
    assert "\n" not in subject
    assert sender == "waloader@example.test"
    assert list(recipients) == ["owner@example.test"]
    assert "&lt;Important&gt;" in body
    assert "&lt;process exited&gt;" in body
    assert (
        service.observe_transition(
            app_id,
            RuntimeState.RUNNING,
            RuntimeState.FAILED,
            now=now,
        ).status
        == "duplicate"
    )
    assert len(mail.calls) == 1


def test_distinct_crash_inside_cooldown_is_suppressed(tmp_path: Path) -> None:
    database, config, app_id = setup(tmp_path)
    mail = RecordingMail()
    service = CrashNotificationService(database, config, adapter=mail)
    first = datetime(2026, 1, 1, 1, 1, tzinfo=UTC)
    assert service.observe_transition(
        app_id,
        RuntimeState.RUNNING,
        RuntimeState.FAILED,
        now=first,
    ).status == ("sent")
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            UPDATE runtime_processes
            SET last_failed_at = '2026-01-01T01:30:00Z'
            WHERE app_id = ?
            """,
            (app_id,),
        )
    result = service.observe_transition(
        app_id,
        RuntimeState.RUNNING,
        RuntimeState.FAILED,
        now=first + timedelta(minutes=30),
    )
    assert result.status == "suppressed"
    assert len(mail.calls) == 1


def test_post_start_grace_suppresses_mail(tmp_path: Path) -> None:
    database, config, app_id = setup(tmp_path)
    config = replace(
        config,
        health=replace(config.health, production_grace_seconds=120),
    )
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            UPDATE runtime_processes
            SET last_healthy_at = '2026-01-01T01:00:30Z',
                last_failed_at = '2026-01-01T01:01:00Z'
            WHERE app_id = ?
            """,
            (app_id,),
        )
    mail = RecordingMail()
    service = CrashNotificationService(database, config, adapter=mail)
    result = service.observe_transition(
        app_id,
        RuntimeState.RUNNING,
        RuntimeState.FAILED,
        now=datetime(2026, 1, 1, 1, 1, tzinfo=UTC),
    )
    assert result.status == "grace_period"
    assert mail.calls == []


def test_mail_failure_is_recorded_without_escaping_controller(tmp_path: Path) -> None:
    database, config, app_id = setup(tmp_path)
    mail = RecordingMail(fail=True)
    service = CrashNotificationService(database, config, adapter=mail)
    result = service.observe_transition(
        app_id,
        RuntimeState.RUNNING,
        RuntimeState.FAILED,
        now=datetime(2026, 1, 1, 1, 1, tzinfo=UTC),
    )
    assert result.status == "failed"
    assert "\n" not in result.error
    with database.connect() as connection:
        row = connection.execute(
            "SELECT status, error FROM notifications WHERE app_id = ?",
            (app_id,),
        ).fetchone()
    assert tuple(row) == ("failed", "mail system unavailable with detail")


class CrashingProcesses:
    def __init__(self, database: Database, app_id: int) -> None:
        self.database = database
        self.app_id = app_id

    def reconcile(self) -> dict[int, RuntimeState]:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                UPDATE runtime_processes
                SET observed_state = 'failed',
                    last_failed_at = '2026-01-01T02:00:00Z',
                    failure_reason = 'process exited'
                WHERE app_id = ?
                """,
                (self.app_id,),
            )
        return {self.app_id: RuntimeState.FAILED}


def test_controller_observes_running_to_failed_transition(tmp_path: Path) -> None:
    database, config, app_id = setup(tmp_path)
    mail = RecordingMail()
    notifications = CrashNotificationService(database, config, adapter=mail)
    controller = Controller(
        database,
        config,
        CrashingProcesses(database, app_id),  # type: ignore[arg-type]
        notifications=notifications,
    )
    controller.start()
    try:
        assert controller.run_once() == {app_id: RuntimeState.FAILED}
    finally:
        controller.close()
    assert len(mail.calls) == 1
