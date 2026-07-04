# Backup, restore, retention, and recovery

WALoader backups are verified directories, not copies of a live SQLite file.
The default location is `<data_dir>/backups/<timestamp>-g<generation>`.
Directories beginning with `.incomplete-` are staging debris and are never
listed as complete backups.

Format-v2 archives carry an ID, purpose, scope, selected apps, included and
excluded categories, applied migrations, external prerequisites, and optional
protection expiry. Existing format-v1 full backups remain verifiable and
restorable.

| Scope | Platform/admin state | App definitions | App data |
| --- | --- | --- | --- |
| `full` | All | All active and retained apps | Included |
| `platform` | All | None | None |
| `apps` | None | Selected apps or all apps | Excluded |
| `apps-with-data` | None | Selected apps or all apps | Included |

App definitions include immutable versions, bundles, project assets, source,
manifests, deployment history, and Dataset Concept definitions. App data
includes dataset versions, app users and observations, evidence attachments,
app-scoped uploads, and notification history.

## Backup contents and consistency

Every WALoader database transaction and SDK child-login write participates in
the portable `<data_dir>/maintenance.lock`. Backup creation holds that lock
while it:

1. creates a consistent full SQLite snapshot or canonical selective logical
   records without copying excluded database rows;
2. runs SQLite integrity and logical-record validation;
3. writes portable nonsecret effective configuration;
4. copies only the app artifacts and optional data allowed by the scope;
5. excludes logs, virtual environments, the uv cache, temporary files, and all
   private-file contents;
6. hashes and sizes every file, hashes the manifest, verifies the whole staged
   backup, then publishes it with an atomic rename.

The configuration snapshot records `data_dir` logically as `.`. Opaque uv and
certificate path references are listed as external prerequisites; WALoader
does not open or copy the referenced files.

`backup create` uses the stable state-generation counter. Scheduled daily
maintenance skips creation when the newest valid backup already represents
that generation. Retention examines only verified backups and never deletes the
newest valid backup.

Factory-reset backups are always full, have purpose `factory-reset`, and carry
an immutable `protected_until` timestamp calculated when the reset is applied.
Normal `backup_days` cleanup skips them until that timestamp even when the
normal retention period is shorter. Changing
`retention.factory_reset_backup_days` affects only future reset backups.
Malformed/tampered protection metadata makes an archive invalid; cleanup does
not delete invalid archives automatically.

## Commands

PowerShell:

```powershell
uv run waloader backup create --config config/waloader.toml
uv run waloader backup create --scope platform --as-admin ADMIN `
  --config config/waloader.toml
uv run waloader backup create --scope apps --app APP_SLUG --as-admin ADMIN `
  --config config/waloader.toml
uv run waloader backup create --scope apps-with-data --all-apps `
  --as-admin ADMIN --config config/waloader.toml
uv run waloader backup list --config config/waloader.toml
uv run waloader backup verify BACKUP_NAME --config config/waloader.toml
uv run waloader restore plan BACKUP_NAME --config config/waloader.toml
uv run waloader restore verify BACKUP_NAME --config config/waloader.toml
uv run waloader restore apply BACKUP_NAME --confirm --config config/waloader.toml
uv run waloader cleanup run --as-admin ADMIN --config config/waloader.toml
```

The bash/macOS forms are identical.

`--app` may be repeated. App scopes require either one or more `--app`
arguments or `--all-apps`. Selective operations require an active
administrator identity. Creation and verification enforce
`archives.max_archive_mb`, `archives.max_files`, and
`archives.max_record_rows`.

The Administration Backups tab exposes the same scopes and selected/all-app
rules. Its archive table includes scope, selected apps, app-data inclusion,
purpose, and protection expiry. Restore and migration application remain
offline; the web views verify and plan through the same services without
starting a shell command.

## Restore safety

Restore requires the controller and every recorded child process to be stopped.
`restore plan` checks the format, manifest and file checksums, SQLite integrity,
supported schema migrations, required free space, and external prerequisites.
`restore apply` requires explicit confirmation and always creates a verified
pre-restore safety backup.

A `platform` restore is replacement-only and is rejected when the target still
contains apps, preventing orphaned ownership. An app archive is merged with new
database IDs. Its plan rejects owner, slug, name, notification, or duplicate-
archive conflicts without changing the target. Matching source/target owner
usernames are mapped automatically; explicit mappings use:

```powershell
uv run waloader restore plan APP_BACKUP --as-admin ADMIN `
  --owner-map SOURCE_OWNER=TARGET_OWNER `
  --slug-map SOURCE_SLUG=TARGET_SLUG `
  --name-map SOURCE_SLUG="Target App Name" `
  --config config/waloader.toml
