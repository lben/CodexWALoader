# WALoader progress

## Current state

- Goal: `G002 — Portable migration, scoped backups, and factory reset`
- Current stage: Stage 5 — Documentation and release hardening
- Phase: requirement audit, packaging/recovery gates, and rendered browser QA
- Last completed stage: G002 Stage 4 — Admin UI and operator workflows

## G002 stage checklist

- [x] Stage 0 — Contract, schema, and compatibility
- [x] Stage 1 — Scoped backup and restore
- [x] Stage 2 — Portable migration
- [x] Stage 3 — Factory-reset service and CLI
- [x] Stage 4 — Admin UI and operator workflows
- [ ] Stage 5 — Documentation and release hardening

## Active acceptance criteria

- Complete the requirement-by-requirement G002 documentation/implementation
  audit and close any evidence gaps.
- Run fresh/G001 schema, old/new archive, scoped recovery, cross-root
  migration, factory-reset, packaging/fresh-install, docs/CLI, and secret/path
  gates.
- Run authorized rendered desktop/mobile browser and accessibility checks at
  `http://127.0.0.1:8512`, then record release evidence.

## Last validation

G002 Stage 4 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -q -k 'not test_port_probe_detects_occupied_port'
```

Result: Administration now exposes all four backup scopes and selected/all-app
rules, complete archive/protection metadata, migration export/verify/conflict
planning, and the two-step reauthenticated factory-reset plan/controlled
shutdown request. Streamlit AppTest covers success, denial, invalid selection,
empty migration state, conflict/applicable plans, stale reset plans, and
injected queue failure. Sensitive reset session state clears on sign-out. The
full safe suite passed 248 tests with 1 optional integration skip and 1
sandbox-denied socket test deselected, at 85.29% coverage.

## External evidence

Native Windows 11 and Red Hat execution remains host-matrix evidence. Adapter
contract tests and cross-platform CI remain available; exact native commands
will be refreshed in Stage 5. The optional real corporate-index uv candidate
also remains external and does not block archive implementation.
