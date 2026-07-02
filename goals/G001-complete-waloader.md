# G001 — Implement and release WALoader

## Goal

Implement WALoader completely from the current repository, following
`AGENTS.md` and using `WALoaderInitialWriteup.txt` as historical product input.
Deliver a feature-complete, documented, portable, and tested release for local
development on macOS and Windows 11 and unprivileged deployment on Linux/Red
Hat.

This is the only product goal. The stages below are internal checkpoints, not
separate goals. Continue through them autonomously in dependency order until
every release gate is satisfied or a genuine external blocker requires user
input.

Each completed internal stage is also a Git checkpoint. After implementing a
stage, run every test and validation applicable to it, update `PROGRESS.md` and
append `DEVLOG.md`, review the diff for secrets/generated data/unrelated
changes, then create one commit for that stage. Do not commit partial work or a
stage with failing applicable checks. Do not amend or rewrite earlier commits
without user instruction.

## Product boundary and accepted decisions

1. Child Streamlit projects are trusted employee-authored code. WALoader
   validates them for correctness and accidental damage but does not claim to
   sandbox malicious code.
2. The operator may have no root access and may be unable to install services,
   issue TLS certificates, open firewall ports, or modify corporate web
   infrastructure.
3. WALoader must work over explicitly configured intranet HTTP, showing a
   security warning when authentication is used without HTTPS. It must also
   work behind externally managed HTTPS without owning certificates.
4. Caddy is optional and its executable path is configurable. Child apps bind
   to loopback when Caddy is used. Direct-port fallback is allowed only when it
   does not bypass an enabled authentication requirement; otherwise report the
   unavailable safe route instead of silently weakening access control.
5. The system supports Windows 11, current macOS, and Python-3.12-capable
   Linux/Red Hat. Portable code is shared; unavoidable OS behavior lives behind
   small adapters.
6. The release does not require Docker, Kubernetes, Redis, Celery, FastAPI,
   root, global package installation, systemd, or cron.
7. The versioned WALoader SDK is installed into every child virtual
   environment using uv and the shared uv cache. Do not expose WALoader
   internals by prepending the repository source tree to `PYTHONPATH`.
8. WALoader owns platform behavior and UI testing. Users remain responsible
   only for the business correctness of their uploaded applications.

## Definition of done

The goal is complete only when:

- all required capabilities and stage acceptance criteria below are implemented;
- the repository contains complete operator, user, bundle-author, SDK, backup,
  recovery, deployment, security-boundary, and troubleshooting documentation;
- a clean checkout can be installed and started using documented commands on
  macOS, Windows PowerShell, and Linux/bash, subject only to documented external
  prerequisites;
- the full automated suite passes;
- important UI flows have been exercised with Streamlit application tests and
  agent-driven browser verification;
- backup and restore have passed a real temporary-directory recovery drill;
- deployment failure and failed-update rollback have passed integration tests;
- configuration examples contain every supported setting and no undocumented
  setting exists;
- `PROGRESS.md` records every stage complete and `DEVLOG.md` records final
  validation;
- every completed internal stage has one corresponding Git commit created only
  after that stage's applicable tests and validation passed;
- the final working tree has no unintended or uncommitted implementation
  changes;
- no known severity-1 or severity-2 defects remain.

Warnings caused solely by unavailable corporate infrastructure are acceptable
only when the affected optional integration degrades as specified and the
operator receives a precise, actionable explanation.

## Severity definitions

- Severity 1: data loss/corruption, authentication bypass, secret disclosure,
  execution outside the trusted bundle boundary, or unrecoverable installation.
- Severity 2: a core user flow is broken; an app cannot be safely deployed,
  updated, rolled back, operated, backed up, or restored; or a supported OS
  cannot run the documented workflow.
- Severity 3: a non-core defect with a documented workaround.
- Severity 4: cosmetic or low-impact documentation/polish issue.

## Required architecture

### Packages and boundaries

Use a `src` layout with these logical boundaries (names may be refined without
changing their responsibilities):

