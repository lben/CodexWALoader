# WALoader development log

This file is append-only. New entries are added at the end.

## 2026-07-02 — Stage 0: repository and executable skeleton

- Summary: Created the Python 3.12 uv project, source/test/docs/config layout,
  internal-use notice, ignore rules, minimal public SDK, configuration loader,
  smoke CLI, and cross-platform setup documentation.
- Files changed: repository guidance and goal artifacts; `pyproject.toml`;
  `uv.lock`; package and SDK skeletons; initial tests; README; configuration
  example/documentation; progress and development logs.
- Tests added: CLI version/configuration behavior, configuration defaults and
  precedence, invalid settings, and explicit SDK contract version.
- Validation:
  - Clean locked sync into `data/stage0-venv` passed.
  - `ruff format --check .` passed.
  - `ruff check .` passed.
  - `mypy src` passed in strict mode.
  - `pytest` passed: 11 tests, 92.04% coverage.
  - CLI version and example-configuration validation passed.
- Known issues: no Stage 0 defects. Native Windows and Red Hat execution was
  not available on this Mac and remains a final platform-matrix verification
  item.
- Next action: implement Stage 1 configuration, persistence, domain models,
  filesystem safety, and platform adapters.

## 2026-07-02 — Stage 1: configuration, persistence, models, and adapters

- Summary: Replaced the bootstrap configuration with a strict complete model,
  documented every setting, added derived state paths and protected-path
  handling, implemented portable path validation, created the initial SQLite
  schema/migration framework and core repositories, defined runtime domain
  states, and added POSIX/Windows platform adapters.
- Files changed: configuration package/example/reference; domain, database,
  migration, repository, path, and platform modules; CLI database commands;
  README; tests; progress and development logs.
- Tests added: full defaults/example equivalence, precedence and dynamic
  allowlisting, unknown/invalid settings, opaque protected references,
  cross-platform path rejection and Unicode collision behavior, symlink
  containment, owned directories with spaces, migrations/integrity/rollback,
  repository constraints and state generation, runtime transitions, adapter
  contracts, instance locking, executable/atomic replacement, socket probes,
  and native process identity/termination.
- Validation:
  - `ruff format --check .` passed.
  - `ruff check .` passed.
  - `mypy src` passed in strict mode.
  - `pytest` passed with local process/socket access: 48 tests, 88.67%
    coverage.
  - `uv lock --check` passed.
  - Example configuration validation passed.
  - CLI migration and status passed using a data path containing spaces.
- Known issues: native Windows and Red Hat adapters are contract-tested but
  cannot be executed on this Mac; final platform smoke commands remain required.
- Next action: implement Stage 2 identity, authorization, audit, sessions,
  throttling, versioned SDK packaging, and mandatory child authentication gate.

## 2026-07-02 — Stage 2: identity, authorization, audit, and SDK

- Summary: Added Argon2 password policy/hashing, transactional one-time admin
  bootstrap, generic login failures, configurable throttling, hashed expiring
  sessions, logout/password-change revocation, central authorization checks,
  and security auditing. Split `waloader-sdk` into its own wheel and created a
  fixed platform-owned launcher/runtime-context contract that gates a child app
  before executing its entrypoint.
- Files changed: authentication/authorization/gate services; user repository;
  CLI bootstrap; standalone SDK project/context/auth modules; security,
  SDK, and user-management documentation; README; tests; progress and log.
- Tests added: password policy/hash behavior, single-use bootstrap/audit,
  session hash/expiry/revoke, throttling reset, generic missing/inactive
  failures, password-change revocation, admin/owner authorization, mandatory
  wrapper command/context, entrypoint containment, SDK context validation,
  app-scoped child authentication, and password-stdin CLI secrecy.
- Validation:
  - `ruff format --check .` passed.
  - `ruff check .` passed.
  - `mypy src sdk/src` passed in strict mode.
  - `pytest` passed with native integration access: 61 tests, 86.21% coverage.
  - Standalone SDK sdist/wheel build passed.
  - SDK wheel installed into a fresh environment; `waloader_sdk` imported and
    internal `waloader` was absent.
  - `uv lock --check` passed for the platform project.
- Known issues: child-user throttling/CRUD is intentionally completed in Stage
  7; rendered gate behavior is covered by Streamlit/browser tests in Stages
  9–11.
- Next action: implement Stage 3 bundle v1, attachments, immutable versions,
  slugs, dependency policy, uv commands/environments, and staged sample app.

## 2026-07-02 — Stage 3: bundles, versions, dependencies, and uv

