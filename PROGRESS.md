# WALoader progress

## Current state

- Goal: `G001 — Implement and release WALoader`
- Current stage: Stage 3 — Bundle, versions, dependencies, and uv
- Phase: ready to implement
- Last completed stage: Stage 2 — Identity, authorization, audit, and SDK
  foundation

## Stage checklist

- [x] Stage 0 — Repository and executable skeleton
- [x] Stage 1 — Configuration, paths, database, models, and adapters
- [x] Stage 2 — Identity, authorization, audit, and SDK foundation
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

- Implement deterministic bundle v1 parsing, attachments, manifests, and
  immutable app versions.
- Implement slug generation, dependency-policy validation, uv environment
  construction, redaction, preflight, and candidate virtual environments.
- Reconstruct, install, and test a sample child app entirely in staging.

## Last validation

Stage 2 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src
./.venv/bin/pytest
./.venv/bin/pytest
UV_CACHE_DIR=data/uv-cache ./.venv/bin/uv build --project sdk
python3 -m venv data/sdk-wheel-venv
UV_CACHE_DIR=data/uv-cache ./.venv/bin/uv pip install \
    --python data/sdk-wheel-venv/bin/python --no-deps \
    sdk/dist/waloader_sdk-0.1.0-py3-none-any.whl
```

Result: all commands passed; 61 tests passed; total coverage 86.21%. The SDK
wheel installed into a fresh environment with `waloader_sdk` present and the
internal `waloader` package absent.

## Known blockers

None. Native Windows and Red Hat execution remains a final release-matrix
verification item; portable commands are documented and adapter contracts will
be exercised on every host.
