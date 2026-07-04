"""Thin Streamlit presentation over WALoader service APIs."""

from __future__ import annotations

from pathlib import Path
from typing import NoReturn

import streamlit as st

from waloader.domain import AppRecord, Role, RuntimeState
from waloader.runtime import RuntimeCommandError
from waloader.services.administration import AdministrationError
from waloader.services.app_operations import AppOperationError
from waloader.services.app_users import AppUserError
from waloader.services.apps import AppServiceError
from waloader.services.auth import AuthenticationError, PasswordPolicyError
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.backups import BackupError
from waloader.services.bundles import BundleError
from waloader.services.caddy import CaddyError
from waloader.services.datasets import DatasetError, SchemaConfirmationRequired
from waloader.services.dependencies import DependencyPolicyError
from waloader.services.deployments import DeploymentError
from waloader.services.maintenance import MaintenanceError
from waloader.services.ports import PortAllocationError
from waloader.services.processes import ProcessManagerError
from waloader.services.uv import UvError, redact_text
from waloader.services.versions import VersionError
from waloader.ui.admin import render_admin
from waloader.ui.runtime import UIRuntime, build_runtime

_TOKEN = "_waloader_platform_token"
_VIEW = "_waloader_view"
_APP = "_waloader_selected_app"
_FLASH = "_waloader_flash"
_SENSITIVE_ADMIN_STATE = (
    "_waloader_factory_reset_plan",
    "_waloader_factory_reset_request",
    "_waloader_factory_reset_plan_password",
    "_waloader_factory_reset_apply_password",
    "_waloader_factory_reset_confirmation",
)
_USER_ERRORS = (
    AppServiceError,
    AdministrationError,
    AppOperationError,
    AppUserError,
    AuthenticationError,
    AuthorizationError,
    BackupError,
    BundleError,
    CaddyError,
    DatasetError,
    DependencyPolicyError,
    DeploymentError,
    MaintenanceError,
    PasswordPolicyError,
    PortAllocationError,
    ProcessManagerError,
    RuntimeCommandError,
    UvError,
    VersionError,
)


def main() -> None:
    st.set_page_config(
        page_title="WALoader",
        page_icon="🚚",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    try:
        runtime = build_runtime()
    except Exception as exc:
        st.error(f"WALoader could not initialize: {redact_text(str(exc))}")
        return
    _show_flash()
    principal = _principal(runtime)
    if principal is None:
        _login(runtime)
        return
    _sidebar(runtime, principal)
    _transport_warning(runtime)
    view = str(st.session_state.get(_VIEW, "Dashboard"))
    if view == "Create app":
        _create_app(runtime, principal)
    elif view == "App configuration":
        _app_configuration(runtime, principal)
    elif view == "Account":
        _account(runtime, principal)
    elif view == "Administration":
        render_admin(runtime, principal, _error)
    else:
        _dashboard(runtime, principal)


def _principal(runtime: UIRuntime) -> Principal | None:
    token = st.session_state.get(_TOKEN)
    if not isinstance(token, str):
        return None
    principal = runtime.authentication.validate_session(token)
    if principal is None:
        st.session_state.pop(_TOKEN, None)
        _clear_sensitive_admin_state()
    return principal


def _login(runtime: UIRuntime) -> None:
    st.title("WALoader")
    st.caption("Deploy and operate trusted employee Streamlit applications.")
    with runtime.database.connect() as connection:
        user_count = int(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0])
    if user_count == 0:
        st.warning(
            "No platform administrator exists. Run `waloader admin bootstrap` "
            "from a terminal before signing in."
        )
        return
    with st.form("platform-login"):
        username = st.text_input(
            "Username",
            key="platform-login-username",
            autocomplete="username",
        )
        password = st.text_input(
            "Password",
            key="platform-login-password",
            type="password",
            autocomplete="current-password",
        )
        submitted = st.form_submit_button("Sign in", type="primary")
    if submitted:
        try:
            session = runtime.authentication.authenticate(username, password)
        except AuthenticationError as exc:
            st.error(str(exc))
        else:
            st.session_state[_TOKEN] = session.token
            st.rerun()


