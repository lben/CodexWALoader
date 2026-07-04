from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

from argon2 import PasswordHasher
from streamlit.testing.v1 import AppTest

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import ArchivePurpose, ArchiveScope, Role
from waloader.platform import current_platform
from waloader.services.app_operations import AppOperationService
from waloader.services.auth import PasswordService
from waloader.services.backups import BackupService
from waloader.services.factory_reset import FactoryResetError
from waloader.services.maintenance import AppLifecycleService
from waloader.services.ports import PortAllocator
from waloader.services.processes import ProcessManager


def setup_user(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    username: str = "owner",
    password: str = "owner password",
    role: Role = Role.APP_OWNER,
) -> tuple[Database, int]:
    data = tmp_path / "state"
    monkeypatch.setenv("WALOADER_DATA_DIR", str(data))
    monkeypatch.setenv("WALOADER_MODE", "development")
    database = Database(data / "waloader.db")
    database.migrate()
    passwords = PasswordService(
        PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
    )
    user = UserRepository(database).create(
        username=username,
        email=f"{username}@example.test",
        role=role,
        password_hash=passwords.hash(password),
    )
    return database, user.id


def element(elements: Any, label: str) -> Any:
    return [item for item in elements if getattr(item, "label", None) == label][-1]


def login(at: AppTest, username: str, password: str) -> AppTest:
    element(at.text_input, "Username").input(username)
    element(at.text_input, "Password").input(password)
    result = element(at.button, "Sign in").click().run()
    # AppTest retains removed form widgets after st.rerun; give those stale
    # wrappers explicit values so its next widget-state serialization is valid.
    for item in result.text_input:
        if item.label in {"Username", "Password"}:
            item.set_value("")
    return result


def streamlit_entrypoint() -> None:
    from waloader.ui.app import main

    main()


def new_app_test() -> AppTest:
    return AppTest.from_function(streamlit_entrypoint, default_timeout=10).run()