- `waloader.domain`: enums, immutable value objects, state transitions, and
  domain errors with no Streamlit or OS dependencies.
- `waloader.config`: TOML loading, environment overlays, validation, derived
  paths, safe display, and redaction.
- `waloader.db`: SQLite connections, migrations, transactions, and repositories.
- `waloader.services`: authentication, apps, versions, deployments, datasets,
  notifications, backups, retention, and orchestration.
- `waloader.platform`: a typed interface plus POSIX and Windows implementations
  for process groups, termination, process identity, locks, executable
  discovery, and optional startup-definition generation.
- `waloader.runtime`: the single-controller loop, reconciliation, health
  checks, scheduled maintenance, and command processing.
- `waloader.ui`: thin Streamlit pages/components that call services.
- `waloader.tools`: CLI entry points that call the same services.
- `waloader_sdk`: a separately versioned public package surface for child apps.

Do not let child applications import `waloader` internals. SDK compatibility
must be explicit and tested.

### Process supervision

Implement supervision without pretending the application can guarantee OS
startup by itself:

1. `waloader serve` is the normal entry point. It acquires a cross-platform
   single-instance lock, starts the controller, starts or monitors the WALoader
   Streamlit process, and optionally manages Caddy.
2. The controller is the only writer of runtime process state. UI and CLI
   submit idempotent commands or desired-state changes through a transactional
   local mechanism; Streamlit reruns never create background schedulers.
3. Persist desired state separately from observed state.
4. Persist process identity as at least PID, process creation time, executable,
   command fingerprint, app/version identity, and allocated port. Never trust a
   PID alone.
5. Launch child apps in an owned process group/session. Stop gracefully, wait a
   configurable interval, then force only the verified owned process tree.
6. On startup, reconcile database records with process identity, sockets, and
   HTTP health. Never kill an unverified process occupying an expected PID or
   port.
7. Use a controller heartbeat/lease so stale ownership can be detected.
8. Schedule health checks and maintenance in the controller with persisted
   last-run timestamps and idempotent jobs. Do not require cron.
9. Generate optional, documented startup definitions/scripts for:
   - a user-level systemd service when available on Linux;
   - Windows Task Scheduler or a user startup command;
   - macOS launchd for development/testing.
10. Always provide a foreground mode. Clearly state that reboot survival
    requires one of the host OS startup mechanisms or an operator restart.
11. Handle graceful shutdown, host reboot, stale locks, PID reuse, partial
    controller failure, and two attempted controller instances in tests.

### Deployment transaction and rollback

Use this exact high-level order:

1. Authenticate and authorize the request.
2. Parse metadata and all bundle blocks without writing outside a temporary
   staging root.
3. Validate format, normalized paths, limits, attachments, entrypoint,
   dependency declarations, and policy.
4. Create an immutable candidate version and manifest in staging.
5. Create its per-app/per-version virtual environment with the configured
   Python and uv environment.
6. Resolve or generate a lock according to documented policy, then install/sync
   dependencies and the compatible `waloader_sdk`.
7. Run uploaded tests, if present, inside the candidate environment with
   configurable time and output limits.
8. For a new app, atomically reserve a database port and verify availability.
   For an update, retain the existing running version and port during all
   preparation.
9. Validate the generated launch command and Caddy configuration, when enabled.
10. At the switch point, stop the old verified process if updating, launch the
    candidate on the stable port, and perform initial process/socket/HTTP health
    checks.
11. Only after health succeeds, atomically mark the candidate current and the
    deployment successful. Reload Caddy only when routing actually changed.
12. If candidate launch or health fails, stop it, restart the prior version on
    the prior port, verify rollback health, retain the failed candidate and
    diagnostics, and leave the prior version current.
13. If rollback itself fails, enter an explicit `rollback_failed` state and
    surface severity-2 diagnostics. Never report the update as successful.

Creation, retry, update, and update retry must call the same orchestration
service. State transitions must be validated, transactional, auditable, and
covered by failure-injection tests.

