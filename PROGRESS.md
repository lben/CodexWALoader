# WALoader progress

## Current state

- Goal: `G002 — Portable migration, scoped backups, and factory reset`
- Current stage: Stage 4 — Admin UI and operator workflows
- Phase: scoped archive, migration, protected-backup, and reset UI workflows
- Last completed stage: G002 Stage 3 — Factory-reset service and CLI

## G002 stage checklist

- [x] Stage 0 — Contract, schema, and compatibility
- [x] Stage 1 — Scoped backup and restore
- [x] Stage 2 — Portable migration
- [x] Stage 3 — Factory-reset service and CLI
- [ ] Stage 4 — Admin UI and operator workflows
- [ ] Stage 5 — Documentation and release hardening

## Active acceptance criteria

- Add complete scoped-backup selectors, archive protection explanations, and
  migration verify/plan/import previews to the Administration UI.
- Add reauthenticated factory-reset planning, exact confirmation, durable
  supervisor handoff, shutdown/recovery guidance, and progress states.
- Cover UI success, denial, validation, empty/conflict, stale-plan, and
  service-failure states with Streamlit AppTest.

## Last validation

G002 Stage 3 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -q -k 'not test_port_probe_detects_occupied_port'
```

Result: bound/re-authenticated/expiring plans, exact typed confirmation,
one-time replay protection, protected full backup, verified owned process/Caddy
shutdown, staged fresh schema, bootstrap requirement, durable reset outcome,
and journaled rollback/restart recovery passed. Backup creation, backup
verification, process, and mid-switch failures preserve the original
installation; the protected archive restores it. CLI and controlled supervisor
completion passed. The full safe suite passed 244 tests with 1 optional
integration skip and 1 sandbox-denied socket test deselected, at 85.24%
coverage.

## External evidence

Native Windows 11 and Red Hat execution remains host-matrix evidence. Adapter
contract tests and cross-platform CI remain available; exact native commands
will be refreshed in Stage 5. The optional real corporate-index uv candidate
also remains external and does not block archive implementation.
