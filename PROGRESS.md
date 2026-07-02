# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Stage 6 — Dataset Concepts
- Phase: ready to implement
- Last completed stage: Stage 5 — Transactional deployment and recovery

## Stage checklist

- [x] Stage 0 — Repository and executable skeleton
- [x] Stage 1 — Configuration, paths, database, models, and adapters
- [x] Stage 2 — Identity, authorization, audit, and SDK foundation
- [x] Stage 3 — Bundle, versions, dependencies, and uv
- [x] Stage 4 — Ports, processes, controller, and Caddy
- [x] Stage 5 — Transactional deployment and recovery
- [ ] Stage 6 — Dataset Concepts
- [ ] Stage 7 — App users and notifications
- [ ] Stage 8 — Backup, restore, retention, and maintenance
- [ ] Stage 9 — Streamlit user and owner UI
- [ ] Stage 10 — Admin UI and operator experience
- [ ] Stage 11 — Documentation, browser verification, and release hardening

## Active acceptance criteria

- Implement app-scoped Dataset Concept CRUD and immutable dataset versions.
- Implement CSV/Parquet/XLSX/XLS schema inference/diff and atomic replacement.
- Implement the SDK loader and missing-data presentation contract.

## Last validation

Stage 5 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src
./.venv/bin/pytest
./.venv/bin/pytest -k 'not test_port_probe_detects_occupied_port'
./.venv/bin/pytest tests/test_deployments.py --no-cov
```

Result: formatting, lint, strict typing, and diff checks passed. The safe suite
passed 125 tests with 1 integration skip and the unchanged native socket test
deselected, at 86.24% coverage. All five transactional deployment/failure
injection tests passed.

## Known blockers

None. Native Windows and Red Hat execution remains a final release-matrix
verification item; portable commands are documented and adapter contracts will
be exercised on every host.
