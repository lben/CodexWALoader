"""Thin administrator panels backed only by authorized services."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import NoReturn

import streamlit as st

from waloader.domain import (
    ArchivePurpose,
    ArchiveScope,
    ArchiveSelection,
    Role,
)
from waloader.services.authorization import Principal
from waloader.services.backups import RestorePlan
from waloader.services.factory_reset import FactoryResetPlan
from waloader.ui.runtime import UIRuntime

ErrorPresenter = Callable[[Exception], NoReturn]
_ADMIN_FLASH = "_waloader_admin_flash"
_RESET_PLAN = "_waloader_factory_reset_plan"
_RESET_REQUEST = "_waloader_factory_reset_request"
_RESET_PLAN_PASSWORD = "_waloader_factory_reset_plan_password"
_RESET_APPLY_PASSWORD = "_waloader_factory_reset_apply_password"
_RESET_CONFIRMATION = "_waloader_factory_reset_confirmation"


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
            "Migration",
            "Maintenance",
            "Factory reset",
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
        _migration(runtime, principal, show_error)
    with tabs[7]:
        _maintenance(runtime, principal, show_error)
    with tabs[8]:
        _factory_reset(runtime, principal, show_error)
    with tabs[9]:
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
    st.header("Platform users")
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
    st.header("Database-managed configuration")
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
        width="stretch",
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
    if first.button("Save configuration override", width="stretch"):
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
        width="stretch",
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
    st.header("Applications and health")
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
        width="stretch",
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
                runtime.requests.hard_delete(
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
    st.header("Caddy routing")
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
    if first.button("Validate Caddy configuration", width="stretch"):
        try:
            runtime.administration.caddy_validate(principal)
        except Exception as exc:
            show_error(exc)
        else:
            st.success("Caddy configuration is valid.")
    if second.button("Start Caddy", width="stretch"):
        try:
            pid = runtime.administration.caddy_start(principal)
        except Exception as exc:
            show_error(exc)
        else:
            _flash(f"Caddy started as PID {pid}.")
            st.rerun()
    if third.button("Reload Caddy", width="stretch"):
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
    st.header("Backups and restore planning")
    scope = st.selectbox(
        "Backup scope",
        tuple(ArchiveScope),
        format_func=lambda item: item.value.replace("-", " ").title(),
    )
    app_scope = scope in {ArchiveScope.APPS, ArchiveScope.APPS_WITH_DATA}
    app_options = tuple(item.slug for item in runtime.administration.apps(principal))
    all_apps = st.checkbox(
        "Include all active and retained apps",
        disabled=not app_scope,
    )
    selected_apps = st.multiselect(
        "Apps to include",
        app_options,
        disabled=not app_scope or all_apps,
    )
    if scope is ArchiveScope.PLATFORM:
        st.caption("Platform/admin state only; no child-app records or files.")
    elif scope is ArchiveScope.APPS:
        st.caption(
            "App definitions only; datasets and other mutable app data excluded."
        )
    elif scope is ArchiveScope.APPS_WITH_DATA:
        st.caption("Selected app definitions plus datasets, users, and attachments.")
    else:
        st.caption("Complete platform/admin, app definition, and app-data state.")
    if st.button("Create verified backup"):
        try:
            selection = ArchiveSelection(
                scope,
                tuple(selected_apps),
                all_apps=all_apps,
            )
            info = runtime.administration.backup_create(
                principal,
                selection=selection,
            )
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
                "scope": item.scope.value,
                "selected apps": ", ".join(item.selected_apps) or "all/none",
                "app data": item.includes_app_data,
                "purpose": item.purpose.value,
                "protected until": item.protected_until or "",
                "error": item.error,
            }
            for item in backups
        ],
        hide_index=True,
        width="stretch",
    )
    by_name = {item.name: item for item in backups}
    name = st.selectbox("Backup", tuple(by_name))
    selected_backup = by_name[name]
    if selected_backup.protected_until:
        st.info(
            "This archive is retention-protected until "
            f"{selected_backup.protected_until}; normal backup cleanup cannot "
            "delete it earlier."
        )
    first, second = st.columns(2)
    if first.button("Verify selected backup", width="stretch"):
        try:
            runtime.administration.backup_verify(principal, name)
        except Exception as exc:
            show_error(exc)
        else:
            st.success("Backup manifest, files, checksums, and database are valid.")
    if second.button("Plan restore", width="stretch"):
        try:
            plan = runtime.administration.restore_plan(principal, name)
        except Exception as exc:
            show_error(exc)
        else:
            st.json(_restore_preview(plan))
            st.warning(
                "Restore application is intentionally offline-only. Stop "
                "`waloader serve`, then run the confirmed CLI restore command."
            )


def _migration(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    st.header("Portable migration")
    st.caption(
        "Exports use the verified archive engine. Import plans are read-only; "
        "confirmed application remains offline so the live UI never replaces "
        "its own database or app files."
    )
    kind = st.selectbox(
        "Migration export kind",
        ("Whole installation", "Selected apps"),
    )
    export_name = st.text_input("Migration archive name (optional)")
    app_options = tuple(item.slug for item in runtime.administration.apps(principal))
    all_apps = st.checkbox(
        "Export all active and retained apps",
        disabled=kind == "Whole installation",
    )
    selected_apps = st.multiselect(
        "Apps to migrate",
        app_options,
        disabled=kind == "Whole installation" or all_apps,
    )
    include_data = st.checkbox(
        "Include app data",
        disabled=kind == "Whole installation",
    )
    if st.button("Export migration archive"):
        try:
            if kind == "Whole installation":
                exported = runtime.migrations.export_installation(
                    principal,
                    name=export_name or None,
                )
            else:
                exported = runtime.migrations.export_apps(
                    principal,
                    app_slugs=selected_apps,
                    all_apps=all_apps,
                    include_data=include_data,
                    name=export_name or None,
                )
        except Exception as exc:
            show_error(exc)
        else:
            _flash(f"Migration archive exported: {exported.name}")
            st.rerun()

    archives = tuple(
        item
        for item in runtime.administration.backup_list(principal)
        if item.valid and item.purpose is ArchivePurpose.MIGRATION
    )
    if not archives:
        st.info("No valid migration archives are available.")
        return
    by_name = {item.name: item for item in archives}
    archive_name = st.selectbox("Migration archive", tuple(by_name))
    archive = by_name[archive_name]
    st.json(
        {
            "scope": archive.scope.value,
            "selected_apps": list(archive.selected_apps),
            "includes_app_data": archive.includes_app_data,
            "archive_id": archive.archive_id,
        }
    )
    owner_maps = st.text_area(
        "Owner mappings (one SOURCE=TARGET per line)",
    )
    slug_maps = st.text_area(
        "Slug mappings (one SOURCE=TARGET per line)",
    )
    name_maps = st.text_area(
        "Name mappings (one SOURCE_SLUG=TARGET_NAME per line)",
    )
    verify_column, plan_column = st.columns(2)
    if verify_column.button("Verify migration archive", width="stretch"):
        try:
            if archive.scope is ArchiveScope.FULL:
                runtime.migrations.verify_installation(principal, archive_name)
            else:
                runtime.migrations.verify_apps(principal, archive_name)
        except Exception as exc:
            show_error(exc)
        else:
            st.success("Migration archive structure, checksums, and records are valid.")
    if plan_column.button("Plan migration import", width="stretch"):
        try:
            if archive.scope is ArchiveScope.FULL:
                plan = runtime.migrations.plan_installation(
                    principal,
                    archive_name,
                )
            else:
                plan = runtime.migrations.plan_apps(
                    principal,
                    archive_name,
                    owner_map=_mapping_lines(owner_maps),
                    slug_map=_mapping_lines(slug_maps),
                    name_map=_mapping_lines(name_maps),
                )
        except Exception as exc:
            show_error(exc)
        else:
            st.json(_restore_preview(plan))
            if plan.import_plan is not None and plan.import_plan.applicable:
                st.success("The migration plan is applicable.")
            else:
                st.warning(
                    "Resolve every reported conflict and create a fresh plan "
                    "before importing."
                )
            st.warning(
                "Stop `waloader serve`, then run the matching confirmed "
                "`waloader migration ... import` command with the same mappings. "
                "Add `--prepare` to build and test current environments before "
                "commit."
            )


def _maintenance(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    st.header("Retention maintenance")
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
                result = runtime.requests.run_maintenance(principal)
            except Exception as exc:
                show_error(exc)
            else:
                st.success("Maintenance completed.")
                if bool(result.get("ran")):
                    st.json(
                        {
                            "backup_created": result.get("backup_created"),
                            "backups_deleted": result.get("backups_deleted", []),
                            "apps_hard_deleted": result.get(
                                "apps_hard_deleted",
                                [],
                            ),
                            "logs_deleted": result.get("logs_deleted", 0),
                        }
                    )


def _factory_reset(
    runtime: UIRuntime,
    principal: Principal,
    show_error: ErrorPresenter,
) -> None:
    st.header("Administrator factory reset")
    st.error(
        "Factory reset removes every platform account and all child-app state. "
        "A verified full backup is mandatory before any destructive switch."
    )
    st.write(
        "Preserved: all backup archives, installed WALoader code, static "
        "TOML/environment configuration, uv cache, and opaque private "
        "prerequisite references."
    )
    st.caption(
        "The protected backup retention is "
        f"{runtime.config.retention.factory_reset_backup_days} days."
    )
    controller = runtime.administration.controller(principal)
    if controller.running:
        st.info(
            "The supervisor is ready for controlled shutdown. It will stop this "
            "UI, release the controller, create and verify the protected backup, "
            "then complete the reset offline."
        )
    else:
        st.warning(
            "The controller is not running. Start with `waloader serve` for the "
            "web workflow, or use the offline factory-reset CLI."
        )
    pending_request = st.session_state.get(_RESET_REQUEST)
    if isinstance(pending_request, str):
        st.success(f"Factory-reset request {pending_request} was accepted.")
        st.info(
            "Waiting for controlled supervisor shutdown. After completion, run "
            "`waloader admin bootstrap`; restore the protected full backup if "
            "recovery is required."
        )

    with st.form("factory-reset-plan"):
        planning_password = st.text_input(
            "Current administrator password for reset plan",
            type="password",
            key=_RESET_PLAN_PASSWORD,
        )
        create_plan = st.form_submit_button("Create factory-reset plan")
    if create_plan:
        try:
            plan = runtime.factory_reset.plan(
                principal,
                password=planning_password,
            )
        except Exception as exc:
            show_error(exc)
        else:
            st.session_state[_RESET_PLAN] = plan
            st.session_state.pop(_RESET_REQUEST, None)
            st.rerun()

    plan_value = st.session_state.get(_RESET_PLAN)
    if not isinstance(plan_value, FactoryResetPlan):
        st.info(
            "Reauthenticate to create a ten-minute, state-bound reset plan. "
            "No reset can be queued without it."
        )
        return
    st.subheader("Current reset plan")
    st.json(
        {
            "plan_id": plan_value.plan_id,
            "state_generation": plan_value.state_generation,
            "expires_at": plan_value.expires_at,
            "mandatory_backup": {
                "scope": "full",
                "purpose": "factory-reset",
                "protected_until": plan_value.protected_until,
            },
            "delete_counts": dict(plan_value.delete_counts),
            "delete_paths": list(plan_value.delete_paths),
            "preserved": list(plan_value.preserved),
        }
    )
    st.warning(
        "Review the plan above. Any intervening state change makes it stale. "
        f'Type exactly "{plan_value.confirmation_phrase}" below.'
    )
    with st.form("factory-reset-apply"):
        apply_password = st.text_input(
            "Current administrator password for reset apply",
            type="password",
            key=_RESET_APPLY_PASSWORD,
        )
        phrase = st.text_input(
            "Factory-reset confirmation phrase",
            key=_RESET_CONFIRMATION,
        )
        queue_reset = st.form_submit_button("Queue factory reset")
    if queue_reset:
        try:
            request = runtime.factory_reset.request_online(
                principal,
                plan_token=plan_value.token,
                confirmation=phrase,
                password=apply_password,
            )
        except Exception as exc:
            show_error(exc)
        else:
            st.session_state[_RESET_REQUEST] = request.request_id
            st.session_state.pop(_RESET_PLAN, None)
            st.success(
                f"Factory-reset request {request.request_id} accepted for "
                "controlled offline completion."
            )
            st.info(
                "The UI will disconnect. After reset, bootstrap a new "
                "administrator. The protected backup and recovery metadata "
                "remain available."
            )


def _diagnostics(runtime: UIRuntime, principal: Principal) -> None:
    st.header("Diagnostics and audit")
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
        st.dataframe(audit, hide_index=True, width="stretch")
    else:
        st.info("No audit events exist.")


def _flash(message: str) -> None:
    st.session_state[_ADMIN_FLASH] = message


def _mapping_lines(value: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in value.splitlines():
        line = raw.strip()
        if not line:
            continue
        source, separator, target = line.partition("=")
        if (
            not separator
            or not source.strip()
            or not target.strip()
            or source != source.strip()
            or target != target.strip()
        ):
            raise ValueError("migration mappings must use one SOURCE=TARGET per line")
        key = source.casefold()
        if key in {item.casefold() for item in result}:
            raise ValueError("migration mapping contains a duplicate source")
        result[source] = target
    return result


def _restore_preview(plan: RestorePlan) -> dict[str, object]:
    backup = plan.backup
    import_plan = plan.import_plan
    return {
        "archive": backup.name,
        "scope": backup.scope.value,
        "target_data_dir": str(plan.target_data_dir),
        "safety_backup_required": plan.safety_backup_required,
        "external_prerequisites": list(plan.external_prerequisites),
        "replaced_items": list(plan.replaced_items),
        "included_categories": (
            list(import_plan.included_categories) if import_plan is not None else []
        ),
        "target_paths": (
            list(import_plan.target_paths) if import_plan is not None else []
        ),
        "id_remapping": (
            list(import_plan.id_remapping) if import_plan is not None else []
        ),
        "unsupported_dependencies": (
            list(import_plan.unsupported_dependencies)
            if import_plan is not None
            else []
        ),
        "applicable": import_plan.applicable if import_plan is not None else True,
        "conflicts": (
            [
                {
                    "kind": item.kind,
                    "source": item.source_value,
                    "target": item.target_value,
                    "resolution": item.resolution_required,
                }
                for item in import_plan.conflicts
            ]
            if import_plan is not None
            else []
        ),
    }
