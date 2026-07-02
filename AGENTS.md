# WALoader agent guidance

## Mission

Build and maintain WALoader: a portable Python 3.12 and Streamlit platform that
lets approved employees upload, validate, deploy, operate, and retire trusted
LLM-generated Streamlit applications on Windows, macOS, and Linux/Red Hat
without requiring root access, containers, systemd, cron, or global package
installation.

The active goal in `goals/` is the authoritative definition of scope and done.
`WALoaderInitialWriteup.txt` is historical product input. When it conflicts
with this file or the active goal, use this file first and the active goal for
the more specific requirement.

## Trust and security boundary

- Uploaded child applications and their tests are trusted code from approved
  employees. WALoader is not a sandbox and must say so in operator and user
  documentation.
- Still validate bundles, dependencies, paths, sizes, and configuration to
  prevent mistakes and accidental cross-project damage.
- Do not inspect, enumerate, copy, summarize, log, or modify the contents of
  the repository-local `private/` directory or any external credential
  file/directory explicitly identified as private by configuration or the user.
- Protected private paths may be stored as opaque configuration values and
  passed unchanged to the external program that owns them, such as `uv`. Never
  open those files or expose their contents. OS-managed temporary directories
  such as macOS `/private/tmp` are not repository private data and may be used
  normally without scanning unrelated contents.
- Never hardcode or commit secrets, credentials, certificate private material,
  token-bearing URLs, passwords, or uploaded business data.
- Passwords must use a modern password hash. Logs and user-facing errors must
  redact credentials and authenticated repository URLs.
- Authenticated production use should prefer externally managed HTTPS.
  WALoader must not assume it can issue certificates or change corporate
  infrastructure. Explicitly allowed intranet HTTP remains supported with a
  visible warning.
- Child application listeners should bind to loopback when routed through
  Caddy. Do not expose a direct child port that bypasses required authentication.

## Engineering rules

- Keep the portable domain and service layers independent of Streamlit and the
  operating system.
- Put process, signal, locking, executable discovery, and startup integration
  differences behind small typed platform adapters selected at runtime.
- Use `pathlib.Path`, `os.pathsep`, argument-vector subprocess calls, and Python
  APIs. Do not embed shell-specific commands in application services.
- Support paths containing spaces and non-ASCII characters. Treat
  case-insensitive and Windows-reserved path collisions as invalid bundle
  input on every platform so the same bundle behaves everywhere.
- Use SQLite migrations and explicit transactions. Do not mutate schemas ad hoc.
- Use per-child-app virtual environments and a shared uv cache. Install the
  versioned `waloader_sdk` package into each environment; do not inject the
  WALoader source tree through `PYTHONPATH`.
- Keep configuration documented and derived from a small set of roots. Every
  setting must appear in both the example configuration and configuration
  documentation.
- Keep UI code thin. The UI and CLI must call the same service layer.
- Treat deployment as a staged transaction: validate, reconstruct, install,
  test, stop/switch only when ready, health-check, promote, and roll back on
  failure.
- Treat dataset replacement, version promotion, backup creation, and restore
  as atomic operations with validation before commit.
- Use the standard logging package. `print` is acceptable only for CLI output.
- Do not weaken a test or silently narrow a requirement to obtain a passing run.
- Preserve unrelated user changes. Do not use destructive Git operations.

## Goal execution

- Work through the active goal's internal stages in dependency order. The
  stages are checkpoints, not separate goals.
- Maintain `PROGRESS.md` as a concise current-state checklist and append every
  material work session to `DEVLOG.md`.
- Before implementing a stage, inspect the current code and confirm that its
  prerequisites exist. Implement service behavior before its UI client.
- Finish a safe, in-scope stage rather than stopping at scaffolding. If blocked,
  record the exact blocker, attempted validation, and smallest next action.
- Make reasonable, reversible implementation decisions without asking the user.
  Ask only when a choice changes product scope, trust boundaries, external
  infrastructure, or data-loss risk.
- Keep documentation and configuration examples synchronized with behavior.
- After completing each internal goal stage, run all tests and validation
  applicable to that stage. Only when they pass, update `PROGRESS.md` and
  `DEVLOG.md`, review the staged diff, and create one Git commit for the
  completed stage.
- Use a concise commit message such as `stage 03: implement bundle deployment`.
  Include only the completed stage's intended changes and its documentation.
- Do not commit a partially implemented stage, known failing tests, generated
  runtime data, secrets, caches, virtual environments, or unrelated user
  changes. Do not amend or rewrite existing commits without user instruction.
- If a stage is blocked or its applicable validation fails, leave it
  uncommitted, record the exact state in `DEVLOG.md`, fix it when possible, and
  commit only after the stage satisfies its acceptance criteria.

## Verification

- Run focused tests while iterating and the complete release suite before
  declaring the goal complete.
- Test service behavior, migrations, concurrency-sensitive state transitions,
  path safety, redaction, backup/restore, and platform adapters.
- Test Streamlit workflows with its application-testing facilities where
  practical.
- Start the local application and use agent-driven browser testing for
  important rendered workflows, responsive layout, and error/empty states.
  Use Chrome or a test-auth mechanism for signed-in workflows when the in-app
  browser cannot retain authentication.
- Mock only true external boundaries. Include real subprocess, socket, SQLite,
  and local HTTP integration tests where they materially reduce risk.
- Platform-specific tests must run conditionally on their host, while shared
  contract tests exercise every adapter through fakes on all hosts.
- Goal completion requires all release gates in the active goal to pass and no
  known severity-1 or severity-2 defects. “Bug free” is not an acceptable
  unverifiable completion claim.
- Before final completion, verify that every completed internal stage has its
  own successful commit and that the working tree contains no unintended or
  uncommitted implementation changes.

## Review priorities

Review changes in this order:

1. data loss, authentication bypass, secret leakage, or command/path injection;
2. failed deployment rollback or incorrect runtime reconciliation;
3. cross-platform behavior and upgrade/migration safety;
4. missing tests for changed behavior;
5. operator clarity and UI usability.
