# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Stage 4 — Ports, processes, controller, and Caddy
- Phase: ready to implement
- Last completed stage: Stage 3 — Bundle, versions, dependencies, and uv

## Stage checklist

- [x] Stage 0 — Repository and executable skeleton
- [x] Stage 1 — Configuration, paths, database, models, and adapters
- [x] Stage 2 — Identity, authorization, audit, and SDK foundation
- [x] Stage 3 — Bundle, versions, dependencies, and uv
- [ ] Stage 4 — Ports, processes, controller, and Caddy
- [ ] Stage 5 — Transactional deployment and recovery
- [ ] Stage 6 — Dataset Concepts
- [ ] Stage 7 — App users and notifications
- [ ] Stage 8 — Backup, restore, retention, and maintenance
- [ ] Stage 9 — Streamlit user and owner UI
- [ ] Stage 10 — Admin UI and operator experience
- [ ] Stage 11 — Documentation, browser verification, and release hardening

## Active acceptance criteria

- Implement transactional port reservations and verified process lifecycle.
- Implement controller lock/lease, desired/observed state, idempotent commands,
  reconciliation, and health primitives.
- Implement generated Caddy configuration, validation, process wrapper, and CLI.

## Last validation

Stage 3 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src
./.venv/bin/pytest
./.venv/bin/pytest -k 'not test_port_probe_detects_occupied_port'
WALOADER_INTEGRATION_UV=... WALOADER_INTEGRATION_UV_CACHE=... \
    ./.venv/bin/pytest tests/integration/test_real_uv_candidate.py \
    -q --no-cov
WALOADER_UV_BINARY=... WALOADER_PYTHON_BINARY=... \
    WALOADER_UV_CACHE_DIR=... ./.venv/bin/waloader uv preflight
```

Result: formatting, lint, strict typing, and lock checks passed. The safe
post-change suite passed 105 tests with 1 integration skip and 1 unchanged
native socket test deselected, at 85.23% coverage. The real end-to-end bundle
drill reconstructed an immutable version, generated a lock in its runtime
copy, created/synced a child venv, built/installed the standalone SDK, and
passed the uploaded child test. uv preflight passed. The unchanged native
socket test had passed in the immediately preceding full native suite; a final
rerun request was denied by the execution layer's temporary usage limit, not
by test output.

## Known blockers

None. Native Windows and Red Hat execution remains a final release-matrix
verification item; portable commands are documented and adapter contracts will
be exercised on every host.