def _sidebar(runtime: UIRuntime, principal: Principal) -> None:
    st.sidebar.markdown("**WALoader**")
    st.sidebar.caption(f"Signed in · {principal.role.value.replace('_', ' ').title()}")
    choices = ["Dashboard", "Account"]
    if principal.role in {Role.ADMIN, Role.APP_OWNER}:
        choices[1:1] = ["Create app", "App configuration"]
    if principal.role is Role.ADMIN:
        choices.insert(-1, "Administration")
    if st.session_state.get(_VIEW) not in choices:
        st.session_state[_VIEW] = "Dashboard"
    st.sidebar.radio(
        "Navigation",
        choices,
        key=_VIEW,
    )
    if st.sidebar.button("Sign out", width="stretch"):
        token = st.session_state.pop(_TOKEN, None)
        _clear_sensitive_admin_state()
        if isinstance(token, str):
            runtime.authentication.revoke_session(token, actor_id=principal.user_id)
        st.rerun()


def _transport_warning(runtime: UIRuntime) -> None:
    public = runtime.config.public_base_url
    insecure = not public.lower().startswith("https://")
    if runtime.config.mode == "production" and insecure:
        st.warning(
            "Authenticated traffic is using or may use HTTP. Prefer externally "
            "managed corporate HTTPS when available."
        )


def _dashboard(runtime: UIRuntime, principal: Principal) -> None:
    st.title("Applications")
    apps = runtime.operations.list_apps(principal)
    if not apps:
        st.info("No applications yet. Create your first app from the navigation.")
    else:
        columns = st.columns(3)
        for index, app in enumerate(apps):
            with columns[index % len(columns)].container(border=True):
                st.header(app.name)
                st.caption(app.description or "No description")
                st.write(f"Status: **{app.observed_state.value.replace('_', ' ')}**")
                if (
                    app.allocated_port is not None
                    and app.observed_state is RuntimeState.RUNNING
                ):
                    st.link_button(
                        "Open app",
                        runtime.operations.url(app.slug, app.allocated_port),
                        width="stretch",
                    )
                st.button(
                    "Configure",
                    key=f"configure-{app.id}",
                    width="stretch",
                    on_click=_select_app,
                    args=(app.id,),
                )
    archived = runtime.operations.list_deleted(principal)
    if archived:
        with st.expander("Archived applications"):
            for app in archived:
                st.write(f"**{app.name}** · retained until {app.hard_delete_after}")
                confirmed = st.checkbox(
                    f"Confirm restore of {app.name}",
                    key=f"restore-confirm-{app.id}",
                )
                if st.button("Restore app", key=f"restore-{app.id}"):
                    try:
                        runtime.requests.restore(
                            principal=principal,
                            app_id=app.id,
                            confirmed=confirmed,
                        )
                    except _USER_ERRORS as exc:
                        _error(exc)
                    else:
                        _flash(f"{app.name} restored in stopped state.")
                        st.rerun()


