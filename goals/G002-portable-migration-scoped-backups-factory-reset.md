# G002 — Portable migration, scoped backups, and factory reset

## Goal

Extend the released WALoader platform with portable whole-installation and
child-application migration, selective verified backups and restores, and a
rollback-safe administrator factory reset.

Follow `AGENTS.md`. G001 remains the authority for existing behavior and
security boundaries; this goal is authoritative for the additions below. The
stages in this document are checkpoints within one goal, not separate goals.
Continue autonomously through them in dependency order.

After each stage, run all applicable tests and checks, update `PROGRESS.md`,
append `DEVLOG.md`, inspect the staged diff, and create one Git commit. Do not
commit partial work or a stage with failing applicable checks. Do not amend or
rewrite the G001 history.

## Definitions and product decisions

1. **Database migration** means applying WALoader's ordered SQL schema changes.
   Preserve the existing `waloader db migrate/status` behavior.
2. **Portable migration** means transferring state between two WALoader data
   roots or installations, including across Windows, macOS, and Linux/Red Hat.
   It does not mean running arbitrary child-authored database migration hooks.
3. **Full state** means every datum required to restore WALoader and its child
   apps: the WALoader database, portable nonsecret settings, app/version
   artifacts, datasets, app users, observations, user attachments, uploads, and
   retained deleted-app archives.
4. Full state deliberately excludes secrets and private-file contents,
   sessions, process identities, controller leases, temporary files, uv caches,
   and regenerable virtual environments. Runtime logs are diagnostic artifacts,
   not restore-critical state; keep their retention/archive behavior separate
   and document that they are excluded.
5. **Platform/admin state** means platform users and roles, password hashes,
   nonsecret database-managed settings, global dependency approvals, and
   platform-scoped audit/operational metadata. It excludes child apps and
   app-scoped data. Ephemeral sessions and runtime ownership are never restored.
6. **App definition** means app identity and configuration, immutable versions,
   original bundles, project attachments/assets, reconstructed source,
   manifests, dependency/lock metadata, deployment history needed for operator
   understanding, and dataset-concept definitions.
7. **App data** means dataset-version files and current pointers, app users,
   observations, user evidence attachments, and other app-scoped mutable
   uploads. Logs, runtime PIDs, ports, leases, and virtual environments are not
   app data.
8. CLI and Streamlit are thin clients over shared domain/services. The UI must
   not invoke a CLI subprocess. Online mutations continue through the
   controller command path where required.
9. Uploaded child code remains trusted, but imported archives are untrusted
   structured input and receive the same path, size, checksum, and containment
   defenses as uploads.
10. Existing complete backup-format-v1 archives remain verifiable and
    restorable. Introduce a new format version only when necessary and provide
    explicit compatibility behavior.

## Definition of done

The goal is complete only when:

- every required scope can be created, verified, planned, and applied through
  services and documented CLI commands;
- the admin UI exposes the suitable manual operations with authorization,
  previews, confirmations, and clear stopped/offline behavior;
- a complete installation can be migrated to a different temporary data root;
- selected child apps can be imported with and without app data while safely
  remapping database identities;
- factory reset cannot begin without a verified protected full backup and
  leaves either the prior installation or a valid fresh installation;
- the post-reset installation requires administrator bootstrap while preserving
  backup archives and external/static configuration;
- old complete backups remain compatible as documented;
- documentation, configuration, CLI help, and implementation agree;
- the full release suite and the new recovery/migration/browser drills pass;
- every stage has a successful Git commit and the final worktree is clean; and
- no known severity-1 or severity-2 defect remains.

## Required architecture and archive contract

### Shared archive model

Use one typed archive/manifest model for manual backups and portable migration
rather than creating incompatible formats.

Every archive must contain:

- format version, archive ID/name, purpose, scope, creation time, WALoader and
  Python versions, source platform, state generation, and applied SQL
  migrations;
- selected app stable identities/slugs and whether app data is included;
- explicit included and excluded logical categories;
- required external prerequisites as opaque references;
- per-file portable relative paths, byte sizes, and SHA-256 hashes;
- aggregate size and a canonical manifest checksum;
- protection metadata including `protected_until` where applicable; and
- enough logical record metadata to plan ID remapping and conflicts without
  mutating the target.

Archives must:

- be staged, fully verified, and atomically published;
- contain regular files only and reject symlinks and special files;
- reject absolute, traversal, Windows-reserved, case-fold-colliding, Unicode-
  colliding, or private paths on every platform;
- enforce configurable resource limits;
- never contain passwords in plaintext, sessions, secrets, credential-bearing
  URLs, or private-file contents;
- avoid host-specific absolute data paths;
- never trust backed-up PIDs, ports, leases, or observed runtime state; and
- import apps stopped, rebuilding virtual environments through the normal
  preparation path before an operator starts them.

### Backup scopes

`backup create` must remain backward compatible and default to `full`. Add
explicit support for:

1. `full`: platform/admin state plus all app definitions and all app data;
2. `platform`: platform/admin state only;
3. `apps`: one, several, or all active/retained apps, with app definitions and
   without app data; and
4. `apps-with-data`: the same app selection with app data.

CLI syntax may be refined for clarity, but must provide stable equivalents of:

```text
waloader backup create --scope full
waloader backup create --scope platform
waloader backup create --scope apps --app APP_SLUG [--app APP_SLUG ...]
waloader backup create --scope apps-with-data --all-apps
waloader backup list
waloader backup verify BACKUP
waloader restore plan BACKUP
waloader restore apply BACKUP --confirm ...
```

Creation, listing, verification, plans, and UI tables must display scope,
selected apps, app-data inclusion, purpose, and protection expiry.

The implementation must prove that excluded categories are absent. Do not make
a full SQLite copy the hidden payload of a selective archive. A selective
archive may use a staged purpose-built SQLite database or canonical logical
records, provided referential integrity and migrations remain testable.

### Restore and import semantics

Full restore retains the existing replacement semantics and stopped-process
preconditions.

Platform/admin restore must plan and apply a documented mode:

- replacement is allowed only in a stopped/offline installation;
- merge, if offered, must resolve username/email/role conflicts explicitly;
- it must not delete or orphan existing apps accidentally; and
- app-owned references to platform users must be preserved or mapped before
  commit.

App-scoped restore is a merge/import operation. Its plan must report:

- source apps and included categories;
- owner mapping requirements;
- slug/name collisions;
- unsupported dependencies or archive versions;
- ID remapping and target paths;
- required free space; and
- whether any target object would be replaced.

Default behavior rejects conflicts and never overwrites. Explicit conflict
choices may include choosing a target owner and a validated new slug. Do not
silently merge users, datasets, attachments, versions, or app identities.
Apply the plan transactionally with staged files and rollback on any database,
filesystem, dependency, or validation failure.

## Portable migration

Provide a documented `migration` CLI group or an equivalently clear command
surface for:

- whole-installation export, verify, plan, and import; and
- selected child-app export, verify, plan, and import, with or without app data.

Migration commands should reuse the verified archive and restore/import
services. They must not duplicate backup logic.

Whole-installation migration must:

1. export a verified full archive;
2. allow copying only that archive to a clean target installation;
3. verify target compatibility, migrations, prerequisites, paths, and space;
4. import into the clean target with rollback safety;
5. migrate older supported WALoader schemas;
6. clear runtime identities and import desired apps in stopped observed state;
7. rebuild environments lazily or through an explicit prepare operation; and
8. finish with database, file-hash, ownership, and relationship verification.

Child-app migration must:

- select one or more apps by stable slug/ID;
- support definition-only and with-data modes;
- map the source owner to an explicitly selected target owner;
- remap every integer database ID while preserving internal relationships;
- allocate target ports through the normal reservation service;
- import immutable artifacts without modifying their content;
- reject missing referenced files or undeclared files;
- leave source and unrelated target apps unchanged; and
- be idempotent through an archive/import identity or reject a duplicate with a
  precise explanation.

Document PowerShell and bash/macOS workflows for same-host and cross-host
migration. Make clear that private uv/certificate files must be provisioned
separately on the target.

## Administrator factory reset

### Required behavior

Add an administrator-only factory-reset service with CLI `plan` and `apply`
operations and a Streamlit admin workflow over the same service/controller
contract.

Factory reset must:

1. require current administrator reauthentication;
2. require an exact typed phrase such as `RESET WALOADER`;
3. bind apply to a recent plan and current state generation so a stale plan
   cannot reset changed state;
4. stop and verify WALoader-owned child processes and managed Caddy where
   applicable, without targeting unverified processes;