def use_direct_controller_requests(monkeypatch: Any) -> None:
    """Keep UI unit tests synchronous while production uses the controller queue."""

    class DirectControllerRequests:
        def __init__(self, database: Database, config: object) -> None:
            platform = current_platform()
            processes = ProcessManager(database, platform)
            ports = PortAllocator(database, config.ports, platform)  # type: ignore[attr-defined]
            self.operations = AppOperationService(
                database,
                config,  # type: ignore[arg-type]
                platform,
                processes=processes,
                ports=ports,
            )
            self.lifecycle = AppLifecycleService(
                database,
                config,  # type: ignore[arg-type]
                processes,
                ports,
            )

        def stop(self, principal: object, app_id: int) -> None:
            self.operations.stop(principal, app_id)  # type: ignore[arg-type]

        def soft_delete(self, **kwargs: object) -> None:
            self.lifecycle.soft_delete(**kwargs)  # type: ignore[arg-type]

        def restore(self, **kwargs: object) -> None:
            self.lifecycle.restore(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(
        "waloader.ui.runtime.ControllerRequestService",
        DirectControllerRequests,
    )


def test_bootstrap_empty_state(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("WALOADER_DATA_DIR", str(tmp_path / "empty-state"))
    at = new_app_test()
    assert at.title[0].value == "WALoader"
    assert "admin bootstrap" in at.warning[0].value


def test_login_failure_empty_dashboard_and_owner_scope(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    database, owner_id = setup_user(tmp_path, monkeypatch)
    AppRepository(database).create(
        owner_id=owner_id,
        name="Owner app",
        slug="owner-app",
    )
    other = UserRepository(database).create(
        username="other",
        email="other@example.test",
        role=Role.APP_OWNER,
        password_hash=PasswordService(
            PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
        ).hash("other password"),
    )
    at = new_app_test()
    assert at.title[0].value == "WALoader"
    at = login(at, "other", "wrong password")
    assert at.error[0].value == "invalid username or password"
    at = login(at, "other", "other password")
    assert at.title[0].value == "Applications"
    assert len(at.title) == 1
    assert "No applications yet" in at.info[0].value
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT id FROM users WHERE id = ?",
                (other.id,),
            ).fetchone()
            is not None
        )


def test_owner_configuration_dataset_user_and_auth_flows(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    database, owner_id = setup_user(tmp_path, monkeypatch)
    app = AppRepository(database).create(
        owner_id=owner_id,
        name="Sample",
        slug="sample",
    )
    at = login(
        new_app_test(),
        "owner",
        "owner password",
    )
    at = element(at.radio, "Navigation").set_value("App configuration").run()
    assert at.title[0].value == "App configuration"
    assert any("No Dataset Concepts yet" in item.value for item in at.info)
    element(at.text_input, "New concept name").input("positions")
    at = element(at.button, "Add Dataset Concept").click().run()
    assert element(at.selectbox, "Dataset Concept").value == "positions"
    dataset_upload = element(
        at.file_uploader,
        "CSV, Parquet, XLSX, or XLS file",
    )
    dataset_upload.upload("positions.csv", b"id,value\n1,old\n", "text/csv")
    at = element(at.button, "Upload dataset").click().run()
    assert any("Dataset version uploaded" in item.value for item in at.success)
    dataset_upload = element(
        at.file_uploader,
        "CSV, Parquet, XLSX, or XLS file",
    )
    dataset_upload.clear().upload(
        "positions.csv",
        b"id,new_value\n2,new\n",
        "text/csv",
    )
    at = element(at.button, "Upload dataset").click().run()
    assert any("Schema changed" in item.value for item in at.warning)
    element(at.checkbox, "Confirm displayed schema changes").check()
    at = element(at.button, "Upload dataset").click().run()

    element(at.text_input, "New user username").input("alice")
    element(at.text_input, "New user email").input("alice@example.test")
    element(at.text_input, "Temporary password").input("temporary password")
    element(at.text_area, "New user observations").input("desk 42")
    at = element(at.button, "Create app user").click().run()
    assert element(at.selectbox, "Manage app user").value > 0
    element(at.text_input, "Username").input("alice2")
    element(at.text_input, "Email").input("alice2@example.test")
    element(at.text_area, "Observations").input("desk 84")
    at = element(at.button, "Save app user").click().run()
    # Re-enter after the option label changes; AppTest otherwise retains the
    # removed selectbox wrapper with its old formatted option.
    at = login(new_app_test(), "owner", "owner password")
    at = element(at.radio, "Navigation").set_value("App configuration").run()
    at = element(at.button, "Deactivate user").click().run()
    at = element(at.button, "Reactivate user").click().run()
    element(at.text_input, "New app-user password").input("reset child password")
    at = element(at.button, "Reset app-user password").click().run()
    evidence = element(at.file_uploader, "Evidence attachment")
    evidence.upload("evidence.txt", b"evidence", "text/plain")
    at = element(at.button, "Add evidence attachment").click().run()
    element(at.checkbox, "Confirm deletion of evidence.txt").check()
    at = element(at.button, "Delete attachment evidence.txt").click().run()

    at = login(new_app_test(), "owner", "owner password")
    at = element(at.radio, "Navigation").set_value("App configuration").run()
    auth = element(at.checkbox, "Require authentication")
    auth.check()
    at = element(at.button, "Save authentication setting").click().run()
    with database.connect() as connection:
        concept = connection.execute(
            "SELECT name FROM dataset_concepts WHERE app_id = ?",
            (app.id,),
        ).fetchone()[0]
        user = connection.execute(
            "SELECT username, observations FROM app_users WHERE app_id = ?",
            (app.id,),
        ).fetchone()
        required = connection.execute(
            "SELECT authentication_required FROM apps WHERE id = ?",
            (app.id,),
        ).fetchone()[0]
        dataset_version = connection.execute(
            """
            SELECT current_version FROM dataset_concepts
            WHERE app_id = ? AND name = 'positions'
            """,
            (app.id,),
        ).fetchone()[0]
    assert concept == "positions"
    assert tuple(user) == ("alice2", "desk 84")
    assert required == 1
    assert dataset_version == 2

    at = login(new_app_test(), "owner", "owner password")
    at = element(at.radio, "Navigation").set_value("App configuration").run()
    element(at.checkbox, "Confirm Dataset Concept deletion").check()
    at = element(at.button, "Delete Dataset Concept").click().run()
    assert any("Dataset Concept deleted" in item.value for item in at.success)

    at = login(new_app_test(), "owner", "owner password")
    at = element(at.radio, "Navigation").set_value("App configuration").run()
    element(at.checkbox, "Confirm app-user deletion").check()
    at = element(at.button, "Delete app user").click().run()
    assert any("App user deleted" in item.value for item in at.success)
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM dataset_concepts WHERE app_id = ?",
                (app.id,),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT active FROM app_users WHERE app_id = ?",
                (app.id,),
            ).fetchone()[0]
            == 0
        )