def _create_app(runtime: UIRuntime, principal: Principal) -> None:
    st.title("Create application")
    st.caption(
        "Upload a deterministic WALoader Markdown bundle. Project attachments "
        "declared by its metadata are uploaded separately."
    )
    with st.form("create-app"):
        name = st.text_input("Application name")
        if name.strip():
            try:
                preview = runtime.apps.preview_slug(principal, name)
            except _USER_ERRORS as exc:
                st.warning(redact_text(str(exc)))
            else:
                availability = "available" if preview.available else "already in use"
                st.caption(f"URL slug: `{preview.slug}` · {availability}")
        description = st.text_area("Description")
        authentication_required = st.checkbox("Require child-app authentication")
        initial_concepts = st.text_area(
            "Initial Dataset Concepts (one per line)",
            help=(
                "Optional lowercase names using letters, numbers, and underscores. "
                "Datasets can be uploaded after deployment."
            ),
        )
        bundle = st.file_uploader("Markdown bundle", type=["md", "txt"])
        attachments = st.file_uploader(
            "Declared project attachments",
            accept_multiple_files=True,
        )
        submitted = st.form_submit_button("Create and deploy", type="primary")
    if not submitted:
        return
    if bundle is None:
        st.error("A Markdown bundle is required.")
        return
    try:
        app = runtime.apps.create(
            principal=principal,
            name=name,
            description=description,
            authentication_required=authentication_required,
        )
        for concept_name in initial_concepts.splitlines():
            if concept_name.strip():
                runtime.datasets.create_concept(
                    principal=principal,
                    app_id=app.id,
                    name=concept_name,
                )
        result = runtime.requests.deploy(
            principal=principal,
            app_id=app.id,
            bundle_payload=bundle.getvalue(),
            sdk_project_dir=runtime.sdk_project_dir,
            attachment_uploads={item.name: item.getvalue() for item in attachments},
            kind="create",
        )
    except _USER_ERRORS as exc:
        if "app" in locals():
            st.session_state[_APP] = app.id
            st.warning(
                "The app record was retained. Correct the issue in App "
                "configuration, then use Retry failed create."
            )
        _error(exc)
        return
    st.success(f"{app.name} deployed successfully.")
    st.link_button("Open application", result.url)
    st.session_state[_APP] = app.id


def _app_configuration(runtime: UIRuntime, principal: Principal) -> None:
    apps = runtime.operations.list_apps(principal)
    st.title("App configuration")
    if not apps:
        st.info("No applications are available to configure.")
        return
    ids = [app.id for app in apps]
    apps_by_id = {app.id: app for app in apps}
    selected_id = st.session_state.get(_APP)
    selected_index = ids.index(selected_id) if selected_id in ids else 0
    selected_id = st.selectbox(
        "Application",
        ids,
        index=selected_index,
        format_func=lambda item: apps_by_id[item].name,
        key=f"app-selector-{principal.user_id}",
    )
    app = apps_by_id[selected_id]
    st.session_state[_APP] = app.id
    _app_summary(runtime, principal, app)
    tabs = st.tabs(["Lifecycle", "Update", "Datasets", "Users", "Versions & logs"])
    with tabs[0]:
        _lifecycle(runtime, principal, app)
    with tabs[1]:
        _update(runtime, principal, app)
    with tabs[2]:
        _datasets(runtime, principal, app)
    with tabs[3]:
        _app_users(runtime, principal, app)
    with tabs[4]:
        _versions_logs(runtime, principal, app)


def _app_summary(runtime: UIRuntime, principal: Principal, app: AppRecord) -> None:
    del principal
    metrics = st.columns(4)
    metrics[0].metric("State", app.observed_state.value.replace("_", " ").title())
    metrics[1].metric("Version", app.current_version or "—")
    metrics[2].metric("Port", app.allocated_port or "—")
    metrics[3].metric(
        "Authentication", "Required" if app.authentication_required else "Off"
    )
    if app.allocated_port is not None:
        st.caption(f"URL: {runtime.operations.url(app.slug, app.allocated_port)}")


def _lifecycle(runtime: UIRuntime, principal: Principal, app: AppRecord) -> None:
    first, second, third = st.columns(3)
    try:
        if first.button("Stop", key=f"stop-{app.id}", width="stretch"):
            runtime.requests.stop(principal, app.id)
            _flash("Application stopped.")
            st.rerun()
        if second.button("Resume", key=f"resume-{app.id}", width="stretch"):
            url = runtime.requests.resume(principal, app.id)
            _flash(f"Application resumed: {url}")
            st.rerun()
        if third.button("Restart", key=f"restart-{app.id}", width="stretch"):
            runtime.requests.restart(principal, app.id)
            _flash("Application restarted.")
            st.rerun()
    except _USER_ERRORS as exc:
        _error(exc)
    with st.form(f"auth-setting-{app.id}"):
        required = st.checkbox(
            "Require authentication",
            value=app.authentication_required,
        )
        change_auth = st.form_submit_button("Save authentication setting")
    if change_auth:
        try:
            runtime.apps.set_authentication_required(
                principal=principal,
                app_id=app.id,
                required=required,
            )
        except _USER_ERRORS as exc:
            _error(exc)
        else:
            _flash("Authentication setting saved.")
            st.rerun()
    with st.expander("Delete or restore"):
        confirmed = st.checkbox(
            "I understand this stops and archives the application",
            key=f"delete-confirm-{app.id}",
        )
        if st.button("Soft-delete app", key=f"delete-{app.id}"):
            try:
                runtime.requests.soft_delete(
                    principal=principal,
                    app_id=app.id,
                    confirmed=confirmed,
                )
            except _USER_ERRORS as exc:
                _error(exc)
            else:
                _flash("Application archived for retention.")
                st.session_state.pop(_APP, None)
                st.rerun()