### Deterministic markdown bundle format

Implement bundle format version 1 and document it with copyable examples and an
LLM-author prompt.

The upload is UTF-8 Markdown. It contains exactly one metadata block followed
by zero or more file blocks. Blocks use a CommonMark-style backtick fence of at
least four backticks. Opening and closing fences for a block must have the same
length, begin in column one, and contain no trailing characters after the
documented info string or closing backticks. A producer must choose a fence
longer than any standalone backtick run in its payload.

Metadata block:

`````text
````waloader-metadata
{
  "format_version": 1,
  "entrypoint": "app.py",
  "attachments": [
    {
      "upload_name": "logo.png",
      "path": "assets/logo.png",
      "sha256": "<lowercase hex>",
      "required": true
    }
  ]
}
````
`````

File block:

`````text
````waloader-file
{"path": "app.py"}
import streamlit as st

st.write("Hello")
````
`````

Contract rules:

- JSON must be strict UTF-8 JSON; unknown metadata fields are rejected for
  format version 1 unless explicitly documented as extensible.
- Required metadata fields are `format_version` and `entrypoint`.
  `attachments` defaults to an empty list.
- A file header contains exactly `path`; unknown fields are rejected.
- Text file payloads are UTF-8. WALoader normalizes block line endings to LF
  and writes a final newline. This normalization is part of the contract, so
  byte-for-byte preservation is not promised.
- Blank prose outside recognized blocks is allowed; nonblank prose is retained
  only in the uploaded original and ignored by reconstruction.
- Reject missing/extra metadata blocks, malformed/unclosed fences, duplicate
  normalized paths, duplicate case-folded paths, Unicode-normalization
  collisions, empty files when prohibited by a specific file type, and
  unsupported format versions.
- Paths use `/` in the bundle and must be relative. Reject absolute/drive/UNC
  paths, `.` or `..` segments, empty segments, NUL/control characters, leading
  or trailing whitespace, Windows reserved device names, trailing dots/spaces,
  dangerous platform metadata, `.git`, `.venv`, generated data directories,
  and every `private` path segment.
- Reconstruct regular files only. Never create a symlink, hard link, device,
  FIFO, socket, or executable permission from bundle metadata.
- Resolve every destination and prove containment beneath the staging root
  before writing.
- The entrypoint must identify one reconstructed `.py` regular file.
- Enforce configurable limits. Version-1 defaults are 10 MiB of Markdown, 500
  text files, 2 MiB per text file, 25 MiB of reconstructed text, 50
  attachments, 100 MiB per attachment, and 500 MiB of aggregate attachments.
  Report which limit failed without logging payload contents.
- Binary/large project assets are separate uploaded files, never embedded in
  Markdown. Each must match one metadata attachment by `upload_name`, size,
  SHA-256, and safe destination path. Reject missing required, undeclared,
  duplicate, or mismatched uploads. Do not accept or extract archives in v1.
- Generate a manifest containing format version, normalized paths, sizes,
  hashes, entrypoint, attachment mapping, upload hash, creation identity/time,
  dependency summary, SDK version, and deployment results.
- Preserve the original uploaded Markdown and attachment metadata with the
  immutable version.
- Include parser conformance fixtures for valid nested-fence content, CRLF
  input, Unicode paths, and every rejection rule.

### SDK and child-app integration

- Publish/build a local versioned `waloader_sdk` wheel as part of WALoader and
  install a compatible version into each child environment through uv.
- Use the shared uv cache so wheel contents are not repeatedly downloaded or
  globally installed.
- Give child apps only documented SDK interfaces and scoped runtime context,
  such as app/version identity and a configured WALoader data/API endpoint.
- `waloader_sdk.datasets.load_dataset(concept)` returns the documented empty
  result when no data exists and provides a presentation helper for the italic
  “No data uploaded yet” state.
