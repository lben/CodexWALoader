# WALoader progress

## Current state

- Goal: `G002 — Portable migration, scoped backups, and factory reset`
- Current stage: Complete
- Phase: G002 implementation and all achievable release gates complete
- Last completed stage: G002 Stage 5 — Documentation and release hardening

## G002 stage checklist

- [x] Stage 0 — Contract, schema, and compatibility
- [x] Stage 1 — Scoped backup and restore
- [x] Stage 2 — Portable migration
- [x] Stage 3 — Factory-reset service and CLI
- [x] Stage 4 — Admin UI and operator workflows
- [x] Stage 5 — Documentation and release hardening

## Completion evidence

- Format-v2 manifests now verify every required metadata declaration, and
  import plans expose categories, target paths, ID remapping, target dependency
  incompatibilities, and truthful replacement semantics.
- Child export accepts stable source slug/ID. Full and app imports perform final
  ownership, relationship, stopped-runtime, record-file, and immutable-file
  hash verification with rollback on failure.
- Static, full suite, schema/archive/recovery/migration/reset, CLI/docs/config,
  packaging, clean-import, installed-wheel migration, native-available, and
  secret/path gates are recorded in `docs/release-evidence.md`.

## Last validation

G002 Stage 5 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -q -k 'not test_port_probe_detects_occupied_port'
```

Result: 251 tests passed, 1 optional integration test skipped, and 1
sandbox-denied socket test was deselected, at 85.20% coverage. WALoader and SDK
wheel/sdist builds, clean imports, installed-wheel migration through script
008, compatibility/recovery/migration/reset drills, and the final requirement
audit passed.

## External evidence

Native Windows 11/Red Hat and the corporate-index uv candidate remain
host/external evidence. The authorized rendered browser attempt was also
unavailable because this sandbox denied Streamlit's loopback bind and the
browser rejected its current local-site permission. These are recorded without
being called passed; the 14-workflow Streamlit AppTest suite is green.
