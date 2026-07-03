# WALoader progress

## Current state

- Goal: `G002 — Portable migration, scoped backups, and factory reset`
- Current stage: Stage 1 — Scoped backup and restore
- Phase: scope-aware archive creation, verification, and selective import
- Last completed stage: G002 Stage 0 — Contract, schema, and compatibility

## G002 stage checklist

- [x] Stage 0 — Contract, schema, and compatibility
- [ ] Stage 1 — Scoped backup and restore
- [ ] Stage 2 — Portable migration
- [ ] Stage 3 — Factory-reset service and CLI
- [ ] Stage 4 — Admin UI and operator workflows
- [ ] Stage 5 — Documentation and release hardening

## Active acceptance criteria

- Implement full, platform, apps, and apps-with-data archive scopes.
- Preserve format-v1 full-backup verification and restore.
- Prove excluded categories are absent from selective archives.
- Plan and apply platform replacement and app merge/import with deterministic
  conflicts, staged files, ID remapping, and rollback.
- Extend shared services and CLI without duplicating archive logic.

## Last validation

G002 Stage 0 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -q -k 'not test_port_probe_detects_occupied_port'
```

Result: the released seven-migration G001 schema upgraded through
`008_portable_archives.sql`; fresh and repeat migrations, legacy backup
defaults, archive models, configuration/default/example consistency, and the
full safe suite passed. The suite result was 209 passed, 1 optional integration
skip, 1 sandbox-denied socket test deselected, and 85.73% coverage.

## External evidence

Native Windows 11 and Red Hat execution remains host-matrix evidence. Adapter
contract tests and cross-platform CI remain available; exact native commands
will be refreshed in Stage 5. The optional real corporate-index uv candidate
also remains external and does not block archive implementation.