- Authentication enforcement must not depend solely on child code voluntarily
  calling a helper. Launch authenticated apps through a WALoader-owned wrapper
  or equivalent mandatory gate. The SDK may provide login/logout/password
  components after the gate.
- Direct child listeners must not provide a route around that gate.
- Define compatibility rules and fail deployment clearly when an app requires
  an unsupported SDK contract.

### Backup, restore, and retention

Back up restorable state, not only the database:

1. Store mutable datasets and attachments as immutable, versioned blobs. Update
   database pointers atomically so a backup can select a consistent generation.
2. Acquire a portable maintenance lock that blocks state-mutating operations,
   not reads, while establishing the snapshot generation.
3. Create the SQLite copy with `sqlite3.Connection.backup`, run
   `PRAGMA integrity_check`, and never copy a live database/WAL pair naïvely.
4. Snapshot the database, active nonsecret configuration, app bundle/version
   manifests and sources, datasets, user attachments, deleted-app archives,
   and metadata needed to restore ownership and runtime desired state.
5. Do not read or include configured `private` files. Preserve their opaque path
   references and report them as external prerequisites in the manifest.
6. Store relative logical paths rather than machine-specific absolute derived
   paths.
7. Write a manifest with schema/app versions, platform/Python versions,
   timestamp, included/excluded categories, byte sizes, and SHA-256 checksums.
8. Write into a temporary destination, validate it, then rename atomically.
   An interrupted backup must never appear complete.
9. Determine “changed since last daily backup” from a stable state-generation
   counter or manifest fingerprint, not database mtime alone.
10. Apply configurable retention only to validated backups. Never delete the
    newest valid backup.
11. Provide `backup create/list/verify` and `restore plan/verify/apply`
    operations through services and CLI, with admin UI status/actions where
    suitable.
12. Restore only while the controller is stopped or in maintenance mode.
    Verify compatibility, checksums, paths, free space, and database integrity;
    create a pre-restore safety backup; stage the restore; then switch
    atomically where the platform permits.
13. A failed restore must leave the prior installation usable. Provide explicit
    recovery steps for the rare platforms/filesystems where a fully atomic
    directory switch is unavailable.
14. After restore, reconcile rather than trusting backed-up PIDs or observed
    runtime state. Previously desired-running apps require explicit configured
    resume behavior.
15. Include a real recovery drill that builds representative state, backs it
    up, destroys the temporary working copy, restores elsewhere, and verifies
    users, apps, versions, datasets, attachments, hashes, and desired states.

Logs are not required to make a functional restore, but may be included in a
separate diagnostic archive under their own retention policy. Never let large
logs prevent a state backup.

### Portability adapters

Define and test a platform interface for:

- process spawn flags and owned process groups;
- graceful/forced tree termination;
- process creation-time and command identity;
- filesystem-safe atomic replacement capabilities;
- cross-process file/instance locks;
- executable resolution;
- socket availability/binding semantics;
- optional startup-definition generation;
- path collision/reserved-name validation.

Use POSIX behavior for macOS/Linux only where genuinely shared and isolate
Linux/macOS startup-definition differences. Use Windows-specific process group
and termination behavior without importing Windows-only modules on POSIX.

Contract-test every adapter using fakes on every host. Run native integration
tests conditionally. CI configuration should include Windows, macOS, and Linux
when an available CI service is configured, but local development must not
depend on CI access.

### Frontend verification

Frontend quality is part of completion:

- Keep view models and service calls testable without a live browser.
- Use Streamlit application tests for login forms, authorization outcomes,
  dashboard cards, create/update/retry forms, dataset replacement confirmation,
  admin operations, validation errors, and empty states where supported.
- Use agent-driven browser testing against a local server for rendered login,
  dashboard, deployment, dataset, user-management, admin, error, responsive,
  and accessibility-smoke workflows.
- The Codex in-app browser may be used for unauthenticated localhost flows.
  Because it does not retain normal authenticated browser state, use Chrome
  when available or a clearly test-only authentication fixture for protected
  routes. Test-only bypasses must be impossible in production mode.
