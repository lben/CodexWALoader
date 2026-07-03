"""Thin administrator panels backed only by authorized services."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import NoReturn

import streamlit as st

from waloader.domain import Role
from waloader.services.authorization import Principal
from waloader.ui.runtime import UIRuntime

ErrorPresenter = Callable[[Exception], NoReturn]
_ADMIN_FLASH = "_waloader_admin_flash"


def render_admin(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    st.title("Administration")
    flash = st.session_state.pop(_ADMIN_FLASH, None)
    if isinstance(flash, str):
        st.success(flash)
    tabs = st.tabs(
        [
            "Overview",
            "Platform users",
            "Configuration",
            "Apps & health",
            "Caddy",
            "Backups",
            "Maintenance",
            "Diagnostics",
        ]
    )
    with tabs[0]:
        _overview(runtime, principal, show_error)
    with tabs[1]:
        _users(runtime, principal, show_error)
    with tabs[2]:
        _configuration(runtime, principal, show_error)
    with tabs[3]:
        _apps(runtime, principal, show_error)
    with tabs[4]:
        _caddy(runtime, principal, show_error)
    with tabs[5]:
        _backups(runtime, principal, show_error)
    with tabs[6]:
        _maintenance(runtime, principal, show_error)
    with tabs[7]:
        _diagnostics(runtime, principal)


def _overview(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    controller = runtime.administration.controller(principal)
    metrics = st.columns(4)
    metrics[0].metric("Controller", "Running" if controller.running else "Stopped")
    metrics[1].metric("Pending commands", controller.pending_commands)
    metrics[2].metric("Failed commands", controller.failed_commands)
    metrics[3].metric(
        "Caddy",
        "Running"
        if runtime.administration.caddy_status(principal)["running"]
        else "Stopped",
    )
    st.caption(
        f"Heartbeat: {controller.heartbeat_at or 'none'} · "
        f"Lease expiry: {controller.expires_at or 'none'}"
    )
    if not controller.running:
        st.error(
            "The controller is not running. Start WALoader with `waloader serve`; "
            "queued operations will not be processed until then."
        )
    if st.button("Request reconciliation"):
        try:
            command_id = runtime.administration.request_reconciliation(principal)
        except Exception as exc:
            show_error(exc)
        else:
            st.success(f"Reconciliation command {command_id} queued.")


def _users(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    st.subheader("Platform users")
    with st.form("admin-platform-user-create"):
        username = st.text_input("Platform username")
        email = st.text_input("Platform email")
        role = st.selectbox(
            "Platform role",
            tuple(Role),
            format_func=lambda item: item.value.replace("_", " ").title(),
        )
        password = st.text_input("Initial platform password", type="password")
        create = st.form_submit_button("Create platform user")
    if create:
        try:
            runtime.platform_users.create(
                principal=principal,
                username=username,
                email=email,
                role=role,
                password=password,
            )
        except Exception as exc:
            show_error(exc)
        else:
            _flash("Platform user created.")
            st.rerun()

    users = runtime.platform_users.list(principal)
    if not users:
        st.info("No platform users exist.")
        return
    users_by_id = {item.id: item for item in users}
    user_id = st.selectbox(
        "Manage platform user",
        tuple(users_by_id),
        format_func=lambda item: (
            f"{users_by_id[item].username} · "
            f"{users_by_id[item].role.value.replace('_', ' ')}"
        ),
    )
    user = users_by_id[user_id]
    with st.form(f"admin-platform-user-update-{user.id}"):
        updated_username = st.text_input(
            "Managed platform username",
            value=user.username,
        )
        updated_email = st.text_input("Managed platform email", value=user.email)
        updated_role = st.selectbox(
            "Managed platform role",
            tuple(Role),
            index=tuple(Role).index(user.role),
            format_func=lambda item: item.value.replace("_", " ").title(),
        )
        update = st.form_submit_button("Save platform user")
    if update:
        try:
            runtime.platform_users.update(
                principal=principal,
                user_id=user.id,
                username=updated_username,
                email=updated_email,
                role=updated_role,
            )
        except Exception as exc:
            show_error(exc)
        else:
            _flash("Platform user saved; role changes revoke active sessions.")
            st.rerun()

    active_confirmation = st.checkbox(
        f"Confirm {'deactivation' if user.active else 'reactivation'} of "
        f"{user.username}",
        key=f"platform-active-confirm-{user.id}",
    )
    active_label = (
        "Deactivate platform user" if user.active else "Reactivate platform user"
    )
    if st.button(active_label, key=f"platform-active-{user.id}"):
        if not active_confirmation:
            st.error("Account status changes require explicit confirmation.")
        else:
            try:
                runtime.platform_users.set_active(
                    principal=principal,
                    user_id=user.id,
                    active=not user.active,
                )
            except Exception as exc:
                show_error(exc)
            else:
                _flash("Platform user status changed.")
                st.rerun()

    with st.form(f"admin-platform-password-{user.id}"):
        new_password = st.text_input("Reset platform password", type="password")
        confirm_reset = st.checkbox(
            "Confirm password reset and session revocation",
        )
        reset = st.form_submit_button("Reset platform password")
    if reset:
        if not confirm_reset:
            st.error("Password reset requires explicit confirmation.")
        else:
            try:
                runtime.platform_users.reset_password(
                    principal=principal,
                    user_id=user.id,
                    new_password=new_password,
                )
            except Exception as exc:
                show_error(exc)
            else:
                st.success("Platform password reset; active sessions were revoked.")


def _configuration(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    st.subheader("Database-managed configuration")
    st.caption(
        "Only the allowlisted settings below can be changed here. TOML and "
        "environment settings remain visible in diagnostics and keep their "
        "documented precedence."
    )
    settings = runtime.configuration.list(principal, runtime.config)
    st.dataframe(
        [
            {
                "setting": item.key,
                "effective value": str(item.value),
                "database override": item.overridden,
                "restart required": item.restart_required,
            }
            for item in settings
        ],
        hide_index=True,
        use_container_width=True,
    )
    by_key = {item.key: item for item in settings}
    selected_key = st.selectbox("Configuration setting", tuple(by_key))
    selected = by_key[selected_key]
    if isinstance(selected.value, bool):
        value: object = st.checkbox(
            "Override value",
            value=selected.value,
            key=f"setting-bool-{selected.key}",
        )
    elif isinstance(selected.value, int):
        value = st.number_input(
            "Override value",
            min_value=1,
            value=selected.value,
            step=1,
            key=f"setting-int-{selected.key}",
        )
    elif isinstance(selected.value, float):
        value = st.number_input(
            "Override value",
            min_value=0.01,
            value=selected.value,
            key=f"setting-float-{selected.key}",
        )
    else:
        value = st.text_input(
            "Override value",
            value=str(selected.value),
            key=f"setting-text-{selected.key}",
        )
    if selected.restart_required:
        st.warning(
            "Saving this setting requires a WALoader restart before listener "
            "and routing behavior are fully consistent."
        )
    first, second = st.columns(2)
    if first.button("Save configuration override", use_container_width=True):
        try:
            runtime.configuration.set(principal, selected.key, value)
        except Exception as exc:
            show_error(exc)
        else:
            _flash("Configuration override validated and saved.")
            st.rerun()
    clear_confirmed = st.checkbox(
        "Confirm removal of the selected database override",
        disabled=not selected.overridden,
    )
    if second.button(
        "Clear configuration override",
        disabled=not selected.overridden,
        use_container_width=True,
    ):
        if not clear_confirmed:
            st.error("Override removal requires explicit confirmation.")
        else:
            try:
                runtime.configuration.clear(principal, selected.key)
            except Exception as exc:
                show_error(exc)
            else:
                _flash("Database override removed.")
                st.rerun()
    with st.expander("Complete effective nonsecret configuration"):
        st.json(runtime.config.safe_dict())
        st.caption(
            "Settings not listed above require TOML/environment edits and restart."
        )


def _apps(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    st.subheader("Applications and health")
    apps = runtime.administration.apps(principal)
    if not apps:
        st.info("No applications exist.")
        return
    st.dataframe(
        [
            {
                "name": item.name,
                "owner": item.owner,
                "desired": item.desired_state,
                "observed": item.observed_state,
                "version": item.version,
                "port": item.port,
                "deleted": item.deleted,
                "last healthy": item.last_healthy_at,
                "last failed": item.last_failed_at,
            }
            for item in apps
        ],
        hide_index=True,
        use_container_width=True,
    )
    by_id = {item.id: item for item in apps}
    app_id = st.selectbox(
        "Inspect application",
        tuple(by_id),
        format_func=lambda item: f"{by_id[item].name} · {by_id[item].observed_state}",
    )
    app = by_id[app_id]
    if app.failure_reason:
        st.error(f"Recorded failure: {app.failure_reason}")
    if st.button("Run application health check"):
        try:
            result = runtime.administration.health(principal, app.id)
        except Exception as exc:
            show_error(exc)
        else:
            if result.healthy:
                st.success("Process, port, and HTTP health checks passed.")
            else:
                st.error(f"Health check failed: {result.reason}")
            st.json(
                {
                    "process_alive": result.process_alive,
                    "port_open": result.port_open,
                    "http_healthy": result.http_healthy,
                }
            )
    if app.deleted:
        st.warning("Hard deletion permanently removes the retained app and its state.")
        hard_confirmed = st.checkbox(
            f"Permanently delete {app.name}",
            key=f"hard-delete-confirm-{app.id}",
        )
        if st.button("Hard-delete retained app", key=f"hard-delete-{app.id}"):
            try:
                runtime.lifecycle.hard_delete(
                    principal=principal,
                    app_id=app.id,
                    confirmed=hard_confirmed,
                )
            except Exception as exc:
                show_error(exc)
            else:
                _flash("Retained application permanently deleted.")
                st.rerun()


def _caddy(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    st.subheader("Caddy routing")
    status = runtime.administration.caddy_status(principal)
    st.json(status)
    if not status["enabled"]:
        st.info(
            "Caddy management is disabled. Enable it in Configuration, restart "
            "WALoader, and ensure the configured binary is available."
        )
    with st.expander("Generated Caddyfile preview"):
        st.code(runtime.administration.caddy_render(principal), language="caddyfile")
    first, second, third = st.columns(3)
    if first.button("Validate Caddy configuration", use_container_width=True):
        try:
            runtime.administration.caddy_validate(principal)
        except Exception as exc:
            show_error(exc)
        else:
            st.success("Caddy configuration is valid.")
    if second.button("Start Caddy", use_container_width=True):
        try:
            pid = runtime.administration.caddy_start(principal)
        except Exception as exc:
            show_error(exc)
        else:
            _flash(f"Caddy started as PID {pid}.")
            st.rerun()
    if third.button("Reload Caddy", use_container_width=True):
        try:
            runtime.administration.caddy_reload(principal)
        except Exception as exc:
            show_error(exc)
        else:
            st.success("Caddy configuration reloaded.")
    stop_confirmed = st.checkbox("Confirm stopping the managed Caddy process")
    if st.button("Stop Caddy"):
        if not stop_confirmed:
            st.error("Stopping Caddy requires explicit confirmation.")
        else:
            try:
                runtime.administration.caddy_stop(principal)
            except Exception as exc:
                show_error(exc)
            else:
                _flash("Managed Caddy process stopped.")
                st.rerun()


def _backups(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    st.subheader("Backups and restore planning")
    if st.button("Create verified backup"):
        try:
            info = runtime.administration.backup_create(principal)
        except Exception as exc:
            show_error(exc)
        else:
            _flash(f"Verified backup created: {info.name}")
            st.rerun()
    backups = runtime.administration.backup_list(principal)
    if not backups:
        st.info("No backups exist.")
        return
    st.dataframe(
        [
            {
                "name": item.name,
                "created": item.created_at,
                "generation": item.state_generation,
                "bytes": item.size_bytes,
                "valid": item.valid,
                "error": item.error,
            }
            for item in backups
        ],
        hide_index=True,
        use_container_width=True,
    )
    by_name = {item.name: item for item in backups}
    name = st.selectbox("Backup", tuple(by_name))
    first, second = st.columns(2)
    if first.button("Verify selected backup", use_container_width=True):
        try:
            runtime.administration.backup_verify(principal, name)
        except Exception as exc:
            show_error(exc)
        else:
            st.success("Backup manifest, files, checksums, and database are valid.")
    if second.button("Plan restore", use_container_width=True):
        try:
            plan = runtime.administration.restore_plan(principal, name)
        except Exception as exc:
            show_error(exc)
        else:
            st.json(
                {
                    "backup": plan.backup.name,
                    "target_data_dir": str(plan.target_data_dir),
                    "safety_backup_required": plan.safety_backup_required,
                    "external_prerequisites": list(plan.external_prerequisites),
                    "replaced_items": list(plan.replaced_items),
                }
            )
            st.warning(
                "Restore application is intentionally offline-only. Stop "
                "`waloader serve`, then run the confirmed CLI restore command."
            )


def _maintenance(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    st.subheader("Retention maintenance")
    st.write(
        f"Backups: {runtime.config.retention.backup_days} days · "
        f"Logs: {runtime.config.retention.log_days} days · "
        f"Deleted apps: {runtime.config.retention.deleted_app_days} days · "
        f"Interval: {runtime.config.retention.backup_interval_hours} hours"
    )
    confirmed = st.checkbox(
        "Confirm running backup and retention cleanup now",
    )
    if st.button("Run maintenance now"):
        if not confirmed:
            st.error("Manual maintenance requires explicit confirmation.")
        else:
            try:
                result = runtime.administration.run_maintenance(principal)
            except Exception as exc:
                show_error(exc)
            else:
                st.success("Maintenance completed.")
                if result is not None:
                    st.json(
                        {
                            "backup_created": result.backup_created,
                            "backups_deleted": list(result.backups_deleted),
                            "apps_hard_deleted": list(result.apps_hard_deleted),
                            "logs_deleted": result.logs_deleted,
                        }
                    )


def _diagnostics(runtime: UIRuntime, principal: Principal) -> None:
    st.subheader("Diagnostics and audit")
    diagnostics = runtime.administration.diagnostics(principal)
    encoded = json.dumps(diagnostics, indent=2, sort_keys=True, default=str)
    st.code(encoded, language="json")
    st.download_button(
        "Download nonsecret diagnostics",
        data=encoded,
        file_name="waloader-diagnostics.json",
        mime="application/json",
    )
    audit = runtime.administration.recent_audit(principal)
    if audit:
        st.dataframe(audit, hide_index=True, use_container_width=True)
    else:
        st.info("No audit events exist.")


def _flash(message: str) -> None:
    st.session_state[_ADMIN_FLASH] = message