def _update(runtime: UIRuntime, principal: Principal, app: AppRecord) -> None:
    retry_create = app.current_version is None
    action_label = (
        "Retry failed create"
        if retry_create
        else "Deploy update or retry failed update"
    )
    with st.form(f"update-{app.id}"):
        bundle = st.file_uploader(
            "Updated Markdown bundle",
            type=["md", "txt"],
            key=f"update-bundle-{app.id}",
        )
        attachments = st.file_uploader(
            "Updated declared attachments",
            accept_multiple_files=True,
            key=f"update-attachments-{app.id}",
        )
        submitted = st.form_submit_button(action_label)
    if submitted:
        if bundle is None:
            st.error("An updated Markdown bundle is required.")
            return
        try:
            result = runtime.requests.deploy(
                principal=principal,
                app_id=app.id,
                bundle_payload=bundle.getvalue(),
                sdk_project_dir=runtime.sdk_project_dir,
                attachment_uploads={item.name: item.getvalue() for item in attachments},
                kind="retry_create" if retry_create else "update",
            )
        except _USER_ERRORS as exc:
            _error(exc)
        else:
            _flash(f"Update deployed: {result.url}")
            st.rerun()


def _datasets(runtime: UIRuntime, principal: Principal, app: AppRecord) -> None:
    concepts = runtime.datasets.list_concepts(principal=principal, app_id=app.id)
    with st.form(f"concept-add-{app.id}"):
        name = st.text_input("New concept name")
        add = st.form_submit_button("Add Dataset Concept")
    if add:
        try:
            runtime.datasets.create_concept(
                principal=principal,
                app_id=app.id,
                name=name,
            )
        except _USER_ERRORS as exc:
            _error(exc)
        else:
            _flash("Dataset Concept created.")
            st.rerun()
    if not concepts:
        st.info("No Dataset Concepts yet.")
        return
    concept_by_name = {str(item["name"]): item for item in concepts}
    selected_name = st.selectbox(
        "Dataset Concept",
        tuple(concept_by_name),
        key=f"dataset-concept-{app.id}",
    )
    concept = concept_by_name[selected_name]
    st.caption(f"Current dataset version: {concept['current_version'] or 'none'}")
    raw_concept_id = concept["id"]
    if not isinstance(raw_concept_id, int) or isinstance(raw_concept_id, bool):
        st.error("Dataset Concept metadata is invalid.")
        return
    concept_id = raw_concept_id
    upload = st.file_uploader(
        "CSV, Parquet, XLSX, or XLS file",
        type=["csv", "parquet", "xlsx", "xls"],
        key=f"dataset-upload-{app.id}-{concept_id}",
    )
    extension = Path(upload.name).suffix.lower() if upload is not None else ""
    sheet = (
        st.text_input(
            "Excel sheet",
            value=runtime.config.uploads.default_excel_sheet_name,
        )
        if extension in {".xlsx", ".xls"}
        else None
    )
    confirm_schema = st.checkbox("Confirm displayed schema changes")
    if st.button("Upload dataset", key=f"dataset-submit-{concept_id}"):
        if upload is None:
            st.error("Choose a dataset file first.")
        else:
            try:
                runtime.datasets.upload(
                    principal=principal,
                    app_id=app.id,
                    concept_id=concept_id,
                    original_name=upload.name,
                    content=upload.getvalue(),
                    sheet_name=sheet,
                    confirm_schema_change=confirm_schema,
                )
            except SchemaConfirmationRequired as exc:
                st.warning(
                    "Schema changed. Review, copy, then confirm and upload again."
                )
                st.code(exc.diff.copyable_text())
            except _USER_ERRORS as exc:
                _error(exc)
            else:
                _flash("Dataset version uploaded.")
                st.rerun()
    delete_confirmed = st.checkbox(
        "Confirm Dataset Concept deletion",
        key=f"concept-delete-confirm-{concept_id}",
    )
    if st.button("Delete Dataset Concept", key=f"concept-delete-{concept_id}"):
        try:
            runtime.datasets.delete_concept(
                principal=principal,
                app_id=app.id,
                concept_id=concept_id,
                confirmed=delete_confirmed,
            )
        except _USER_ERRORS as exc:
            _error(exc)
        else:
            _flash("Dataset Concept deleted.")
            st.rerun()


