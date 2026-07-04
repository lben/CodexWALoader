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
`--all-apps`; see `backup-restore.md` for the exact scope table and mapping
commands.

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

## Diagnostics and audit

Diagnostics include WALoader/Python/platform versions, adapter, SQLite
integrity, migration state, state generation, free space, app-state counts,
controller/Caddy state, and last maintenance result. They contain no passwords,
tokens, private-file contents, or unredacted credential-bearing text and can be
downloaded as JSON. The adjacent audit table records recent security and
lifecycle actions with actor, target, outcome, and nonsecret details.