- Summary: Implemented deterministic Markdown bundle v1 parsing and
  reconstruction, portable collisions and attachment hashes/limits, immutable
  native versions/manifests, deterministic slugs and app creation, static PEP
  508/uv dependency policy, audited admin dependency approvals, redacted uv
  commands/preflight, per-version runtime build copies and virtual
  environments, SDK installation, uploaded tests, and preparation status.
- Files changed: bundle, slug, app, version, dependency, approval, uv, and
  preparation services; upload configuration; migrations 002–003; uv/preflight
  CLI; exact bundle/dependency docs and sample; tests; progress and log.
- Tests added: CRLF/nested fences, malformed/unknown/limit/path/collision
  rejection, attachment match/hash/reconstruction, checked-in bundle
  conformance, dependency sources/groups/locks/uv indexes/workspaces/approval,
  slugs and uniqueness, immutable version numbering/manifests, redaction,
  command ordering, immutable build copies, preparation success/failure
  metadata, and a gated real uv candidate integration drill.
- Validation:
  - `ruff format --check .`, `ruff check .`, and strict `mypy` passed.
  - Post-change safe suite passed: 105 tests, 1 integration skip, 1 unchanged
    native socket test deselected, 85.23% coverage.
  - Earlier full native suite passed 103 tests including the socket test at
    85.21% coverage before only CLI/example/integration additions.
  - Real composite bundle-to-tested-child-venv drill passed separately.
  - Configured uv preflight passed.
  - The execution layer denied one final escalated full-suite rerun because of
    a temporary account usage limit; there was no test failure. Directly
    affected tests were rerun safely and passed.
- Known issues: runtime process/port and Caddy behavior begins in Stage 4.
- Next action: implement Stage 4 ports, verified process management,
  controller/leases/commands/reconciliation/health, Caddy services, and CLI.

## 2026-07-02 — Stage 4: ports, processes, controller, and Caddy

- Summary: Added database/socket-aware stable port reservations, verified
  process start/stop/reconcile using full process identity and owned groups,
  process/socket/HTTP health primitives, a single-controller file lock and
  renewable database lease, idempotent command queue/handlers, generated Caddy
  routing and verified Caddy process metadata, plus app/controller/Caddy CLI.
- Files changed: platform launch typing; port, process, health, Caddy, and
  controller modules; runtime package; process/Caddy operator docs; CLI/README;
  tests; progress and log.
- Tests added: stable/unique/reassigned/exhausted ports, native process
  start/live reconciliation/mark/verified stop, stale PID mismatch without
  killing the current process, duplicate controllers and lease heartbeat,
  idempotent/unknown/failing commands, health short circuits and HTTP outcomes,
  Caddy route snapshots/validation/reload and native verified wrapper process,
  and CLI runtime inspection.
- Validation:
  - `ruff format --check .`, `ruff check .`, and strict `mypy` passed.
  - Safe suite passed: 120 tests, 1 integration skip, 1 previously green socket
    test deselected, 85.57% coverage.
  - Native macOS process and Caddy start/reconcile/termination tests passed.
  - Focused post-change process tests passed.
- Known issues: Caddy binary validation against a real Caddy executable is
  unavailable on this Mac and remains an optional-infrastructure verification.
- Next action: implement Stage 5 transactional deployment, health promotion,
  prior-version rollback, and failure injection.

## 2026-07-02 — Stage 5: transactional deployment and rollback

- Summary: Implemented one create/update/retry deployment transaction that
  prepares without disrupting live state, retains stable update ports, uses
  the mandatory gate, validates routing, switches only after preparation,
  health-checks candidates, promotes atomically, and restarts the immutable
  prior version after any post-switch failure.
- Files changed: deployment service and documentation; deployment
  failure-injection tests; progress and log.
- Tests added: initial healthy promotion, unhealthy update rollback with
  current-version preservation, candidate launch plus rollback launch failure,
  Caddy reload failure without promotion, and preparation failure without
  stopping the prior app. Stage 3 separately covers install/test failures.
- Validation:
  - `ruff format --check .`, `ruff check .`, and strict `mypy` passed.
  - Safe suite passed: 125 tests, 1 integration skip, 1 previously green socket
    test deselected, 86.24% coverage.
  - Focused deployment suite passed all 5 failure/success scenarios.
- Known issues: no Stage 5 severity-1/2 defect is known.
- Next action: implement Stage 6 Dataset Concepts, schema inference/diff,
  immutable replacement, and SDK dataset loading.

