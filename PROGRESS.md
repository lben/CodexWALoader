# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Stage 8 — Backup, restore, retention, and maintenance
- Phase: ready to implement
- Last completed stage: Stage 7 — App users and notifications

## Stage checklist

- [x] Stage 0 — Repository and executable skeleton
- [x] Stage 1 — Configuration, paths, database, models, and adapters
- [x] Stage 2 — Identity, authorization, audit, and SDK foundation
- [x] Stage 3 — Bundle, versions, dependencies, and uv
- [x] Stage 4 — Ports, processes, controller, and Caddy
- [x] Stage 5 — Transactional deployment and recovery
- [x] Stage 6 — Dataset Concepts
- [x] Stage 7 — App users and notifications
- [ ] Stage 8 — Backup, restore, retention, and maintenance
- [ ] Stage 9 — Streamlit user and owner UI
- [ ] Stage 10 — Admin UI and operator experience
- [ ] Stage 11 — Documentation, browser verification, and release hardening

## Active acceptance criteria

- Implement complete, verified state backups and atomic staged restore.
- Implement soft-delete/hard-delete and backup/log retention policies.
- Implement maintenance locking, scheduling, CLI, and a full recovery drill.

## Last validation

Stage 7 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -k 'not test_port_probe_detects_occupied_port'
./.venv/bin/pytest tests/test_app_users.py tests/test_deployments.py \
  tests/test_notifications.py --no-cov
UV_CACHE_DIR=... ./.venv/bin/uv lock --check
```

Result: formatting, lint, strict typing, and diff checks passed. The safe suite
passed 145 tests with 1 integration skip and the unchanged native socket test
deselected, at 85.06% coverage. All 15 focused app-user, direct-gate,
deployment, and notification checks passed.

## Known blockers

None in Stage 7. The standalone SDK artifact rebuild remains a release check
when package-index access is available. Native Windows and Red Hat execution
remains a final release-matrix verification item; portable commands are
documented and adapter contracts will be exercised on every host.
