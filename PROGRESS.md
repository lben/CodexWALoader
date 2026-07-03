# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Stage 10 — Admin UI and operator experience
- Phase: ready to implement
- Last completed stage: Stage 9 — Streamlit user and owner UI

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
- [x] Stage 9 — Streamlit user and owner UI
- [ ] Stage 10 — Admin UI and operator experience
- [ ] Stage 11 — Documentation, browser verification, and release hardening

## Active acceptance criteria

- Implement admin configuration/users, controller/reconciliation, apps, Caddy,
  health, backups/restore planning, retention, and diagnostics panels.
- Complete CLI parity and portable startup-definition generation.
- Make destructive confirmations, restart requirements, and HTTP warnings
  unmistakable.

## Last validation

Stage 9 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -k 'not test_port_probe_detects_occupied_port'
./.venv/bin/pytest tests/test_ui_app.py tests/test_slugs_apps.py \
  tests/test_app_operations.py tests/test_cli.py --no-cov -q
UV_CACHE_DIR=... ./.venv/bin/uv lock --check
```

Result: formatting, lint, strict typing, and lock checks passed. The safe suite
passed 167 tests with 1 integration skip and the unchanged native socket test
deselected, at 85.07% coverage. All 23 focused UI, slug/app, operation, and CLI
checks passed.

## Known blockers

None in Stage 9. The standalone SDK artifact rebuild remains a release check
when package-index access is available. Native Windows and Red Hat execution
remains a final release-matrix verification item; portable commands are
documented and adapter contracts will be exercised on every host.