## 2026-07-02 — Stage 6: Dataset Concepts

- Summary: Added app-scoped normalized Dataset Concept CRUD, immutable
  CSV/Parquet/XLSX/XLS versions, bounded schema inference, reusable schema and
  sheet diffs, confirmation before incompatible replacement, serialized
  pointer updates, deleted-data archival, and the app-scoped SDK loader with
  its standard empty state. Hardened process identity capture for macOS
  launch-time re-exec without weakening PID ownership verification.
- Files changed: dataset migration/service/contract; standalone SDK dataset
  module and format dependencies; process identity/start callers; database,
  CLI, platform, process, and dataset tests; progress and log.
- Tests added: every supported format, Excel sheet persistence and changes,
  duplicate/invalid concept names, confirmed deletion with file archival,
  missing/current SDK data, concurrent reader visibility, stale concurrent
  replacement rejection, transient process inspection, and stable post-re-exec
  process identity.
- Validation:
  - `ruff format --check .` and `ruff check .` passed.
  - `mypy src sdk/src` passed in strict mode.
  - Safe suite passed: 134 tests, 1 integration skip, 1 previously green socket
    test deselected, 86.07% coverage.
  - Focused dataset/platform/process suite passed all 16 selected tests.
  - `uv lock --check` passed with the repository-local uv cache.
- Known issues: standalone SDK rebuild was attempted but its uncached
  `setuptools` build backend required package-index access, and escalation was
  denied by the current Codex usage limit. Source/import/type/test validation
  passed; artifact rebuild remains a release check. No Stage 6 severity-1/2
  defect is known.
- Next action: implement Stage 7 app-user lifecycle, attachments, password
  operations, mandatory routing gate, mail adapters, and crash notifications.

## 2026-07-02 — Stage 7: app users and crash notifications

- Summary: Implemented centrally authorized app-user create/update/list,
  deactivate/reactivate, soft-delete, observations, Argon2 reset, child
  self-change, login throttling, authentication-version session revocation, and
  immutable evidence attachments with confirmed rollback-safe deletion.
  Completed the direct-listener mandatory wrapper contract and stop-before-auth
  configuration changes. Added crash-only owner mail with grace, stable event
  claims, deduplication, cooldown, safe HTML, failure recording, and controller
  transition integration.
- Files changed: app-user auth-version migration and service; SDK auth/context;
  app/auth-gate/deployment/controller/config/notification services;
  user/security/SDK/configuration/notification docs; tests; progress and log.
- Tests added: scoped lifecycle and authorization, duplicate identities,
  password reset and auth-version invalidation, throttling/window reset,
  attachment paths/hashes/archive, auth-setting safety, mandatory wrapper on
  public direct fallback, deployment-failure exclusion, real crash delivery,
  duplicate/cooldown/grace suppression, HTML escaping, adapter failure, and
  controller transition delivery.
- Validation:
  - `ruff format --check .` and `ruff check .` passed.
  - `mypy src sdk/src` passed in strict mode.
  - Safe suite passed: 145 tests, 1 integration skip, 1 previously green socket
    test deselected, 85.06% coverage.
  - Focused app-user/deployment/notification suite passed all 15 tests.
  - `uv lock --check` passed with the repository-local uv cache.
- Known issues: no Stage 7 severity-1/2 defect is known. The previously recorded
  standalone SDK artifact rebuild and native Windows/Red Hat release checks
  remain pending for available infrastructure.
- Next action: implement Stage 8 backup/restore, retention, soft/hard app
  deletion, maintenance locking/scheduling, CLI, and full recovery drill.

## 2026-07-03 — Stage 8: backup, restore, retention, and maintenance

- Summary: Implemented cross-process maintenance locking for all platform and
  SDK mutations; SQLite online backup with integrity checks; portable,
  per-file and manifest checksummed state backups; changed-generation daily
  creation; verified-only retention; compatibility/free-space/stop
  preflight; mandatory safety backup; staged restore with migration, PID
  invalidation, multi-item rollback, and post-switch integrity. Added
  soft-delete archive/restore, idempotent explicit and due hard deletion,
  independent log retention, scheduled controller maintenance, and full CLI.
- Files changed: database and SDK locking; derived deleted-app path; backup,
  restore, lifecycle, and maintenance services; controller scheduling; CLI;
  backup/recovery/configuration/README docs; tests; progress and log.
