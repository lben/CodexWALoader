# Administration and operator runbook

Only active WALoader administrators can open the Administration page or invoke
its service operations. The page is a thin client over centrally authorized
services; hiding a control is never the authorization boundary.

## Overview and controller

The overview shows controller lease state, heartbeat/expiry, pending and failed
commands, and Caddy status. **Request reconciliation** queues an idempotent
command for the single controller. If the controller is stopped, the page
shows a prominent error and the command remains pending until `waloader serve`
is running.

Normal foreground startup is:

```powershell
uv run waloader serve --config config/waloader.toml
```

The Linux/bash and macOS command is identical. See
[`process-management.md`](process-management.md) for optional user-level
startup definitions and reboot limitations.

## Platform users

Administrators can create, edit, deactivate/reactivate, and reset WALoader
platform accounts. Role changes, deactivation, and password reset revoke
affected sessions. WALoader prevents self-deactivation, self-demotion, and
removal of the last active administrator.

Destructive account status changes and password resets require explicit
confirmation. Passwords are never displayed or logged.

Equivalent local shell commands are available for recovery and automation:

```powershell
uv run waloader admin user list --as-admin admin --config config/waloader.toml
uv run waloader admin user create --username owner --email owner@example.test `
  --role app_owner --as-admin admin --config config/waloader.toml
uv run waloader admin user deactivate USER_ID --confirm --as-admin admin `
  --config config/waloader.toml
uv run waloader admin user reset-password USER_ID --confirm --as-admin admin `
  --config config/waloader.toml
```

The create/reset commands prompt twice without echo. `--password-stdin` is
available only for a protected automation input source. These commands rely on
OS access to the WALoader installation and require an active administrator
username for service authorization and audit attribution.

## Configuration and restart state

The Configuration tab shows every database-mutable setting, effective value,
override state, and restart requirement. It validates the entire resulting
configuration before saving. Clearing an override requires confirmation and
reveals the underlying TOML/environment/default value on rerun.

Caddy enablement and public-host changes are visibly restart-required. A
production public URL that does not begin with HTTPS produces the same
prominent transport warning throughout the signed-in interface.

## Apps, health, and Caddy

The Apps & health tab shows every active or retained app, owner, desired and
observed states, current version/port, last health evidence, and redacted
failure reason. A manual health check independently reports process identity,
socket, and HTTP results. Permanent deletion is available only for an already
soft-deleted app and requires a named confirmation.

The Caddy tab shows enabled/running state, managed PID, generated configuration
preview, and validate/start/reload/confirmed-stop operations. WALoader manages
only the process identity it recorded; it never kills an unverified process.
Externally terminated corporate HTTPS remains supported and WALoader does not
attempt certificate issuance.

## Backups, restore planning, and retention

Administrators can create verified full, platform-only, app-definition, or
app-with-data archives; inspect scope, selected apps, validity, size,
generation, purpose, and protection; re-verify checksums and SQLite/logical
integrity; and produce a restore/import plan with external prerequisites,
conflicts, and replaced items. CLI app selection uses repeatable `--app` or
`--all-apps`; migration export also accepts repeatable source-local
`--app-id`. See `backup-restore.md` for the exact scope table and mapping
commands.

The Backups tab exposes the same four scopes. App scopes require an explicit
multi-selection or **all active and retained apps**. Its table shows selected
apps, app-data inclusion, purpose, and protection expiry; selecting a protected
archive explains why normal retention cannot remove it.

The Migration tab exports whole-installation or selected-app migration
archives, verifies them, and previews target compatibility, prerequisites,
owner/slug/name mappings, replacements, and conflicts. Import remains
offline-only because even an app merge requires a stopped controller under the
archive transaction contract. The UI provides the exact next-step command and
does not spawn a CLI subprocess.

An applicable app plan also lists included categories, target paths, tables
whose IDs are remapped, and target dependency-policy incompatibilities. App
imports never list replacements; an occupied target is a blocking conflict.

Applying a restore is intentionally unavailable from the running web process:
the controller and child apps must be stopped. After reviewing the UI plan,
stop `waloader serve` and use:

```powershell
uv run waloader restore apply BACKUP_NAME --confirm `
  --config config/waloader.toml
```