def _app_users(runtime: UIRuntime, principal: Principal, app: AppRecord) -> None:
    with st.form(f"user-create-{app.id}"):
        username = st.text_input("New user username")
        email = st.text_input("New user email")
        password = st.text_input("Temporary password", type="password")
        observations = st.text_area("New user observations")
        create = st.form_submit_button("Create app user")
    if create:
        try:
            runtime.app_users.create(
                principal=principal,
                app_id=app.id,
                username=username,
                email=email,
                password=password,
                observations=observations,
            )
        except _USER_ERRORS as exc:
            _error(exc)
        else:
            _flash("App user created.")
            st.rerun()
    users = runtime.app_users.list(principal=principal, app_id=app.id)
    if not users:
        st.info("No app users yet.")
        return
    users_by_id = {item.id: item for item in users}
    user_id = st.selectbox(
        "Manage app user",
        tuple(users_by_id),
        format_func=lambda item: (
            f"{users_by_id[item].username} · {users_by_id[item].email}"
        ),
        key=f"app-user-selector-{app.id}",
    )
    user = users_by_id[user_id]
    with st.form(f"user-update-{user.id}"):
        updated_username = st.text_input("Username", value=user.username)
        updated_email = st.text_input("Email", value=user.email)
        updated_observations = st.text_area("Observations", value=user.observations)
        update = st.form_submit_button("Save app user")
    if update:
        try:
            runtime.app_users.update(
                principal=principal,
                app_id=app.id,
                app_user_id=user.id,
                username=updated_username,
                email=updated_email,
                observations=updated_observations,
            )
        except _USER_ERRORS as exc:
            _error(exc)
        else:
            _flash("App user saved.")
            st.rerun()
    active_label = "Deactivate user" if user.active else "Reactivate user"
    if st.button(active_label, key=f"user-active-{user.id}"):
        try:
            runtime.app_users.set_active(
                principal=principal,
                app_id=app.id,
                app_user_id=user.id,
                active=not user.active,
            )
        except _USER_ERRORS as exc:
            _error(exc)
        else:
            _flash("App user status changed.")
            st.rerun()
    with st.form(f"user-password-{user.id}"):
        new_password = st.text_input("New app-user password", type="password")
        reset = st.form_submit_button("Reset app-user password")
    if reset:
        try:
            runtime.app_users.reset_password(
                principal=principal,
                app_id=app.id,
                app_user_id=user.id,
                new_password=new_password,
            )
        except _USER_ERRORS as exc:
            _error(exc)
        else:
            st.success("Password reset; other child sessions are revoked.")
    attachment = st.file_uploader(
        "Evidence attachment",
        key=f"user-attachment-{user.id}",
    )
    if st.button("Add evidence attachment", key=f"user-attachment-add-{user.id}"):
        if attachment is None:
            st.error("Choose an attachment first.")
        else:
            try:
                runtime.app_users.add_attachment(
                    principal=principal,
                    app_id=app.id,
                    app_user_id=user.id,
                    upload_name=attachment.name,
                    content=attachment.getvalue(),
                    content_type=attachment.type or "application/octet-stream",
                )
            except _USER_ERRORS as exc:
                _error(exc)
            else:
                _flash("Evidence attachment added.")
                st.rerun()
    for item in runtime.app_users.list_attachments(
        principal=principal,
        app_id=app.id,
        app_user_id=user.id,
    ):
        path = runtime.app_users.attachment_path(
            principal=principal,
            app_id=app.id,
            attachment_id=item.id,
        )
        st.download_button(
            f"Download {item.upload_name}",
            data=path.read_bytes(),
            file_name=item.upload_name,
            mime=item.content_type,
            key=f"attachment-download-{item.id}",
        )
        attachment_confirmed = st.checkbox(
            f"Confirm deletion of {item.upload_name}",
            key=f"attachment-delete-confirm-{item.id}",
        )
        if st.button(
            f"Delete attachment {item.upload_name}",
            key=f"attachment-delete-{item.id}",
        ):
            try:
                runtime.app_users.delete_attachment(
                    principal=principal,
                    app_id=app.id,
                    attachment_id=item.id,
                    confirmed=attachment_confirmed,
                )
            except _USER_ERRORS as exc:
                _error(exc)
            else:
                _flash("Evidence attachment deleted under retention policy.")
                st.rerun()
    delete_confirmed = st.checkbox(
        "Confirm app-user deletion",
        key=f"user-delete-confirm-{user.id}",
    )
    if st.button("Delete app user", key=f"user-delete-{user.id}"):
        try:
            runtime.app_users.delete(
                principal=principal,
                app_id=app.id,
                app_user_id=user.id,
                confirmed=delete_confirmed,
            )
        except _USER_ERRORS as exc:
            _error(exc)
        else:
            _flash("App user deleted under retention policy.")
            st.rerun()