- Tests added: backup contents/exclusions/private references/checksums,
  corruption/incomplete/symlink/name/schema rejection, state generation and
  newest retention, controller/process restore preconditions, recovery into a
  different data root, desired/observed state and data/hash verification,
  injected mid-switch rollback, soft-delete/restore/hard-delete/port release,
  log cleanup, idempotent/failing scheduled maintenance, mutation-lock
  concurrency, controller scheduling, and backup/restore/cleanup CLI.
- Validation:
  - `ruff format --check .` and `ruff check .` passed.
  - `mypy src sdk/src` passed in strict mode.
  - Safe suite passed: 156 tests, 1 integration skip, 1 previously green socket
    test deselected, 85.12% coverage.
  - Focused recovery/retention/CLI/controller suite passed all 23 tests.
  - `uv lock --check` passed with the repository-local uv cache.
- Known issues: no Stage 8 severity-1/2 defect is known. The previously recorded
  standalone SDK artifact rebuild and native Windows/Red Hat release checks
  remain pending for available infrastructure.
- Next action: implement Stage 9 Streamlit platform login/password,
  owner dashboard, create/deploy/retry, app lifecycle/configuration, datasets,
  app users, versions/status/logs, and application tests.

## 2026-07-03 — Stage 9: Streamlit user and owner UI

- Summary: Added the foreground Streamlit entry point and shared service graph;
  platform login/logout/session/password flows; role-scoped responsive app
  cards; production HTTP warning; service-backed live slug preview; create,
  deploy, retry, update, stop, resume, restart, soft-delete, and restore flows;
  initial and managed Dataset Concepts with schema-diff confirmation; complete
  app-user, password-reset, observation, and evidence-attachment workflows;
  version/status/log views; and shared redacted diagnostics.
- Files changed: app operation service; thin Streamlit UI/runtime; CLI serve
  entry point; app slug preview service; owner UI documentation and README;
  UI, service, slug, and CLI tests; progress and log.
- Tests added: bootstrap empty state, generic failed login, owner scoping,
  dashboard empty/running cards and links, slug availability, create and
  initial concepts, failed-create retry, update dispatch, Dataset Concept
  create/upload/schema-confirm/delete, app-user CRUD/status/password/evidence,
  auth setting, app archive/restore, versions/logs/stop, production HTTP
  warning, validation errors, and password change/relogin.
- Validation:
  - `ruff format --check .` and `ruff check .` passed.
  - `mypy src sdk/src` passed in strict mode.
  - Safe suite passed: 167 tests, 1 integration skip, 1 previously green socket
    test deselected, 85.07% coverage.
  - Focused UI/app-operation/slug/CLI suite passed all 23 tests.
  - `uv lock --check` passed with a repository-external temporary cache.
- Known issues: no Stage 9 severity-1/2 defect is known. Rendered browser,
  responsive, and accessibility verification remains a Stage 11 release gate.
  The previously recorded standalone SDK artifact rebuild and native
  Windows/Red Hat release checks remain pending for available infrastructure.
- Next action: implement Stage 10 administration panels, complete CLI parity,
  and generate portable user-level startup definitions.

## 2026-07-03 — Stage 10: admin UI and operator experience

- Summary: Added centrally authorized platform-user administration and
  last-admin/self-lockout protections; validated allowlisted database
  configuration overrides with restart-required marking; controller lease,
  queued reconciliation, global app/health, Caddy, backup/restore-plan,
  retention, diagnostics, and redacted audit operations; and the complete
  Streamlit administration workspace with explicit destructive confirmations.
  Replaced the bare UI launch with a foreground supervisor that owns the
  controller lease, reconciliation/command loop, crash notifications,
  maintenance, Streamlit child, and optionally managed Caddy lifecycle.
- Files changed: configuration override export/repository deletion;
  administration, startup-definition, and supervisor services; UI runtime and
  admin panels; CLI user/settings/startup/supervised-serve parity; README and
  configuration/process/admin runbooks; administration, AppTest, CLI, startup,
  and supervisor tests; progress and log.
- Tests added: admin-only service authorization, platform-user CRUD/status/
  password and last-admin rules, override validation/clearing/restart flags,
  controller status and reconciliation queue, global app/health/Caddy views,
  verified backup/restore planning/maintenance/diagnostics/audit, admin
  Streamlit user/config/app/Caddy/backup/confirmation flows, local management
  CLI, all three startup-definition formats with paths containing spaces, and
  supervisor command processing plus Ctrl+C cleanup.
