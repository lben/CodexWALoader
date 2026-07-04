# WALoader progress

## Current state

- Goal: `G002 — Portable migration, scoped backups, and factory reset`
- Current stage: Stage 3 — Factory-reset service and CLI
- Phase: plan binding, protected backup, staged reset, and offline completion
- Last completed stage: G002 Stage 2 — Portable migration

## G002 stage checklist

- [x] Stage 0 — Contract, schema, and compatibility
- [x] Stage 1 — Scoped backup and restore
- [x] Stage 2 — Portable migration
- [ ] Stage 3 — Factory-reset service and CLI
- [ ] Stage 4 — Admin UI and operator workflows
- [ ] Stage 5 — Documentation and release hardening

## Active acceptance criteria

- Add factory-reset plans bound to an administrator, expiry, and state
  generation with reauthentication and exact typed confirmation.
- Require and verify a protected full backup before destructive work.
- Stage a fresh migrated installation, switch with rollback safety, preserve
  backup archives/static configuration, and require administrator bootstrap.
- Add CLI plan/apply plus durable controlled-completion and audit behavior.

## Last validation

G002 Stage 2 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -q -k 'not test_port_probe_detects_occupied_port'
```

Result: explicit installation/app migration export, verify, plan, and import;
required owner mapping; ID/relationship/path remapping; target port allocation;
lazy and explicit uv preparation; duplicate rejection; structured full-archive
path validation; and cross-root drills with spaces/non-ASCII paths passed.
Injected selective/full preparation failures rolled back database, filesystem,
port, and environment state. The drill also found and fixed SQLite WAL-aware
full-restore rollback. The full safe suite passed 231 tests with 1 optional
integration skip and 1 sandbox-denied socket test deselected, at 85.01%
coverage.

## External evidence

Native Windows 11 and Red Hat execution remains host-matrix evidence. Adapter
contract tests and cross-platform CI remain available; exact native commands
will be refreshed in Stage 5. The optional real corporate-index uv candidate
also remains external and does not block archive implementation.
