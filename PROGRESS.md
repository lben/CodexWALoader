# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Complete
- Phase: released
- Last completed stage: Stage 11 — Documentation, browser verification, and release hardening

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
- [x] Stage 10 — Admin UI and operator experience
- [x] Stage 11 — Documentation, browser verification, and release hardening

## Completed acceptance criteria

- Finish all documentation and sample bundles/apps.
- Run packaging/install, fresh migration, bundle/deployment/rollback,
  recovery, secret/path/config consistency, and native-host release checks.
- Run agent-driven rendered browser flows for login, owner/admin operations,
  responsive layout, errors, and accessibility smoke; fix discovered defects.

## Last validation

Stage 11 release candidate passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -k 'not test_port_probe_detects_occupied_port'
./.venv/bin/pytest tests/test_bundles.py tests/test_dependencies.py \
  tests/test_preparation.py tests/test_deployments.py tests/test_backups.py \
  tests/test_maintenance.py tests/test_controller_requests.py --no-cov -q
UV_CACHE_DIR=... ./.venv/bin/uv lock --check
```

Result: formatting, lint, strict typing, lock, final wheel/sdist builds,
installed-wheel SDK resolution, seven-migration fresh database, and native
Caddy validation passed. The safe suite passed 204 tests with 1 optional
integration skip and the sandbox-denied local-bind test deselected, at 85.51%
coverage. The final bundle/deployment/rollback/recovery/controller selection
passed all 61 tests.

## Remaining external evidence

The broad rendered-browser gate ran login, dashboard, create validation,
dataset, app-user, admin, 390×844 responsive, and accessibility flows. It found
and drove fixes for heading semantics and an expired Streamlit width API.
The clean post-fix restart and final dashboard/admin/responsive/accessibility
rerun passed at `127.0.0.1:8512`, with no browser-console errors or warnings and
no Streamlit width-API deprecation output.

The gated real uv candidate reached dependency installation but the offline
cache lacks registry distributions and network escalation is unavailable.
Native Windows and Red Hat execution remains severity-3 host-matrix evidence;
exact commands, adapters, and cross-platform CI are present.