- Validation:
  - `ruff format --check .` and `ruff check .` passed.
  - `mypy src sdk/src` passed in strict mode.
  - Safe suite passed: 178 tests, 1 integration skip, 1 previously green socket
    test deselected, 85.57% coverage.
  - All 34 focused administration/UI/CLI/startup/supervisor/controller tests
    passed as part of the full gate.
  - `uv lock --check` passed with a repository-external temporary cache.
- Known issues: no Stage 10 severity-1/2 defect is known. Generated host startup
  files are deliberately not installed; permissions and reboot behavior remain
  controlled by Windows/Red Hat/macOS host administration. The previously
  recorded standalone SDK artifact rebuild and native Windows/Red Hat release
  checks remain pending for available infrastructure.
- Next action: complete Stage 11 documentation/sample artifacts, packaging and
  recovery/rollback release drills, rendered browser/responsive/accessibility
  verification, and final requirement/security/portability audit.

## 2026-07-03 — Stage 11 in progress: release hardening and external gate

- Summary: Completed the release audit, architecture/troubleshooting/release
  docs, dataset-aware sample bundle, Windows/macOS/Linux CI matrix, docs/config/
  CLI consistency tests, wheel/sdist builds, fresh wheel install and migration,
  native Caddy validation, recovery/rollback drills, and secret/private/path/
  platform review. Added CLI start/resume/restart/log/health parity, migration
  006 with persisted periodic HTTP-health thresholds, safe stale-identity
  clearing and optional startup auto-resume, live controller config refresh,
  strict public URL/Caddy host validation, broader redaction, and validated
  prebuilt SDK-wheel reuse.
- Defects fixed: relative Caddy config paths were duplicated after changing
  cwd; health interval and auto-resume configuration were previously inert;
  dynamic controller settings retained a startup snapshot; stale PIDs blocked
  resume; CLI app operation coverage was incomplete; arbitrary Caddy host text
  could reach generated config; SDK was rebuilt for every candidate.
- Validation:
  - Full safe suite passed 193 tests with 1 optional integration skip and the
    sandbox-only socket test deselected, at 85.68% coverage.
  - Formatting, lint, strict typing, and `uv lock --check` passed.
  - Final WALoader and SDK wheel/sdist pairs built; both final wheels imported
    from a fresh environment; all six installed migrations applied with none
    pending.
  - Bundle/deployment/rollback/recovery drill selection passed all 25 tests.
  - Native installed Caddy configuration validation passed after its path fix.
  - Secret-pattern and platform-boundary scans found no release-blocking issue;
    repository `private/` was not inspected.
- External blocker: local Streamlit binding requires sandbox escalation. Both
  the normal bind and required escalation were attempted; escalation was
  rejected because the approval service reported the current Codex usage cap.
  The browser-control skill is connected, but no honest rendered test can run
  without a server. Stage 11 is deliberately left uncommitted and incomplete.
- Additional external evidence: the real uv candidate reached dependency
  installation offline, then correctly failed because pytest/SDK dependency
  distributions were absent and network access was unavailable. Windows and
  Red Hat native smoke commands remain documented host-matrix follow-up.
- Next action: when local-bind approval is available, start the prepared
  production-mode browser fixture, execute and capture the rendered critical/
  responsive/accessibility flows, fix any defect, rerun affected/full gates,
  mark Stage 11 complete, and create its single final commit.

## 2026-07-03 — Stage 11 continued: controller integrity and release candidate

- Summary: Ran the broad rendered login/dashboard/create/dataset/app-user/admin
  gate and 390×844 responsive/accessibility checks. Fixed skipped heading
  levels and Streamlit's expired width API. Completed a second requirement
  audit and moved every online deployment/lifecycle/maintenance mutation behind
  the transactional controller queue.
- Runtime hardening: Added live-controller enforcement, bounded waits, strict
  idempotency-key matching, crash requeueing, long-handler lease renewal,
  restricted upload staging, controller-side cleanup, authorized command
  handlers, deployment promotion recovery linked to command identity, and
  idempotent/interruption-safe soft delete, restore, and hard delete.
- Portability/packaging: Moved virtualenv executable layout into POSIX/Windows
  adapters. Built the SDK first and embedded its validated wheel plus buildable
  project in the main WALoader wheel, with installed-prefix resolution instead
  of source-checkout or `PYTHONPATH` dependence. Added migration 007 for
  deployment-command identity.