5. before the first destructive change, create and verify a `full` backup with
   purpose `factory-reset`;
6. set `protected_until` from
   `retention.factory_reset_backup_days`, default `183`;
7. abort with the installation unchanged if backup creation or verification
   fails;
8. reset all mutable platform and app state to a freshly migrated database;
9. remove app/version/dataset/attachment/upload/deleted-app/runtime/log state;
10. preserve every verified backup archive, especially the mandatory reset
    backup;
11. preserve the installed application, static TOML configuration, and opaque
    external/private prerequisite references;
12. require `waloader admin bootstrap` before normal login after reset; and
13. record nonsecret reset outcome/recovery metadata in a durable place visible
    after bootstrap.

Use staged directories and the same rollback discipline as restore. An
interruption or injected failure must leave the old installation usable or
leave a valid fresh installation plus the protected backup—never a mixed
half-reset state.

If an online UI request cannot safely replace its own live database and files,
implement a durable, one-time, confirmed reset request plus controlled
supervisor shutdown/offline completion. Do not perform unsafe deletion inside
a Streamlit rerun, and do not reduce the UI to an unactionable description of a
CLI command.

### Retention protection

Add `retention.factory_reset_backup_days = 183` to defaults, example
configuration, environment/database override handling where appropriate, and
configuration documentation.

Retention must:

- never delete an archive before `protected_until`;
- continue honoring protection when normal `backup_days` is shorter;
- retain the newest valid general backup under the existing rule;
- treat invalid/tampered protection metadata as an invalid archive rather than
  deleting it; and
- provide an admin-visible explanation for protected archives.

Changing the setting affects future factory-reset backups and does not shorten
an already recorded protection date.

### CLI and UI

Provide stable equivalents of:

```text
waloader admin factory-reset plan --as-admin ADMIN
waloader admin factory-reset apply --as-admin ADMIN --plan-token TOKEN \
  --confirm "RESET WALOADER"
```

Do not accept an administrator password as a normal command-line argument.
Prompt securely or support the existing protected stdin convention.

The admin UI must show:

- exactly what will be deleted and preserved;
- the mandatory backup scope and protection expiry;
- process/controller preconditions;
- a password reauthentication field;
- the exact typed confirmation;
- plan expiry/staleness errors;
- progress and controlled-shutdown behavior; and
- post-reset bootstrap and recovery instructions.

All service authorization must be server-side. Audit denied, planned,
confirmed, failed, and successful operations without passwords, tokens, or
uploaded data.

## Internal implementation stages

### Stage 0 — Contract, schema, and compatibility

- Audit the existing backup/restore, migrations, repositories, CLI/controller,
  and UI.
- Finalize typed scope/purpose/protection/import-plan models and archive
  compatibility rules.
- Add SQL migrations for archive metadata, reset plans/requests, and other
  normalized state required by the design.
- Add the factory-reset retention setting and documentation skeleton.

Acceptance: migrations work from empty and from the released G001 schema;
format-v1 backups remain supported; configuration and model tests pass.

### Stage 1 — Scoped backup and restore

- Implement all backup scopes, manifests, verification, plans, selective
  restore/import, conflict handling, and rollback.
- Extend CLI and administrator service APIs.

Acceptance: every scope round-trips in independent temporary roots; tests prove
excluded categories are absent; corruption and injected failures preserve the
target.

### Stage 2 — Portable migration

- Implement whole-installation and child-app migration commands by composing
  the archive services.
- Implement owner/slug conflict resolution, ID remapping, duplicate-import
  behavior, target port allocation, and environment rebuild/preparation.

Acceptance: full and selective cross-root drills pass with paths containing
spaces/non-ASCII characters; unrelated source/target state is unchanged.

### Stage 3 — Factory-reset service and CLI

- Implement plan binding, reauthentication, confirmation, protected safety
  backup, process preconditions, staged reset, rollback, bootstrap state, audit,
  retention protection, CLI, and controlled completion protocol.

Acceptance: success produces a clean migrated installation and recoverable
protected backup; every authorization/confirmation/backup/switch failure leaves
the original installation usable.

### Stage 4 — Admin UI and operator workflows

- Add scoped-backup, migration-plan, protected-archive, and factory-reset
  workflows to the admin UI without duplicating service logic.
- Add Streamlit application tests for success, denial, validation, empty,
  conflict, stale-plan, and failure states.

