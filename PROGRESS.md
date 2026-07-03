# WALoader progress

## Current state

- Goal: `G002 — Portable migration, scoped backups, and factory reset`
- Current stage: Stage 2 — Portable migration
- Phase: explicit platform/app export, verify, plan, import, and preparation
- Last completed stage: G002 Stage 1 — Scoped backup and restore

## G002 stage checklist

- [x] Stage 0 — Contract, schema, and compatibility
- [x] Stage 1 — Scoped backup and restore
- [ ] Stage 2 — Portable migration
- [ ] Stage 3 — Factory-reset service and CLI
- [ ] Stage 4 — Admin UI and operator workflows
- [ ] Stage 5 — Documentation and release hardening

## Active acceptance criteria

- Add explicit whole-installation and child-app migration command groups by
  composing the verified archive services.
- Support export, verify, plan, and import with owner/name/slug mapping.
- Allocate imported app ports through the normal service and provide explicit
  environment preparation without copying host-specific environments.
- Prove duplicate-import behavior, unrelated-state preservation, and
  cross-root paths containing spaces and non-ASCII characters.

## Last validation

G002 Stage 1 passed on macOS 26.5.1 with Python 3.12.2:

```text
./.venv/bin/ruff format --check .
./.venv/bin/ruff check .
./.venv/bin/mypy src sdk/src
./.venv/bin/pytest -q -k 'not test_port_probe_detects_occupied_port'
```

Result: format-v2 full/platform/apps/apps-with-data archives, legacy-v1
verification, exact category exclusion, canonical record validation,
platform replacement, app ID/relationship/path remapping, retained-app import,
deterministic owner/name/slug conflicts, duplicate rejection, resource limits,
and failure-injected filesystem/database rollback passed. The full safe suite
passed 223 tests with 1 optional integration skip and 1 sandbox-denied socket
test deselected, at 85.06% coverage.

## External evidence

Native Windows 11 and Red Hat execution remains host-matrix evidence. Adapter
contract tests and cross-platform CI remain available; exact native commands
will be refreshed in Stage 5. The optional real corporate-index uv candidate
also remains external and does not block archive implementation.
