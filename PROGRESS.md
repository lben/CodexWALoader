# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Stage 5 — Transactional deployment and recovery
- Phase: ready to implement
- Last completed stage: Stage 4 — Ports, processes, controller, and Caddy

## Stage checklist

- [x] Stage 0 — Repository and executable skeleton
- [x] Stage 1 — Configuration, paths, database, models, and adapters
- [x] Stage 2 — Identity, authorization, audit, and SDK foundation
- [x] Stage 3 — Bundle, versions, dependencies, and uv
- [x] Stage 4 — Ports, processes, controller, and Caddy
- [ ] Stage 5 — Transactional deployment and recovery
- [ ] Stage 6 — Dataset Concepts
- [ ] Stage 7 — App users and notifications
- [ ] Stage 8 — Backup, restore, retention, and maintenance
- [ ] Stage 9 — Streamlit user and owner UI
- [ ] Stage 10 — Admin UI and operator experience
- [ ] Stage 11 — Documentation, browser verification, and release hardening

## Active acceptance criteria

- Implement the exact reusable deployment transaction for create/update/retry.
- Promote only after health and restart the prior version on candidate failure.
- Cover install, test, launch, health, rollback, and rollback-failure injection.

## Last validation

Stage 4 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src
./.venv/bin/pytest
./.venv/bin/pytest -k 'not test_port_probe_detects_occupied_port'
./.venv/bin/pytest tests/test_process_manager.py --no-cov
```

Result: formatting, lint, strict typing, and diff checks passed. The safe suite
passed 120 tests with 1 integration skip and the unchanged native socket test
deselected, at 85.57% coverage. Native macOS owned-process
start/reconcile/stop and Caddy wrapper process tests passed. The actual socket
occupation probe remains green from the earlier native suite.

## Known blockers

None. Native Windows and Red Hat execution remains a final release-matrix
verification item; portable commands are documented and adapter contracts will
be exercised on every host.