- Validation:
  - `ruff format --check .`, `ruff check .`, strict `mypy src sdk/src`, and
    `uv lock --check` passed.
  - Final safe suite: 204 passed, 1 optional integration skipped, 1
    sandbox-denied socket test deselected, 85.51% coverage.
  - Final bundle/dependency/preparation/deployment/backup/maintenance/controller
    selection: 61 passed.
  - Both final wheel/sdist pairs built offline. The release environment imported
    the final wheels from `site-packages`, found the embedded SDK wheel/source,
    and applied migrations 001 through 007 with none pending.
  - Native `caddy validate`, recovery/restore rollback, process termination,
    command crash recovery, lifecycle interruption recovery, and docs/config/
    CLI consistency passed.
- Remaining gate: the host rejected the required clean post-fix Streamlit
  restart after its approval/usage limit was reached, and browser policy now
  requires explicit re-authorization of `127.0.0.1:8512`. Stage 11 remains
  uncommitted until the final admin/responsive/accessibility/console rerun.
- External evidence: native Windows 11 and Red Hat commands, plus the optional
  real corporate-index candidate test, remain documented severity-3/external
  follow-up rather than known application defects.

## 2026-07-03 — Stage 11 complete: WALoader release

- Summary: Completed the clean post-fix browser restart and final release gate
  at the user-authorized `127.0.0.1:8512` fixture. WALoader is feature-complete
  against G001 and all eleven implementation milestones are complete.
- Rendered validation:
  - Successful production-mode admin login and dashboard rendering.
  - Correct dashboard and administration H1/H2 hierarchy, including the final
    Platform users heading.
  - Configuration, Apps & health, and Backups administration tabs rendered.
  - The 390×844 mobile dashboard wrapped the HTTP warning, retained a usable
    app card, and had no horizontal overflow.
  - Desktop/mobile accessibility smoke found no unlabeled visible controls,
    missing image alternatives, duplicate IDs, heading skips, or document
    language/title defect.
  - Browser console reported no errors or warnings, and the clean server
    emitted no expired Streamlit width-API warning.
- Final status: no known severity-1/2 defect remains. Native Windows 11 and Red
  Hat execution and the real corporate-index uv candidate remain documented
  external evidence, not release blockers.

## 2026-07-03 — G002 Stage 0: archive contract and upgrade foundation

- Summary: Defined portable archive scope, purpose, selection, conflict, and
  import-plan domain contracts. Added migration 008 for archive identity,
  format/scope/purpose/app-data/protection metadata, import idempotency,
  factory-reset plans/requests, and durable reset outcomes.
- Compatibility: Existing backup rows upgrade as format-v1, manual, full
  archives with app data. The focused upgrade test constructs the released
  seven-migration G001 schema, inserts legacy backup metadata, applies the new
  migration, and verifies defaults and integrity.
- Configuration: Added independently dynamic
  `retention.factory_reset_backup_days`, default 183, including TOML,
  environment, database override, example, safe-display, and documentation
  coverage. Existing protection dates will be archive metadata and therefore
  cannot be shortened by later setting changes.
- Validation:
  - Archive/config/database/backup/docs selection: 37 passed.
  - Full safe suite: 209 passed, 1 optional integration skipped, 1
    sandbox-denied socket test deselected, 85.73% coverage.
  - Formatting, lint, and strict typing passed.
- Private-path review: no repository `private/` content was enumerated or read.
- Next action: implement all scoped archive payloads, verification, plans, and
  rollback-safe full/platform/app restore or import in Stage 1.

## 2026-07-03 — G002 Stage 1: scoped archives and selective restore

- Summary: Introduced format-v2 verified archives with `full`, `platform`,
  `apps`, and `apps-with-data` scopes while preserving format-v1 full-restore
  compatibility. Added configurable aggregate/file/record limits and scope,
  purpose, selected-app, app-data, archive identity, and protection reporting.
- Exact selection: Selective archives use canonical logical records rather
  than a copied SQLite database. Definition-only archives omit dataset
  versions, app users/observations, evidence attachments, app-scoped uploads,
  notifications, and dataset files. Platform archives contain no app records
  or files. Tests add unselected and case-colliding/tampered content and prove
  the verifier rejects it.
- Restore/import: Platform replacement is blocked when target apps exist.
  App imports map owners explicitly or by matching username, create new IDs,
  remap versions/deployments/concepts/datasets/users/attachments/audits, reject
  slug/name/path/notification and duplicate-import conflicts, preserve retained
  state, and publish staged files inside the database transaction boundary.
  An injected post-publish failure rolls back both database rows and files.
- Portability/security: New full archives scrub sessions, runtime commands,
  leases, PIDs, command identities, ports, health state, and environments.
  Selective verification enforces portable paths, declared hashes/sizes,
  reference ownership, resource limits, and no private contents.
