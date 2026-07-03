# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Stage 9 — Streamlit user and owner UI
- Phase: ready to implement
- Last completed stage: Stage 8 — Backup, restore, retention, and maintenance

## Stage checklist

- [x] Stage 0 — Repository and executable skeleton
- [x] Stage 1 — Configuration, paths, database, models, and adapters
- [x] Stage 2 — Identity, authorization, audit, and SDK foundation
- [x] Stage 3 — Bundle, versions, dependencies, and uv
- [x] Stage 4 — Ports, processes, controller, and Caddy
- [x] Stage 5 — Transactional deployment and recovery
- [x] Stage 6 — Dataset Concepts
- [x] Stage 7 — App users and notifications
- [x] Stage 8 — Backup, restore, retention, and maintenance
- [ ] Stage 9 — Streamlit user and owner UI
- [ ] Stage 10 — Admin UI and operator experience
- [ ] Stage 11 — Documentation, browser verification, and release hardening

## Active acceptance criteria

- Implement login/password flows and the responsive owner dashboard.
- Implement create/deploy/retry and app configuration/lifecycle workflows.
- Implement Dataset Concepts, app users, versions/status/logs, and AppTest coverage.

## Last validation

Stage 8 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -k 'not test_port_probe_detects_occupied_port'
./.venv/bin/pytest tests/test_backups.py tests/test_maintenance.py \
  tests/test_cli.py tests/test_controller.py --no-cov
UV_CACHE_DIR=... ./.venv/bin/uv lock --check
```

Result: formatting, lint, strict typing, and diff checks passed. The safe suite
passed 156 tests with 1 integration skip and the unchanged native socket test
deselected, at 85.12% coverage. All 23 focused recovery, retention, CLI, and
controller checks passed.

## Known blockers

None in Stage 8. The standalone SDK artifact rebuild remains a release check
when package-index access is available. Native Windows and Red Hat execution
remains a final release-matrix verification item; portable commands are
documented and adapter contracts will be exercised on every host.