- Capture screenshots or concise evidence for final critical-flow verification.
- Do not require end users to perform WALoader’s release testing.

## Functional scope

### Identity and authorization

- WALoader admin bootstrap through a safe CLI or one-time configured flow.
- Login, logout, session expiry, password change, secure password hashing,
  generic authentication failures, and brute-force throttling appropriate for
  an internal tool.
- Roles: admin, app owner, app user, and unauthenticated visitor.
- Central authorization checks for every service operation, not UI-only checks.
- Per-app user management: create, update, deactivate/reactivate, delete under
  documented retention semantics, administrative password reset, email,
  observations, and attachment metadata/files.
- Enabling app authentication creates a mandatory platform gate. Disabling it
  is owner/admin-only and audited.
- Safe session/token handling and CSRF-conscious state-changing workflows
  within Streamlit’s supported model.

### Applications and versions

- Unique safe slugs, reserved names, Unicode/transliteration behavior,
  deterministic truncation, and database-enforced uniqueness.
- Immutable native versions with original bundle, attachments, source,
  manifest, environment metadata, tests, deployment logs, and results.
- Create, deploy, retry failed create, update, retry failed update, stop,
  resume, restart, status, health, soft-delete, restore when retained, archive,
  and hard-delete.
- Clear state machine including created, staging, installing, testing,
  deploying, running, stopped, deployment_failed, failed, rollback_failed,
  deleted, and pending_delete.
- Ownership checks, auditable state transitions, idempotent commands, and
  concurrency protection.

### Dependencies and uv

- Configurable Python, uv, uv config path, shared cache, system certificate
  behavior, SSL certificate environment, approved indexes, and preflight.
- Store protected credential config paths opaquely and pass them to uv without
  opening them. This restriction applies to repository `private/` and paths the
  user/configuration identifies as private, not to OS-managed temporary paths
  such as macOS `/private/tmp`.
- Preserve the parent environment intentionally while overriding only
  documented values. Redact commands, output, and errors.
- Per-version virtual environments.
- Parse and validate PEP 508 dependencies and relevant `pyproject.toml`,
  lockfile, uv source/workspace, build-system, URL, VCS, and path forms before
  invocation.
- Default policy permits normal index dependencies and rejects direct URL, VCS,
  path, alternate unapproved source, and workspace escape dependencies.
- Document that trusted package/build installation can execute code.
- Preflight uses the same executable, Python, environment, and index policy as
  deployment. Errors are copyable and redacted.

### Ports, Caddy, and URLs

- Transactional port reservations backed by database uniqueness plus actual
  socket checks; stable reuse where possible; no unsafe kill on collision.
- Generate, validate, start, stop, reload, and inspect Caddy through services,
  CLI, and admin UI when configured.
- Correct Streamlit base paths, redirects, WebSockets, and health routes.
- Clean `/waloader` and `/apps/<slug>` routes plus safe direct fallback.
- Keep child ports loopback-only behind Caddy.
- Support an externally declared public base URL and HTTPS termination without
  generating certificates.
- When authenticated traffic is configured over HTTP, show an admin/dashboard
  warning and document the risk. Do not refuse to run solely because corporate
  TLS is unavailable.
- A Caddy failure must not corrupt a deployment. Fall back only when access
  control remains equivalent; otherwise keep the app stopped/previous version
  running and explain the blocker.

### Health and notifications

- Process identity, port, and HTTP health with configurable intervals,
  thresholds, grace period, timeouts, and last-success/failure evidence.
- Reconcile desired and observed state after controller startup.
- Distinguish deployment/update/test/operator stops from genuine post-healthy
  crashes.
- Pluggable mail adapter with a null/default-disabled implementation and the
  documented corporate `send_mail(subject, sender, recipients, html_body)`
  adapter shape.
- Notify the owner only after a healthy app later transitions to failed,
  deduplicated per failure event with cooldown and safe HTML.

### Dataset Concepts

