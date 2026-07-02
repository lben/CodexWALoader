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
