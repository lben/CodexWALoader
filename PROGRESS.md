# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Stage 2 — Identity, authorization, audit, and SDK foundation
- Phase: ready to implement
- Last completed stage: Stage 1 — Configuration, paths, database, models, and
  adapters

## Stage checklist

- [x] Stage 0 — Repository and executable skeleton
- [x] Stage 1 — Configuration, paths, database, models, and adapters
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

- Implement admin bootstrap, password hashing, sessions, throttling, and
  service-layer authorization.
- Complete security audit recording and the versioned child SDK foundation.
- Define and test the mandatory child authentication gate.

## Last validation

Stage 1 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src
./.venv/bin/pytest
UV_CACHE_DIR=data/uv-cache ./.venv/bin/uv lock --check
./.venv/bin/waloader config validate \
    --config config/waloader.example.toml
WALOADER_DATA_DIR="data/stage1-cli/state with spaces" \
    ./.venv/bin/waloader db migrate
WALOADER_DATA_DIR="data/stage1-cli/state with spaces" \
    ./.venv/bin/waloader db status
```

Result: all commands passed; 48 tests passed; total coverage 88.67%. Native
macOS process launch/identity/termination, cross-process locking, SQLite
migration/integrity, path-with-spaces, symlink containment, and socket
occupation were exercised.

## Known blockers

None. Native Windows and Red Hat execution remains a final release-matrix
verification item; portable commands are documented and adapter contracts will
be exercised on every host.