- Per-app named concept CRUD with normalized unique names and confirmation on
  deletion.
- Atomic versioned upload/replacement for `.csv`, `.parquet`, `.xlsx`, and
  `.xls`, with configurable limits.
- `.xlsx` uses `openpyxl`; legacy `.xls` support explicitly includes `xlrd`.
- Excel requires a stored sheet name defaulting to `Sheet1`; CSV/parquet do not.
- Safe schema inference with documented sampling/type rules and resource limits.
- Reusable schema diff for added/removed/type-changed columns and Excel sheets.
- Replacement displays a copyable diff and requires confirmation when changed.
  Concurrent readers continue seeing the old immutable version until commit.
- SDK loading is app-scoped and cannot select another app’s concept accidentally.

### UI

- Login, logout, password change, and security/transport warnings.
- Scrollable/responsive dashboard grid with owned app cards, status, open link,
  and configuration action.
- Create app: Markdown, separately declared project attachments, name,
  description, live slug availability, authentication toggle, and Dataset
  Concepts.
- Shared success/error/retry presentation for create and update, including
  redacted copyable diagnostics and URL.
- App configuration: update, stop, resume, restart, delete/restore where
  allowed, authentication support, users, datasets, versions, and logs/status.
- Dataset concept add/delete/upload/replace/sheet/diff confirmation flows.
- Admin users, configuration, controller/reconciliation, app status, Caddy,
  maintenance, backups, restore planning, retention, and diagnostics.
- Clear loading, empty, disabled, confirmation, partial-failure, and recovery
  states. Do not rely on color alone for status.

### Configuration and persistence

- TOML configuration with environment overlays and derived paths rooted at a
  configurable data directory.
- Explicit precedence: built-in defaults, TOML, environment overrides, then
  validated database-managed runtime settings only for settings documented as
  dynamically mutable.
- Clearly mark restart-required settings. Admin edits must use the same
  validation and must not expose secret values.
- SQLite migrations and repositories for users, sessions as needed, apps,
  versions, deployments, ports, desired/observed runtime, commands/leases,
  concepts, dataset versions, app users, attachments, notifications, settings,
  audits, backups, and retention metadata.
- Use foreign keys, uniqueness/check constraints, busy timeouts, transaction
  boundaries, and WAL mode only when compatible with the documented backup and
  filesystem model.

### Audit, logging, deletion, and maintenance

- Audit security- and lifecycle-significant actions with actor, target,
  timestamp, outcome, and nonsecret details.
- Structured useful logs beneath the derived logs directory with secret and
  uploaded-data redaction.
- Configurable log retention independent from state backups.
- Soft deletion stops the app, hides it normally, preserves a restorable
  archive/state, and records the future hard-delete time.
- Hard deletion is explicit or retention-driven, idempotent, authorized,
  audited, and releases ports only after no retained version requires them.
- Maintenance is idempotent and controller-scheduled with CLI/admin triggers.

### CLI and documentation

Provide documented CLI commands for:

- configuration validation and redacted display;
- database migrate/status;
- admin bootstrap;
- uv preflight;
- app list/status/start/stop/restart/logs/health/reconcile;
- Caddy generate/validate/start/stop/reload/status;
- controller/serve/status;
- backup create/list/verify;
- restore plan/verify/apply;
- cleanup logs/retention/deleted archives.

Documentation must include:

- quickstart and development setup;
- complete configuration reference;
- architecture and trust/security boundary;
- exact Markdown bundle v1 contract and LLM generation prompt;
- dependency policy and uv/corporate-index handling;
- process supervision and OS startup options;
- Caddy, URL, HTTP warning, and external TLS guidance;
- Dataset Concepts and schema behavior;
- user/app authentication and attachments;
- backup, restore, retention, and disaster-recovery drill;
- CLI/operator runbook and troubleshooting;
- SDK reference and example child app;
- Windows PowerShell examples first, then portable Linux/bash equivalents when
  both are relevant, plus macOS notes where behavior differs.