- Interfaces/docs: Extended the administrator facade and CLI with scope/app
  selection, owner/slug/name maps, conflict plans, richer archive JSON, and
  selective-operation admin checks. Updated configuration, backup/recovery,
  administration, and README references.
- Validation:
  - Focused archive/backup/CLI/admin/config/docs selection passed.
  - Full safe suite: 223 passed, 1 optional integration skipped, 1
    sandbox-denied socket test deselected, 85.06% coverage.
  - Formatting, lint, and strict typing passed.
- Next action: expose explicit migration commands that compose these services,
  then add target port allocation and environment preparation in Stage 2.

## 2026-07-03 — G002 Stage 2: portable installation and app migration

- Summary: Added administrator-authorized `migration installation` and
  `migration app` export/verify/plan/import command groups over the shared
  format-v2 archive services. Installation imports require an app-empty target;
  app imports require explicit source-to-target owner maps and retain the
  existing deterministic slug/name conflict controls.
- Portability: Cross-root tests use spaces and non-ASCII paths. App imports
  remap every database identity and portable path, preserve unrelated target
  apps/source artifacts, and allocate ports through `PortAllocator` inside the
  import transaction. Whole imports allocate fresh target ports, clear runtime
  identity, preserve desired state, and force stopped observed state.
- Environments: Imported environments are never copied. Without `--prepare`,
  versions are marked `preparation_required`; with it, current versions use the
  normal uv/packaged-SDK test path before commit. Injected uv failures remove
  partial environments/files and roll back IDs and port reservations.
- Recovery hardening: The whole-import failure drill exposed that old SQLite
  WAL state was not part of the rename rollback. Full restore now checkpoints
  the current database before switching and removes only failed replacement
  sidecars during rollback. Full verification also validates structured
  SQLite file paths, relationships, sizes, and hashes rather than trusting a
  recomputed outer manifest.
- Idempotency/docs: Full and app imports record archive ID plus manifest hash
  and reject repeats as `duplicate-import`. Added copyable PowerShell and
  bash/macOS whole/app transfer runbooks, external-private-prerequisite
  guidance, deployment preparation behavior, and troubleshooting.
- Validation:
  - Focused migration/archive/CLI/docs and injected-failure suites passed.
  - Full safe suite: 231 passed, 1 optional integration skipped, 1
    sandbox-denied socket test deselected, 85.01% coverage.
  - Formatting, lint, strict typing, and diff whitespace checks passed.
- Private-path review: no repository `private/` content was enumerated or read.
- Next action: implement the bound, reauthenticated, protected-backup
  factory-reset service and CLI with staged rollback and controlled completion.

## 2026-07-03 — G002 Stage 3: protected, rollback-safe factory reset

- Authorization: Added administrator password reauthentication, one-time
  cryptographically random plan tokens stored only as hashes, ten-minute
  expiry, requester/state-generation binding, exact `RESET WALOADER`
  confirmation, consumed/replayed-plan rejection, and redacted planned,
  denied, confirmed, failed, and successful audit evidence.
- Backup/retention: Apply creates and re-verifies a full archive with purpose
  `factory-reset` before stopping processes or switching state. Protection uses
  the effective `retention.factory_reset_backup_days` (183 by default);
  retention tests prove shorter normal retention cannot delete it early and
  invalid protection metadata is not auto-deleted.
- Reset/recovery: The service verifies recorded child ownership, stops only
  verified child/Caddy processes, preserves desired state in the recovery
  backup, builds a fresh fully migrated database, empties app/data/runtime/log/
  generated-Caddy directories, and preserves all backups, static config,
  installed code, uv cache, and opaque prerequisite references. The fresh
  database has no users/apps, requires bootstrap, and stores nonsecret recovery
  event/request/audit metadata plus the protected archive record.
- Interruption safety: A durable root-level switch journal and same-filesystem
  rollback directories distinguish `switching` from verified `committed`
  state. CLI and UI startup recover the old installation before opening SQLite
  after an interrupted switch. Injected backup creation, verification, and
  mid-switch failures leave usable prior state; the protected backup also
  successfully restores the pre-reset installation.
- Interfaces: Added `waloader admin factory-reset plan|apply`, secure prompt/
  protected-stdin password input, structured previews/results, startup journal
  recovery, and a durable online request. The foreground supervisor detects the
  request, stops Streamlit, releases the controller lease, completes offline,
  and exits rather than mutating its live database in a rerun.
