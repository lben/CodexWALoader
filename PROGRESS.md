# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Stage 7 — App users and notifications
- Phase: ready to implement
- Last completed stage: Stage 6 — Dataset Concepts

## Stage checklist

- [x] Stage 0 — Repository and executable skeleton
- [x] Stage 1 — Configuration, paths, database, models, and adapters
- [x] Stage 2 — Identity, authorization, audit, and SDK foundation
- [x] Stage 3 — Bundle, versions, dependencies, and uv
- [x] Stage 4 — Ports, processes, controller, and Caddy
- [x] Stage 5 — Transactional deployment and recovery
- [x] Stage 6 — Dataset Concepts
- [ ] Stage 7 — App users and notifications
- [ ] Stage 8 — Backup, restore, retention, and maintenance
- [ ] Stage 9 — Streamlit user and owner UI
- [ ] Stage 10 — Admin UI and operator experience
- [ ] Stage 11 — Documentation, browser verification, and release hardening

## Active acceptance criteria

- Implement app-scoped users, lifecycle, observations, and attachments.
- Complete password operations and the mandatory direct-port authentication gate.
- Implement mail adapters, crash classification, deduplication, and cooldown.

## Last validation

Stage 6 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -k 'not test_port_probe_detects_occupied_port'
./.venv/bin/pytest tests/test_datasets.py tests/test_platform.py \
  tests/test_process_manager.py \
  -k 'not test_port_probe_detects_occupied_port' --no-cov
UV_CACHE_DIR=... ./.venv/bin/uv lock --check
```

Result: formatting, lint, strict typing, and diff checks passed. The safe suite
passed 134 tests with 1 integration skip and the unchanged native socket test
deselected, at 86.07% coverage. All 16 focused dataset/process checks passed.
The standalone SDK rebuild could not resolve its uncached build backend because
network escalation was denied by the current Codex usage limit; its Python
source, dependency declaration, imports, typing, and repository tests passed.

## Known blockers

None in Stage 6. The standalone SDK artifact rebuild remains a release check
when package-index access is available. Native Windows and Red Hat execution
remains a final release-matrix verification item; portable commands are
documented and adapter contracts will be exercised on every host.