```

Apply repeats the same mappings and adds `--confirm`. Imported active apps are
stopped, receive target ports through the normal reservation service, and
never trust source ports or process identities. Environments are not copied.
Retained apps remain retained. Database IDs and attachment paths are remapped
while hashes and immutable app artifacts remain unchanged.

The structured plan reports included categories, every planned target path,
the tables whose integer IDs will be newly allocated, unsupported target
dependency-policy findings, required bytes, prerequisites, conflicts, and the
objects to be replaced. App merge plans report no replacements: they reject
existing names, slugs, notification identities, and paths instead of
overwriting them. Platform restore is replacement-only, so target username or
email collisions are removed with the rest of the stopped, app-empty platform
state rather than silently merged.

State is copied to a staging directory, older schemas are migrated, recorded
PIDs/controller leases are removed, and observed app state is reset to
`stopped`. Desired state is preserved. With the default
`runtime.auto_resume_after_restart = false`, operators inspect and explicitly
resume previously desired-running apps. WALoader never trusts backed-up PIDs.

The database, apps, attachments, uploads, and deleted-app archives are switched
using same-filesystem renames under the maintenance lock. Because common
filesystems do not offer one transaction spanning several directories, WALoader
keeps every prior item in a rollback directory until all replacements and the
restored integrity, relationship, ownership, and published-file hash checks
succeed. Selective imports perform those final checks before their database
transaction commits. Any exception moves the prior installation back. The
pre-restore backup remains the final manual recovery point.

## Portable migration

Migration uses the same format-v2 archive, verifier, conflict planner, staged
file publisher, and rollback code as backup/restore. A migration archive is a
directory; copy that complete directory without editing it. Full migration
requires a target database with no child apps. A temporary target administrator
authorizes the operation and is replaced by the imported source accounts.

Same-host or cross-host Windows PowerShell workflow:

```powershell
# Source
uv run waloader migration installation export --name MOVE-ALL `
  --as-admin SOURCE_ADMIN --config config/waloader.toml

# Copy recursively to <target-data>\backups\MOVE-ALL. For another host, use
# the corporate-approved transfer mechanism and preserve every file name.
Copy-Item -Recurse -LiteralPath "<source-data>\backups\MOVE-ALL" `
  -Destination "<target-data>\backups\MOVE-ALL"

# Clean, stopped target
uv run waloader db migrate --config config/waloader.toml
uv run waloader admin bootstrap --username TEMP_ADMIN `
  --email temp-admin@example.test --config config/waloader.toml
uv run waloader migration installation verify MOVE-ALL `
  --as-admin TEMP_ADMIN --config config/waloader.toml
uv run waloader migration installation plan MOVE-ALL `
  --as-admin TEMP_ADMIN --config config/waloader.toml
uv run waloader migration installation import MOVE-ALL --confirm --prepare `
  --as-admin TEMP_ADMIN --config config/waloader.toml
```

bash/macOS workflow:

```bash
# Source
uv run waloader migration installation export --name MOVE-ALL \
  --as-admin SOURCE_ADMIN --config config/waloader.toml

# Copy or transfer the complete archive directory.
cp -R -- "<source-data>/backups/MOVE-ALL" "<target-data>/backups/MOVE-ALL"

# Clean, stopped target
uv run waloader db migrate --config config/waloader.toml
uv run waloader admin bootstrap --username TEMP_ADMIN \
  --email temp-admin@example.test --config config/waloader.toml
uv run waloader migration installation verify MOVE-ALL \
  --as-admin TEMP_ADMIN --config config/waloader.toml
uv run waloader migration installation plan MOVE-ALL \
  --as-admin TEMP_ADMIN --config config/waloader.toml
