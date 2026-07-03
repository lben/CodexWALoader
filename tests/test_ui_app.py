from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

from argon2 import PasswordHasher
from streamlit.testing.v1 import AppTest

from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.services.auth import PasswordService


def setup_user(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    username: str = "owner",
    password: str = "owner password",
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
        role=Role.APP_OWNER,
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

    monkeypatch.setattr(
        "waloader.ui.runtime.DeploymentService",
        FakeDeployment,
    )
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