## Internal implementation stages

### Stage 0 — Repository and executable skeleton

- Verify the existing Git repository and branch without overwriting user
  configuration.
- Create the uv Python 3.12 project, source/test/docs/config layout, license or
  internal-use notice, `.gitignore`, README, `PROGRESS.md`, and append-only
  `DEVLOG.md`.
- Establish pytest, coverage reporting, ruff, type checking if practical, and
  portable command entry points.
- Add a minimal configuration loader and smoke CLI so every later stage has a
  runnable foundation.

Acceptance: clean environment setup and smoke tests work using documented
macOS commands; Windows/Linux commands and prerequisites are documented.

### Stage 1 — Configuration, paths, database, models, and adapters

- Complete configuration/derivation/redaction, private-path opacity, path
  safety, platform interfaces/adapters, migrations, transactions, repositories,
  and core domain/state models.
- Add adapter contract tests and native-host integration tests.

Acceptance: all foundational behavior is usable without Streamlit and survives
paths with spaces; migrations are repeatable and transactional.

### Stage 2 — Identity, authorization, audit, and SDK foundation

- Implement WALoader users/admin bootstrap, sessions, authorization, password
  behavior, throttling, audits, SDK packaging/versioning, and mandatory child
  auth-gate design with tests.

Acceptance: unauthorized service calls fail regardless of UI; no plaintext
password/secret appears in storage or logs; SDK wheel installs into a fixture
environment.

### Stage 3 — Bundle, versions, dependencies, and uv

- Implement and document bundle v1, attachments, manifests, slugs, immutable
  versions, dependency-policy parsing, uv environment building, preflight,
  virtual environments, and redaction.

Acceptance: conformance/fuzz-like rejection fixtures pass; a sample bundled app
is reconstructed, installed, and tested entirely in staging.

### Stage 4 — Ports, processes, controller, and Caddy

- Implement reservations, platform process control, controller lock/lease,
  desired/observed state, command handling, reconciliation, health primitives,
  Caddy generation/validation/process wrapper, and CLI.

Acceptance: duplicate controller is rejected; stale PID and occupied-port tests
do not harm unrelated processes; local sample apps survive controller
reconciliation.

### Stage 5 — Transactional deployment and recovery

- Implement the exact deployment transaction, reusable create/update/retry
  orchestration, health promotion, rollback, diagnostics, and state/audit
  transitions.

Acceptance: success, install failure, test failure, launch failure, health
failure, update rollback, and rollback-failure injection tests all produce the
specified state without losing the prior healthy version.

### Stage 6 — Dataset Concepts

- Implement concept repositories/services, immutable uploads, Excel sheet
  handling, schema inference/diff, atomic replacement, SDK loading, CLI where
  useful, and tests.

Acceptance: all formats and schema-change paths pass; concurrent replacement
  never exposes a partial file; missing data produces the documented SDK/UI
  state.

### Stage 7 — App users and notifications

- Implement app-scoped users, mandatory gate, lifecycle, observations,
  attachments, password operations, mail adapter, crash classification,
  dedupe/cooldown, and tests.

Acceptance: direct-port and cooperative-code bypasses are closed in supported
configurations; deployment failures never send crash mail; real crash
transition sends exactly one adapter call per event.

### Stage 8 — Backup, restore, retention, and maintenance

- Implement the complete backup/restore specification, soft-delete archive,
  hard deletion, log/state retention, controller scheduling, CLI, and recovery
  tests.

Acceptance: the full temporary recovery drill passes; corrupt/incomplete
backups are rejected; failed restore preserves the existing installation.

### Stage 9 — Streamlit user and owner UI

- Implement login/password flows, dashboard, create/deploy/retry, app
  configuration/lifecycle, versions/status/logs, Dataset Concepts, and app-user
  management using services only.

Acceptance: Streamlit application tests pass for core flows and authorization;
no service logic is duplicated in pages.

### Stage 10 — Admin UI and operator experience