uv run waloader migration installation import MOVE-ALL --confirm --prepare \
  --as-admin TEMP_ADMIN --config config/waloader.toml
```

For selected apps, omit `--include-data` for definitions only, or add it for
datasets, app users/observations, evidence, and app-scoped uploads:

Each source selector may be a repeatable stable `--app SLUG` or source-local
`--app-id ID`; do not select the same app twice. IDs are only export selectors:
the target always allocates new IDs and the plan describes that remapping.

```powershell
# Source
uv run waloader migration app export --name MOVE-APPS `
  --app APP_ONE --app-id 42 --include-data --as-admin SOURCE_ADMIN `
  --config config/waloader.toml

# Target, after recursively copying MOVE-APPS into its backups directory
uv run waloader migration app verify MOVE-APPS --as-admin TARGET_ADMIN `
  --config config/waloader.toml
uv run waloader migration app plan MOVE-APPS --as-admin TARGET_ADMIN `
  --owner-map SOURCE_OWNER=TARGET_OWNER `
  --slug-map APP_ONE=APP_ONE_IMPORTED `
  --name-map APP_ONE="Imported App One" --config config/waloader.toml
uv run waloader migration app import MOVE-APPS --confirm --prepare `
  --as-admin TARGET_ADMIN --owner-map SOURCE_OWNER=TARGET_OWNER `
  --slug-map APP_ONE=APP_ONE_IMPORTED `
  --name-map APP_ONE="Imported App One" --config config/waloader.toml
```

bash/macOS uses the same arguments with `\` line continuations:

```bash
uv run waloader migration app export --name MOVE-APPS \
  --app APP_ONE --app-id 42 --include-data --as-admin SOURCE_ADMIN \
  --config config/waloader.toml
uv run waloader migration app plan MOVE-APPS --as-admin TARGET_ADMIN \
  --owner-map SOURCE_OWNER=TARGET_OWNER --slug-map APP_ONE=APP_ONE_IMPORTED \
  --name-map APP_ONE="Imported App One" --config config/waloader.toml
uv run waloader migration app import MOVE-APPS --confirm --prepare \
  --as-admin TARGET_ADMIN --owner-map SOURCE_OWNER=TARGET_OWNER \
  --slug-map APP_ONE=APP_ONE_IMPORTED \
  --name-map APP_ONE="Imported App One" --config config/waloader.toml
```

`--prepare` rebuilds and tests each current environment through the normal uv
and SDK path before the import commits. Without it, imported versions are
marked `preparation_required`; redeploy them before resume. Preparation failure
rolls back imported database IDs, files, and ports. Full imports allocate fresh
target ports, preserve source desired state but force stopped observed state,
and clear sessions, leases, commands, PIDs, and host-specific environments.

An archive ID plus manifest hash makes import idempotency explicit: importing
the same archive twice is rejected as `duplicate-import`. App imports allocate
new integer IDs and preserve internal relationships; they never modify source
state or unrelated target apps. Private uv configuration, certificate files,
credentials, and other opaque external prerequisites are not inside the
archive and must be provisioned separately on the target.

## Disaster-recovery drill

On a nonproduction data root:

1. create representative users, apps/versions, datasets, attachments, and
   desired states;
2. create and verify a named backup;
3. create a clean data root on the target machine or path;
4. copy only the verified backup directory to its `backups` directory;
5. run `restore plan`, satisfy reported external prerequisites, then run
   `restore apply --confirm`;
6. verify users, app ownership/versions and hashes, dataset pointers/bytes,
   attachments, desired states, and stopped observed states;
7. run `db status`, `app list`, and explicitly resume approved apps.

The automated recovery test performs this drill into a different temporary
data root and also injects a mid-switch failure to prove the existing
installation is restored.

## Deletion and cleanup

Soft deletion stops the app, moves its directory to
`<data_dir>/deleted-apps/<id>-<slug>`, hides it, preserves its port and metadata,
and records `hard_delete_after`. Restore moves the retained archive back and
leaves the app stopped. Explicit or due hard deletion is idempotent, removes
the database graph and archive, and releases its port reservation.

Daily controller maintenance runs backup-if-changed, verified-backup retention,
due hard deletion, and independent log retention. `cleanup run` submits the
same idempotent operation to the live controller.
