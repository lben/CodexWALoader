from __future__ import annotations

import os
import sys
from pathlib import Path

from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role, RuntimeState
from waloader.platform import ProcessIdentity, current_platform
from waloader.services.processes import ProcessManager


def _runtime_database(tmp_path: Path) -> tuple[Database, int, int]:
    database = Database(tmp_path / "waloader.db")
    database.migrate()
    owner = UserRepository(database).create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    app = AppRepository(database).create(
        owner_id=owner.id,
        name="Sample",
        slug="sample",
    )
    with database.transaction(immediate=True) as connection:
        cursor = connection.execute(
            """
            INSERT INTO app_versions(
                app_id, version_number, status, bundle_sha256, manifest_json,
                sdk_version, source_relative_path, created_by
            ) VALUES (?, 1, 'ready', 'hash', '{}', '0.1', 'source', ?)
            """,
            (app.id, owner.id),
        )
    assert cursor.lastrowid is not None
    return database, app.id, int(cursor.lastrowid)


def test_start_mark_running_and_verified_stop(tmp_path: Path) -> None:
    database, app_id, version_id = _runtime_database(tmp_path)
    manager = ProcessManager(database, current_platform())
    runtime = manager.start(
        app_id=app_id,
        version_id=version_id,
        command=[sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=tmp_path,
        environment=dict(os.environ),
        port=8765,
        runtime_log=tmp_path / "runtime.log",
    )
    assert runtime.identity.matches_live_process()
    assert manager.reconcile() == {app_id: RuntimeState.DEPLOYING}
    manager.mark_running(app_id)
    stored = manager.get(app_id)
    assert stored is not None
    assert stored.state is RuntimeState.RUNNING
    assert stored.identity == ProcessIdentity.capture(stored.identity.pid)
    manager.stop(app_id, timeout=2)
    assert manager.get(app_id) is None
    with database.connect() as connection:
        state = connection.execute(
            "SELECT observed_state, desired_state FROM apps WHERE id = ?",
            (app_id,),
        ).fetchone()
    assert tuple(state) == ("stopped", "stopped")


def test_reconcile_marks_identity_mismatch_without_killing(tmp_path: Path) -> None:
    database, app_id, version_id = _runtime_database(tmp_path)
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            INSERT INTO runtime_processes(
                app_id, version_id, pid, create_time, executable,
                command_fingerprint, port, observed_state
            ) VALUES (?, ?, ?, 0, 'not-this-process', 'wrong', 8765, 'running')
            """,
            (app_id, version_id, os.getpid()),
        )
    manager = ProcessManager(database, current_platform())
    assert manager.reconcile() == {app_id: RuntimeState.FAILED}
    assert os.getpid() > 0
    with database.connect() as connection:
        row = connection.execute(
            "SELECT pid, failure_reason FROM runtime_processes WHERE app_id = ?",
            (app_id,),
        ).fetchone()
    assert row["pid"] is None
    assert "identity changed" in row["failure_reason"]