- Implement configuration, users, controller/reconciliation, apps, Caddy,
  health, backups/restore planning, retention, and diagnostics panels.
- Complete CLI parity and startup-definition generation.

Acceptance: routine operation is possible from WALoader; destructive actions
require confirmation; restart-required and insecure-HTTP states are obvious.

### Stage 11 — Documentation, browser verification, and release hardening

- Finish all documentation and sample bundles/apps.
- Run full tests, coverage review, static checks, migration-from-empty test,
  packaging/install test, backup recovery drill, deployment rollback drill,
  and agent-driven browser flows.
- Fix discovered defects and repeat affected validations.
- Review for dead configuration, secret leakage, path issues, platform imports,
  inaccessible UI, stale docs, and severity-1/2 defects.

Acceptance: every definition-of-done item and release gate below is evidenced
in `PROGRESS.md` and the final `DEVLOG.md` entry.

## Required test inventory

At minimum, cover:

- defaults, TOML/env/database precedence, derived paths, invalid settings, safe
  display, and opaque private references;
- slug normalization/reserved/collision/Unicode/length behavior;
- cross-platform paths, traversal, symlink defense, Windows names, case-fold
  collisions, containment, and limits;
- every bundle v1 valid/rejection rule and attachment hash mapping;
- dependency policy across PEP 508, uv sources, URLs, VCS, paths, workspaces,
  lock generation, environment variables, command vectors, and redaction;
- every migration from empty plus upgrade paths created during development;
- authentication, throttling, sessions, authorization, attachment access, and
  audits;
- port transaction races and external occupation;
- process identity, process groups, stop escalation, stale PID, adapter
  contracts, locks, leases, duplicate controller, and reconciliation;
- Caddy configuration snapshots plus validation when a binary is available;
- deployment states and every failure/rollback point;
- health thresholds and notification classification/dedupe;
- dataset formats, Excel sheets, inference, diff, atomic replacement, empty SDK
  behavior, and app scoping;
- SQLite-consistent backup, manifests/checksums, changed detection, retention,
  corrupt backup, restore planning/application/failure, and the recovery drill;
- soft/hard delete and cleanup idempotency;
- Streamlit application workflows and browser critical paths.

Do not make network or corporate binaries prerequisites for the default test
suite. Gate those integration tests explicitly and provide high-fidelity local
fakes/fixtures.

## Release validation gates

Establish exact commands in the repository and run their equivalents:

1. formatting check;
2. lint/static analysis;
3. full pytest suite with a justified coverage threshold focused on service and
   domain behavior;
4. build wheel/sdist and install into a fresh temporary environment;
5. migrate a fresh database and verify migration status;
6. bundle conformance fixture suite;
7. sample child app deployment and failed-update rollback integration;
8. backup/restore recovery drill;
9. local Streamlit startup and agent-driven browser critical-flow verification;
10. configuration/docs consistency check;
11. secret/redaction and prohibited-private-access review;
12. native platform checks available on the current host and documented
    outstanding host-matrix evidence for the other supported systems.

If Windows or Red Hat hardware is unavailable during this goal, do not falsely
claim native execution there. Complete adapter contract tests and portable CI
configuration, document the exact native smoke commands, and leave only
severity-3 platform-verification follow-up—not a known cross-platform defect.

## Completion protocol

Before declaring completion:

1. Re-read this entire goal and `AGENTS.md`.
2. Audit every requirement against implementation, tests, and documentation.
3. Run all release gates that the environment can execute.
4. Resolve every in-repository failure and every known severity-1/2 defect.
5. Record unavailable external/corporate integrations precisely without
   treating optional infrastructure as an application failure.
6. Update `PROGRESS.md` to complete and append the final evidence to
   `DEVLOG.md`.
7. Verify the commit history has one successful checkpoint for every completed
   internal stage and the working tree has no unintended implementation
   changes.
8. Report the delivered capabilities, validation evidence, any severity-3/4
   limitations, and exact Windows/Red Hat commands the user should run.