def _versions_logs(runtime: UIRuntime, principal: Principal, app: AppRecord) -> None:
    versions = runtime.operations.versions(principal, app.id)
    if versions:
        st.dataframe(
            [
                {
                    "version": item.version_number,
                    "status": item.status,
                    "created_at": item.created_at,
                    "sdk": item.sdk_version,
                }
                for item in versions
            ],
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("No versions have been uploaded.")
    log = runtime.operations.read_log(principal, app.id)
    if log:
        st.code(log)
    else:
        st.caption("No runtime log is available.")


def _account(runtime: UIRuntime, principal: Principal) -> None:
    st.title("Account")
    with st.form("platform-password-change"):
        current = st.text_input("Current password", type="password")
        new = st.text_input("New password", type="password")
        confirmation = st.text_input("Confirm new password", type="password")
        submitted = st.form_submit_button("Change password")
    if submitted:
        if new != confirmation:
            st.error("Password confirmation does not match.")
            return
        try:
            runtime.authentication.change_password(
                user_id=principal.user_id,
                current_password=current,
                new_password=new,
            )
        except _USER_ERRORS as exc:
            _error(exc)
        else:
            st.session_state.pop(_TOKEN, None)
            _flash("Password changed. Sign in again.")
            st.rerun()


def _error(error: Exception) -> NoReturn:
    safe = redact_text(str(error))
    st.error("The operation could not be completed.")
    st.code(safe or "No diagnostic detail was returned.")
    st.stop()


def _flash(message: str) -> None:
    st.session_state[_FLASH] = message


def _show_flash() -> None:
    message = st.session_state.pop(_FLASH, None)
    if isinstance(message, str):
        st.success(message)


def _clear_sensitive_admin_state() -> None:
    for key in _SENSITIVE_ADMIN_STATE:
        st.session_state.pop(key, None)


def _select_app(app_id: int) -> None:
    st.session_state[_APP] = app_id
    st.session_state[_VIEW] = "App configuration"


if __name__ == "__main__":
    main()