Acceptance: destructive operations cannot proceed without all confirmations;
the UI explains offline/controlled-shutdown behavior and recovery clearly.

### Stage 5 — Documentation and release hardening

- Complete all documentation and examples.
- Run full static, automated, packaging, migration, recovery, and rendered
  browser gates.
- Audit every G002 requirement against implementation, tests, CLI help,
  configuration, and documentation.

Acceptance: every definition-of-done item is evidenced, no known severity-1/2
defect remains, all stages have commits, and the worktree is clean.

## Required test inventory

At minimum, cover:

- schema migration from the released seven-migration G001 database and from
  empty, including repeatability and rollback;
- old complete archive verification/restore compatibility;
- full, platform-only, app-definition-only, and app-with-data archive creation,
  verification, manifest truthfulness, and restore/import;
- one, multiple, all, active, and retained app selection;
- proof that platform data, unselected apps, datasets, app users, observations,
  attachments, uploads, logs, secrets, private paths, environments, caches,
  PIDs, ports, and sessions are included or excluded exactly as specified;
- archive tampering, missing/extra files, traversal, symlinks, case/Unicode
  collisions, unsafe Windows paths, size limits, newer formats/migrations, and
  insufficient space;
- owner mapping, ID remapping, slug/name/email conflicts, duplicate import,
  port allocation, missing prerequisites, and unrelated-target preservation;
- mid-database, mid-filesystem, preparation, and final-verification failures
  with complete rollback;
- factory-reset admin authorization and reauthentication, typed confirmation,
  stale/replayed plans, active-process handling, mandatory backup failure,
  protection expiry, retention interaction, switch interruption, audit
  redaction, clean schema, backup discoverability, and administrator bootstrap;
- CLI parsing/output/exit codes and PowerShell-safe command forms;
- Streamlit AppTest coverage and rendered desktop/mobile accessibility smoke;
  and
- packaging of migrations and any new archive resources in wheel/sdist.

Tests must not require network access, root access, containers, systemd, cron,
or corporate credentials. Use real SQLite/filesystem/subprocess behavior where
valuable and high-fidelity fakes only at true external boundaries.

## Documentation requirements

Update at least:

- `README.md`;
- `docs/architecture.md`;
- `docs/admin-operations.md`;
- `docs/backup-restore.md`;
- `docs/configuration.md`;
- `docs/deployment.md` where migration interacts with environments;
- `docs/process-management.md`;
- `docs/release-checklist.md` and release evidence;
- `docs/troubleshooting.md`;
- CLI `--help`;
- `config/waloader.example.toml`;
- `PROGRESS.md`; and
- append-only `DEVLOG.md`.

Documentation must contain copyable Windows PowerShell commands followed by
bash/macOS equivalents, scope tables, exact contents/exclusions, conflict and
ID-remapping behavior, whole-installation and app migration runbooks, reset
planning/application/recovery, retention protection, and post-reset bootstrap.

## Release gates

Before completion, run and record:

1. formatting, lint, and strict type checks;
2. the full pytest suite at or above the repository coverage threshold;
3. fresh and G001-to-G002 database migration checks;
4. wheel/sdist builds and fresh-environment imports;
5. old/new archive compatibility tests;
6. full, platform-only, and app-scoped recovery drills;
7. whole-installation and child-app cross-root migration drills;
8. successful and failure-injected factory-reset/recovery drills;
9. configuration/docs/CLI consistency checks;
10. secret/redaction/private-path review without reading `private/`;
11. local Streamlit startup and agent-driven rendered browser checks for the
    new admin workflows, responsive layout, errors, and accessibility; and
12. native checks available on the current host plus documented Windows 11 and
    Red Hat commands when those hosts are unavailable.

The user authorizes local rendered testing at `http://127.0.0.1:8512` while
executing this goal. If the browser or host still requires action-time approval,
request only that approval and continue once granted.

## Completion protocol

Before declaring completion:

1. Re-read this goal, G001, and `AGENTS.md`.
2. Audit every requirement against code, tests, CLI, UI, and documentation.
3. Run every achievable release gate and fix all in-repository failures.
4. Record genuinely unavailable external evidence without calling it passed.
5. Verify one successful commit exists for each G002 stage.
6. Verify the final worktree contains no unintended or uncommitted changes.
7. Report delivered behavior, validation evidence, commit hashes, and only
   genuine severity-3/4 or external follow-up.