def test_dashboard_soft_delete_and_restore_flow(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    use_direct_controller_requests(monkeypatch)
    database, owner_id = setup_user(tmp_path, monkeypatch)
    app = AppRepository(database).create(
        owner_id=owner_id,
        name="Restorable",
        slug="restorable",
    )
    app_dir = tmp_path / "state" / "apps" / "restorable"
    app_dir.mkdir(parents=True)
    at = login(new_app_test(), "owner", "owner password")
    at = element(at.button, "Configure").click().run()
    assert at.title[0].value == "App configuration"
    element(
        at.checkbox,
        "I understand this stops and archives the application",
    ).check()
    at = element(at.button, "Soft-delete app").click().run()
    # The real browser rerun drops removed configuration widgets. Start a fresh
    # AppTest tree to avoid serializing those intentionally removed wrappers.
    at = login(new_app_test(), "owner", "owner password")
    assert any(item.label == "Archived applications" for item in at.expander)
    element(at.checkbox, "Confirm restore of Restorable").check()
    at = element(at.button, "Restore app").click().run()
    assert any("restored in stopped state" in item.value for item in at.success)
    with database.connect() as connection:
        row = connection.execute(
            "SELECT deleted_at, observed_state FROM apps WHERE id = ?",
            (app.id,),
        ).fetchone()
    assert tuple(row) == (None, "stopped")


def test_ui_validation_and_production_transport_warning(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    _database, _owner_id = setup_user(tmp_path, monkeypatch)
    monkeypatch.setenv("WALOADER_MODE", "production")
    at = login(new_app_test(), "owner", "owner password")
    assert any("HTTP" in item.value for item in at.warning)
    at = element(at.radio, "Navigation").set_value("Create app").run()
    element(at.text_input, "Application name").input("Missing bundle")
    at = element(at.button, "Create and deploy").click().run()
    assert any("Markdown bundle is required" in item.value for item in at.error)

    at = login(new_app_test(), "owner", "owner password")
    at = element(at.radio, "Navigation").set_value("Account").run()
    element(at.text_input, "Current password").input("owner password")
    element(at.text_input, "New password").input("replacement password")
    element(at.text_input, "Confirm new password").input("different password")
    at = element(at.button, "Change password").click().run()
    assert any("confirmation does not match" in item.value for item in at.error)


def test_dashboard_running_card_versions_logs_and_stop(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    use_direct_controller_requests(monkeypatch)
    database, owner_id = setup_user(tmp_path, monkeypatch)
    app = AppRepository(database).create(
        owner_id=owner_id,
        name="Running app",
        slug="running-app",
    )
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            INSERT INTO app_versions(
                app_id, version_number, status, bundle_sha256, manifest_json,
                sdk_version, source_relative_path, created_by
            ) VALUES (?, 1, 'deployed', 'hash', '{"entrypoint":"app.py"}',
                      '0.1', 'apps/running-app/versions/000001/source', ?)
            """,
            (app.id, owner_id),
        )
        connection.execute(
            """
            UPDATE apps SET current_version = 1, allocated_port = 8601,
                observed_state = 'running', desired_state = 'running'
            WHERE id = ?
            """,
            (app.id,),
        )
    log = tmp_path / "state/logs/apps/running-app/000001/runtime.log"
    log.parent.mkdir(parents=True)
    log.write_text("healthy runtime\n")

    at = login(new_app_test(), "owner", "owner password")
    assert any(item.label == "Open app" for item in at.get("link_button"))
    at = element(at.button, "Configure").click().run()
    assert len(at.dataframe) == 1
    assert any("healthy runtime" in item.value for item in at.code)
    at = element(at.button, "Stop").click().run()
    assert any("Application stopped" in item.value for item in at.success)
    with database.connect() as connection:
        state = connection.execute(
            "SELECT observed_state, desired_state FROM apps WHERE id = ?",
            (app.id,),
        ).fetchone()
    assert tuple(state) == ("stopped", "stopped")


def test_create_and_deploy_form_uses_deployment_service(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    database, _owner_id = setup_user(tmp_path, monkeypatch)

    class FakeDeployment:
        calls: ClassVar[list[dict[str, object]]] = []

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        @classmethod
        def deploy(cls, **kwargs: object) -> object:
            cls.calls.append(kwargs)
            return SimpleNamespace(url="http://example.test/apps/new-app")

    monkeypatch.setattr("waloader.ui.runtime.ControllerRequestService", FakeDeployment)
    at = login(
        new_app_test(),
        "owner",
        "owner password",
    )
    at = element(at.radio, "Navigation").set_value("Create app").run()
    element(at.text_input, "Application name").input("New app")
    at = at.run()
    assert any(
        "new-app" in item.value and "available" in item.value for item in at.caption
    )
    element(at.text_area, "Description").input("Created in AppTest")
    element(at.text_area, "Initial Dataset Concepts (one per line)").input(
        "positions\ntrades"
    )
    element(at.file_uploader, "Markdown bundle").upload(
        "bundle.md",
        b"bundle",
        "text/markdown",
    )
    at = element(at.button, "Create and deploy").click().run()
    assert any("deployed successfully" in item.value for item in at.success)
    with database.connect() as connection:
        row = connection.execute(
            "SELECT name, description FROM apps WHERE slug = 'new-app'"
        ).fetchone()
        concepts = connection.execute(
            """
            SELECT name FROM dataset_concepts
            WHERE app_id = (SELECT id FROM apps WHERE slug = 'new-app')
            ORDER BY name
            """
        ).fetchall()
    assert tuple(row) == ("New app", "Created in AppTest")
    assert [item[0] for item in concepts] == ["positions", "trades"]
    assert FakeDeployment.calls[0]["kind"] == "create"

    at = element(at.radio, "Navigation").set_value("App configuration").run()
    element(at.file_uploader, "Updated Markdown bundle").upload(
        "update.md",
        b"updated bundle",
        "text/markdown",
    )
    at = element(at.button, "Retry failed create").click().run()
    assert FakeDeployment.calls[-1]["kind"] == "retry_create"
    assert any("Update deployed" in item.value for item in at.success)


def test_account_password_change_requires_relogin(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    _database, _owner_id = setup_user(tmp_path, monkeypatch)
    at = login(
        new_app_test(),
        "owner",
        "owner password",
    )
    at = element(at.radio, "Navigation").set_value("Account").run()
    element(at.text_input, "Current password").input("owner password")
    element(at.text_input, "New password").input("replacement password")
    element(at.text_input, "Confirm new password").input("replacement password")
    at = element(at.button, "Change password").click().run()
    assert at.title[0].value == "WALoader"
    at = new_app_test()
    at = login(at, "owner", "replacement password")
    assert at.title[0].value == "Applications"


def test_admin_users_configuration_reconciliation_backup_and_confirmations(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    database, admin_id = setup_user(
        tmp_path,
        monkeypatch,
        username="admin",
        password="administrator password",
        role=Role.ADMIN,
    )
    AppRepository(database).create(
        owner_id=admin_id,
        name="Admin sample",
        slug="admin-sample",
    )
    at = login(new_app_test(), "admin", "administrator password")
    assert len(at.title) == 1
    assert [item.value for item in at.header] == ["Admin sample"]
    at = element(at.radio, "Navigation").set_value("Administration").run()
    assert at.title[0].value == "Administration"
    assert len(at.title) == 1
    assert "Platform users" in [item.value for item in at.header]
    assert any("controller is not running" in item.value.lower() for item in at.error)

    element(at.text_input, "Platform username").input("new-owner")
    element(at.text_input, "Platform email").input("new-owner@example.test")
    element(at.selectbox, "Platform role").set_value(Role.APP_OWNER)
    element(at.text_input, "Initial platform password").input(
        "new owner password",
    )
    at = element(at.button, "Create platform user").click().run()
    assert any("Platform user created" in item.value for item in at.success), [
        item.value for item in at.error
    ]
    with database.connect() as connection:
        created_user = connection.execute(
            "SELECT id, role FROM users WHERE username = 'new-owner'"
        ).fetchone()
    new_owner_id = int(created_user["id"])
    role = created_user["role"]
    assert role == "app_owner"

    # Re-enter to avoid AppTest serializing selectbox options removed by rerun.
    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(at.selectbox, "Manage platform user").set_value(new_owner_id)
    at = at.run()
    element(at.text_input, "Managed platform username").input("renamed-owner")
    element(at.text_input, "Managed platform email").input("renamed-owner@example.test")
    at = element(at.button, "Save platform user").click().run()
    assert any("Platform user saved" in item.value for item in at.success)

    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(at.selectbox, "Manage platform user").set_value(new_owner_id)
    at = at.run()
    element(at.checkbox, "Confirm deactivation of renamed-owner").check()
    at = element(at.button, "Deactivate platform user").click().run()
    assert any("status changed" in item.value for item in at.success)

    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(at.selectbox, "Manage platform user").set_value(new_owner_id)
    at = at.run()
    element(at.text_input, "Reset platform password").input("reset platform password")
    element(at.checkbox, "Confirm password reset and session revocation").check()
    at = element(at.button, "Reset platform password").click().run()
    assert any("active sessions were revoked" in item.value for item in at.success)

    element(at.selectbox, "Configuration setting").set_value("retention.log_days")
    at = at.run()
    element(at.number_input, "Override value").set_value(45)
    at = element(at.button, "Save configuration override").click().run()
    assert any("override validated and saved" in item.value for item in at.success)
    with database.connect() as connection:
        value = connection.execute(
            "SELECT value_json FROM settings WHERE key = 'retention.log_days'"
        ).fetchone()[0]
    assert value == "45"

    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(at.selectbox, "Configuration setting").set_value("retention.log_days")
    at = at.run()
    element(
        at.checkbox,
        "Confirm removal of the selected database override",
    ).check()
    at = element(at.button, "Clear configuration override").click().run()
    assert any("Database override removed" in item.value for item in at.success)

    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    at = element(at.button, "Request reconciliation").click().run()
    assert any("Reconciliation command" in item.value for item in at.success)
    at = element(at.button, "Run application health check").click().run()
    assert any("Health check failed" in item.value for item in at.error)
    at = element(at.button, "Run maintenance now").click().run()
    assert any("explicit confirmation" in item.value for item in at.error)

    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    at = element(at.button, "Create verified backup").click().run()
    assert any("Verified backup created" in item.value for item in at.success)
    assert element(at.selectbox, "Backup").value
    at = element(at.button, "Verify selected backup").click().run()
    assert any("database are valid" in item.value for item in at.success)
    at = element(at.button, "Plan restore").click().run()
    assert any("offline-only" in item.value for item in at.warning)


def test_admin_caddy_controls_use_authorized_operator_service(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    setup_user(
        tmp_path,
        monkeypatch,
        username="admin",
        password="administrator password",
        role=Role.ADMIN,
    )

    class FakeCaddy:
        running: ClassVar[bool] = False

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        @classmethod
        def status(cls) -> object | None:
            return SimpleNamespace(pid=4321) if cls.running else None

        @staticmethod
        def render() -> str:
            return "http://localhost:8080 {\n    handle /waloader* {}\n}\n"

        @staticmethod
        def validate() -> None:
            return None

        @staticmethod
        def reload() -> None:
            return None

        @classmethod
        def start(cls) -> object:
            cls.running = True
            return SimpleNamespace(pid=4321)

        @classmethod
        def stop(cls, *, timeout: float) -> None:
            del timeout
            cls.running = False

    monkeypatch.setattr("waloader.ui.runtime.CaddyService", FakeCaddy)
    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    at = element(at.button, "Validate Caddy configuration").click().run()
    assert any("configuration is valid" in item.value for item in at.success)
    at = element(at.button, "Start Caddy").click().run()
    assert any("PID 4321" in item.value for item in at.success)

    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    at = element(at.button, "Reload Caddy").click().run()
    assert any("reloaded" in item.value for item in at.success)
    element(at.checkbox, "Confirm stopping the managed Caddy process").check()
    at = element(at.button, "Stop Caddy").click().run()
    assert any("process stopped" in item.value for item in at.success)
    assert FakeCaddy.running is False


def test_admin_scoped_backup_protection_and_validation_states(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    database, admin_id = setup_user(
        tmp_path,
        monkeypatch,
        username="admin",
        password="administrator password",
        role=Role.ADMIN,
    )
    AppRepository(database).create(
        owner_id=admin_id,
        name="Scoped sample",
        slug="scoped-sample",
    )
    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(at.selectbox, "Backup scope").set_value(ArchiveScope.APPS)
    at = at.run()
    at = element(at.button, "Create verified backup").click().run()
    assert any("operation could not" in item.value.lower() for item in at.error)
    assert any("requires either selected apps" in item.value for item in at.code)

    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(at.selectbox, "Backup scope").set_value(ArchiveScope.APPS)
    at = at.run()
    element(at.multiselect, "Apps to include").set_value(["scoped-sample"])
    at = element(at.button, "Create verified backup").click().run()
    assert any("Verified backup created" in item.value for item in at.success)

    config = load_config()
    BackupService(database, config).create(
        name="protected-ui",
        purpose=ArchivePurpose.FACTORY_RESET,
        protected_until=datetime.now(UTC) + timedelta(days=30),
    )
    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(at.selectbox, "Backup").set_value("protected-ui")
    at = at.run()
    assert any("retention-protected" in item.value for item in at.info)


def test_admin_migration_empty_conflict_and_applicable_plan_states(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    database, admin_id = setup_user(
        tmp_path,
        monkeypatch,
        username="admin",
        password="administrator password",
        role=Role.ADMIN,
    )
    AppRepository(database).create(
        owner_id=admin_id,
        name="Migration sample",
        slug="migration-sample",
    )
    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    assert any("No valid migration archives" in item.value for item in at.info)
    element(at.selectbox, "Migration export kind").set_value("Selected apps")
    at = at.run()
    element(at.multiselect, "Apps to migrate").set_value(["migration-sample"])
    element(at.text_input, "Migration archive name (optional)").input("ui-migration")
    at = element(at.button, "Export migration archive").click().run()
    assert any("Migration archive exported" in item.value for item in at.success)

    at = element(at.button, "Verify migration archive").click().run()
    assert any("records are valid" in item.value for item in at.success)
    at = element(at.button, "Plan migration import").click().run()
    assert any("Resolve every reported conflict" in item.value for item in at.warning)

    element(
        at.text_area,
        "Owner mappings (one SOURCE=TARGET per line)",
    ).input("admin=admin")
    element(
        at.text_area,
        "Slug mappings (one SOURCE=TARGET per line)",
    ).input("migration-sample=migration-copy")
    element(
        at.text_area,
        "Name mappings (one SOURCE_SLUG=TARGET_NAME per line)",
    ).input("migration-sample=Migration Copy")
    at = element(at.button, "Plan migration import").click().run()
    assert any(
        "migration plan is applicable" in item.value.lower() for item in at.success
    )


def _insert_live_controller(database: Database) -> None:
    now = datetime.now(UTC)
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            INSERT INTO controller_leases(name, owner_id, heartbeat_at, expires_at)
            VALUES ('controller', 'test-controller', ?, ?)
            """,
            (
                now.isoformat().replace("+00:00", "Z"),
                (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
            ),
        )
        Database.touch_state(connection)


def test_admin_factory_reset_success_denial_and_stale_states(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    database, admin_id = setup_user(
        tmp_path,
        monkeypatch,
        username="admin",
        password="administrator password",
        role=Role.ADMIN,
    )
    AppRepository(database).create(
        owner_id=admin_id,
        name="Reset sample",
        slug="reset-sample",
    )
    _insert_live_controller(database)
    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(
        at.text_input,
        "Current administrator password for reset plan",
    ).input("wrong password")
    at = element(at.button, "Create factory-reset plan").click().run()
    assert any("operation could not" in item.value.lower() for item in at.error)
    assert any("reauthentication failed" in item.value for item in at.code)

    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(
        at.text_input,
        "Current administrator password for reset plan",
    ).input("administrator password")
    at = element(at.button, "Create factory-reset plan").click().run()
    assert any("Current reset plan" in item.value for item in at.subheader)
    element(
        at.text_input,
        "Current administrator password for reset apply",
    ).input("administrator password")
    element(at.text_input, "Factory-reset confirmation phrase").input("RESET WALOADER")
    at = element(at.button, "Queue factory reset").click().run()
    assert any("accepted for controlled" in item.value for item in at.success)
    with database.connect() as connection:
        request = connection.execute(
            "SELECT status FROM factory_reset_requests"
        ).fetchone()
    assert request["status"] == "pending"

    # Use an independent state for stale-plan behavior.
    stale_root = tmp_path / "stale"
    stale_database, stale_admin_id = setup_user(
        stale_root,
        monkeypatch,
        username="stale-admin",
        password="administrator password",
        role=Role.ADMIN,
    )
    _insert_live_controller(stale_database)
    at = login(new_app_test(), "stale-admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(
        at.text_input,
        "Current administrator password for reset plan",
    ).input("administrator password")
    at = element(at.button, "Create factory-reset plan").click().run()
    AppRepository(stale_database).create(
        owner_id=stale_admin_id,
        name="Changed",
        slug="changed",
    )
    element(
        at.text_input,
        "Current administrator password for reset apply",
    ).input("administrator password")
    element(at.text_input, "Factory-reset confirmation phrase").input("RESET WALOADER")
    at = element(at.button, "Queue factory reset").click().run()
    assert any("state changed" in item.value for item in at.code)


def test_admin_factory_reset_injected_request_failure_is_visible(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    database, _admin_id = setup_user(
        tmp_path,
        monkeypatch,
        username="admin",
        password="administrator password",
        role=Role.ADMIN,
    )
    _insert_live_controller(database)
    at = login(new_app_test(), "admin", "administrator password")
    at = element(at.radio, "Navigation").set_value("Administration").run()
    element(
        at.text_input,
        "Current administrator password for reset plan",
    ).input("administrator password")
    at = element(at.button, "Create factory-reset plan").click().run()

    def fail_request(*_args: object, **_kwargs: object) -> object:
        raise FactoryResetError("injected queue failure")

    monkeypatch.setattr(
        "waloader.services.factory_reset.FactoryResetService.request_online",
        fail_request,
    )
    element(
        at.text_input,
        "Current administrator password for reset apply",
    ).input("administrator password")
    element(at.text_input, "Factory-reset confirmation phrase").input("RESET WALOADER")
    at = element(at.button, "Queue factory reset").click().run()
    assert any("injected queue failure" in item.value for item in at.code)
