# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Stage 1 — Configuration, paths, database, models, and adapters
- Phase: ready to implement
- Last completed stage: Stage 0 — Repository and executable skeleton

## Stage checklist

- [x] Stage 0 — Repository and executable skeleton
- [ ] Stage 1 — Configuration, paths, database, models, and adapters
- [ ] Stage 2 — Identity, authorization, audit, and SDK foundation
- [ ] Stage 3 — Bundle, versions, dependencies, and uv
- [ ] Stage 4 — Ports, processes, controller, and Caddy
- [ ] Stage 5 — Transactional deployment and recovery
- [ ] Stage 6 — Dataset Concepts
- [ ] Stage 7 — App users and notifications
- [ ] Stage 8 — Backup, restore, retention, and maintenance
- [ ] Stage 9 — Streamlit user and owner UI
- [ ] Stage 10 — Admin UI and operator experience
- [ ] Stage 11 — Documentation, browser verification, and release hardening

## Active acceptance criteria

- Complete configuration derivation, redaction, protected-path opacity, and
  portable filesystem safety.
- Add SQLite migrations, transactions, repositories, and core domain models.
- Add POSIX/Windows platform adapter interfaces, contract tests, and native
  macOS integration tests.

## Last validation

Stage 0 passed on macOS 26.5.1 with Python 3.12.2:

```text
UV_PROJECT_ENVIRONMENT=data/stage0-venv UV_CACHE_DIR=data/uv-cache \
  ./.venv/bin/uv sync --group dev --frozen
data/stage0-venv/bin/ruff format --check .
data/stage0-venv/bin/ruff check .
data/stage0-venv/bin/mypy src
data/stage0-venv/bin/pytest
data/stage0-venv/bin/waloader version
data/stage0-venv/bin/waloader config validate \
  --config config/waloader.example.toml
```

Result: all commands passed; 11 tests passed; total coverage 92.04%.

## Known blockers

None. Native Windows and Red Hat execution remains a final release-matrix
verification item; portable commands are documented and adapter contracts will
be exercised on every host.