The command is identical in bash. It creates a safety backup, stages the
replacement, migrates and verifies it, and rolls back all switched items on
failure.

Portable installation and app transfers use the administrator-only
`waloader migration installation ...` and `waloader migration app ...`
commands over those same services. Always run `verify`, then `plan`, before the
confirmed import. The plan exposes owner/slug/name conflicts and prerequisites;
the optional `--prepare` rebuilds current environments before commit. See the
copyable PowerShell and bash/macOS runbooks in
[`backup-restore.md`](backup-restore.md#portable-migration).

The Maintenance tab displays effective retention periods. Manual maintenance
requires confirmation, creates a changed-state backup when needed, deletes
only eligible verified old backups, hard-deletes expired retained apps, and
cleans logs independently. The request is executed by the single live
controller rather than by a Streamlit rerun.

## Factory reset

Factory reset removes every platform account, app, version, dataset, app user,
attachment, upload, deleted-app archive, runtime, generated Caddy file, and
log. It preserves the installed WALoader package, static TOML/environment
configuration, uv cache, opaque private prerequisite references, and every
backup archive.

The operation is deliberately two-step and administrator-only. Planning
requires the current password and returns a one-time token bound to that
administrator, the current state generation, and a ten-minute expiry. Any
intervening state change makes the plan stale. Apply requires the same current
password and the exact case-sensitive phrase `RESET WALOADER`; passwords are
prompted without echo or may come from a protected stdin source, never a
command-line argument.

Windows PowerShell, with `waloader serve` stopped:

```powershell
$plan = uv run waloader admin factory-reset plan --as-admin ADMIN `
  --config config/waloader.toml | ConvertFrom-Json
uv run waloader admin factory-reset apply --as-admin ADMIN `
  --plan-token $plan.plan_token --confirm "RESET WALOADER" `
  --config config/waloader.toml
```

bash/macOS, with `waloader serve` stopped:

```bash
PLAN_TOKEN="$(
  uv run waloader admin factory-reset plan --as-admin ADMIN \
    --config config/waloader.toml |
  python -c 'import json,sys; print(json.load(sys.stdin)["plan_token"])'
)"
uv run waloader admin factory-reset apply --as-admin ADMIN \
  --plan-token "$PLAN_TOKEN" --confirm "RESET WALOADER" \
  --config config/waloader.toml
```

Apply refuses a live controller. The web workflow uses the same plan and
authorization but writes a durable request; the foreground supervisor stops
the UI, releases its controller lease, completes the reset offline, and exits.
It never replaces its own live database inside a Streamlit rerun.

The Factory reset tab shows deletion counts/paths, preserved categories,
controller readiness, the mandatory full backup purpose and calculated
protection expiry, and plan expiry/generation. It has separate password fields
for planning and applying plus the exact typed confirmation. Accepted requests
show controlled-shutdown, bootstrap, and protected-backup recovery guidance.
Passwords are never placed in audit rows, request rows, or CLI arguments; the
one-time raw plan token exists only in the current administrator session and is
cleared on sign-out.

Before stopping owned child/Caddy processes or switching state, WALoader creates
and re-verifies a full `factory-reset` backup. Its `protected_until` is based on
`retention.factory_reset_backup_days` (183 days by default) and normal
retention cannot delete it early. The database and all reset directories switch
through a durable journal. On interruption, the next CLI/UI startup restores
the prior installation unless the fresh database had already passed integrity,
empty-account/app, and protected-backup verification.

Success leaves a freshly migrated database with durable nonsecret recovery
metadata and no administrator. Run:

```powershell
uv run waloader admin bootstrap --username NEW_ADMIN `
  --email new-admin@example.test --config config/waloader.toml
```

To undo the reset, stop WALoader and use `restore plan` followed by
`restore apply PROTECTED_BACKUP --confirm`, then rebuild child environments
before resume.

## Diagnostics and audit

Diagnostics include WALoader/Python/platform versions, adapter, SQLite
integrity, migration state, state generation, free space, app-state counts,
controller/Caddy state, and last maintenance result. They contain no passwords,
tokens, private-file contents, or unredacted credential-bearing text and can be
downloaded as JSON. The adjacent audit table records recent security and
lifecycle actions with actor, target, outcome, and nonsecret details.
