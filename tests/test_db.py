from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from waloader.db import (
    AppRepository,
    AuditRepository,
    Database,
    SettingsRepository,
    UserRepository,
)
from waloader.domain import Role


@pytest.fixture
def database(tmp_path: Path) -> Database:
    result = Database(tmp_path / "state with spaces" / "waloader.db")
    status = result.migrate()
    assert status.pending == ()
    return result


def test_migrations_are_repeatable_and_integral(database: Database) -> None:
    first = database.migration_status()
    second = database.migrate()
    assert first == second
    assert first.applied == (
        "001_initial.sql",
        "002_version_environment.sql",
        "003_dependency_approvals.sql",
        "004_dataset_current_version.sql",
        "005_app_user_auth_version.sql",
        "006_runtime_health.sql",
        "007_runtime_command_deployments.sql",
        "008_portable_archives.sql",
    )
    assert database.integrity_check() == "ok"
    with database.connect() as connection:
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert {
        "users",
        "apps",
        "app_versions",
        "runtime_commands",
        "dataset_concepts",
        "app_users",
        "audit_events",
        "backups",
        "archive_imports",
        "factory_reset_plans",
        "factory_reset_requests",
        "factory_reset_events",
    } <= tables


def test_released_g001_database_upgrades_to_portable_archive_schema(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "released" / "waloader.db")
    scripts = Database._migration_scripts()
    with database.connect() as connection:
        connection.execute(
            """
            CREATE TABLE schema_migrations (
                name TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        for name, script in scripts:
            if name == "008_portable_archives.sql":
                break
            quoted_name = name.replace("'", "''")
            connection.executescript(
                "BEGIN IMMEDIATE;\n"
                f"{script}\n"
                "INSERT INTO schema_migrations(name, applied_at) "
                f"VALUES ('{quoted_name}', "
                "strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));\n"
                "COMMIT;\n"
            )
        connection.execute(
            """
            INSERT INTO backups(
                backup_name, state_generation, status, manifest_sha256,
                relative_path, size_bytes
            ) VALUES ('legacy', 3, 'valid', ?, 'backups/legacy', 42)
            """,
            ("a" * 64,),
        )

    status = database.migrate()
    assert status.pending == ()
    assert status.applied[-1] == "008_portable_archives.sql"
    with database.connect() as connection:
        legacy = connection.execute(
            """
            SELECT format_version, purpose, scope, selected_apps_json,
                   includes_app_data, protected_until
            FROM backups WHERE backup_name = 'legacy'
            """
        ).fetchone()
    assert tuple(legacy) == (1, "manual", "full", "[]", 1, None)


def test_transaction_rolls_back(database: Database) -> None:
    with (
        pytest.raises(RuntimeError),
        database.transaction(immediate=True) as connection,
    ):
        connection.execute(
            """
            INSERT INTO users(username, email, role, password_hash)
            VALUES ('rolled-back', 'rollback@example.test', 'admin', 'hash')
            """
        )
        raise RuntimeError("stop")
    with database.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM users WHERE username = 'rolled-back'"
        ).fetchone()[0]
    assert count == 0


def test_core_repositories_and_generation(database: Database) -> None:
    users = UserRepository(database)
    owner = users.create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="not-plaintext",
    )
    assert users.get(owner.id) == owner
    assert users.get_auth_record("OWNER")["password_hash"] == "not-plaintext"

    apps = AppRepository(database)
    app = apps.create(
        owner_id=owner.id,
        name="Positions",
        slug="positions",
        description="A test app",
    )
    assert apps.get_by_slug("POSITIONS") == app
    assert apps.list_for_owner(owner.id) == (app,)

    settings = SettingsRepository(database)
    settings.set("health.failure_threshold", 5, actor_id=owner.id)
    assert settings.all() == {"health.failure_threshold": 5}

    audit_id = AuditRepository(database).record(
        actor_id=owner.id,
        action="app.create",
        target_type="app",
        target_id=str(app.id),
        outcome="success",
        details={"slug": app.slug},
    )
    assert audit_id > 0

    with database.connect() as connection:
        generation = connection.execute(
            "SELECT value FROM state_meta WHERE key = 'generation'"
        ).fetchone()[0]
    assert generation == 4


def test_repository_constraints_are_enforced(database: Database) -> None:
    users = UserRepository(database)
    users.create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    with pytest.raises(sqlite3.IntegrityError):
        users.create(
            username="OWNER",
            email="other@example.test",
            role=Role.APP_OWNER,
            password_hash="hash",
        )