- Documentation: Added PowerShell and bash/macOS reset/application/recovery
  runbooks, retention protection, controlled-shutdown architecture, bootstrap
  instructions, and troubleshooting.
- Validation:
  - Focused factory-reset, CLI, supervisor, archive/retention, migration, and
    documentation suites passed.
  - Full safe suite: 244 passed, 1 optional integration skipped, 1
    sandbox-denied socket test deselected, 85.24% coverage.
  - Formatting, lint, strict typing, and diff whitespace checks passed.
- Private-path review: no repository `private/` content was enumerated or read.
- Next action: expose the shared archive/migration/reset services through
  complete administrator UI workflows and Streamlit AppTest coverage.

## 2026-07-03 — G002 Stage 4: administration recovery workflows

- Shared runtime: Added migration and factory-reset services to the same
  authorized UI service graph used by CLI/runtime code, sharing backup,
  restore, port, process, Caddy, and SDK dependencies. No UI operation invokes
  a shell or CLI subprocess.
- Scoped archives: The Backups tab now selects full/platform/apps/
  apps-with-data scopes and selected versus all active/retained apps. The table
  shows scope, app selection, app-data inclusion, purpose, validity, and
  protection expiry; protected selections explain retention behavior.
- Migration: The new Migration tab exports whole or selected-app archives,
  verifies them, accepts explicit owner/slug/name mapping lines, and renders
  applicability, conflicts, prerequisites, replacement items, and the safe
  offline import/preparation next step.
- Factory reset: The new tab shows deletion counts/paths, preserved categories,
  controller readiness, mandatory full backup/protection expiry, plan
  generation/expiry, separate password reauthentication, and exact
  confirmation. Apply queues the durable request and explains controlled UI
  shutdown, post-reset bootstrap, and protected-backup recovery. Raw plan/
  password/confirmation session state clears on sign-out.
- UI evidence: Streamlit AppTest covers scoped-backup success and invalid empty
  selection, protected archive display, migration empty/conflict/applicable
  states and verification, reset wrong-password denial, accepted request,
  stale-plan rejection, and injected request failure. The complete 14-test UI
  module passed.
- Validation:
  - Full safe suite: 248 passed, 1 optional integration skipped, 1
    sandbox-denied socket test deselected, 85.29% coverage.
  - Formatting, lint, strict typing, docs/CLI consistency, and diff whitespace
    checks passed.
- Private-path review: no repository `private/` content was enumerated or read.
- Next action: complete the G002 audit, packaging and native-available recovery
  gates, then run rendered desktop/mobile/accessibility browser verification.

## 2026-07-03 — G002 Stage 5: release hardening and completion

- Contract audit: Tightened format-v2 verification for selected-app identities,
  included/excluded categories, migrations, versions/platform/time, opaque
  prerequisites, and credential-bearing URLs while preserving format-v1
  compatibility.
- Plan/import hardening: Plans now report categories, target paths, ID
  remapping, dependency-policy incompatibilities, and truthful replacement
  behavior. Migration export accepts source-local `--app-id`. Selective and
  full imports independently verify published hashes, database relationships,
  ownership, record files, and stopped runtime state before commit.
- Failure evidence: Added a post-publish corruption drill proving final
  verification rolls back database rows, files, and reservations. Retained-app
  physical paths receive the same verification. Target dependency conflicts,
  app-ID selection, missing prerequisite reporting, and strict manifest
  metadata are covered.
- Documentation: Updated operator/admin/architecture/deployment/
  troubleshooting/release material, PowerShell and bash workflows, CLI help,
  final evidence, and current progress.
- Validation:
  - Formatting, lint, strict typing, lock check, docs/config/CLI consistency,
    fresh and G001 schema upgrades, old/new/scoped archives, cross-root
    migrations, factory-reset/recovery, and native-available checks passed.
  - Full safe suite: 251 passed, 1 optional integration skipped, 1
    sandbox-denied socket test deselected, 85.20% coverage.
  - WALoader/SDK wheel and sdist builds, artifact-content inspection, clean
    imports, and installed-wheel migration through 008 passed.
- External evidence: Streamlit startup at the authorized loopback URL was
  attempted, but sandbox socket binding was denied; the in-app browser also
  rejected its local-site permission. No alternate browser route was used.
  Windows 11, Red Hat, and corporate-index uv checks remain external. The
  complete 14-workflow Streamlit AppTest suite is green.
- Private-path review: repository `private/` contents were neither enumerated
  nor read. No known severity-1 or severity-2 defect remains.
