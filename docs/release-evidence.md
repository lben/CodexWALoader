# Release evidence — G002 — 2026-07-03

Status: all achievable in-repository G002 gates are green. Native Windows 11
and Red Hat execution, the corporate package index, and this run's rendered
browser gate remain explicitly external/unavailable evidence; none is reported
as passed.

## Host, static checks, and full suite

```text
Host: macOS 26.5.1 (Darwin 25.5.0, arm64)
Python: 3.12.2
uv: 0.11.26

ruff format --check .       passed
ruff check .                passed
mypy src sdk/src            passed (strict)
pytest safe suite           251 passed, 1 integration skip, 1 socket deselected
coverage                    85.20% (threshold 85%)
uv lock --check             passed
```

The deselected test is the occupied-loopback-port probe. A separate native
selection passed 41 platform/path/startup/process/UI tests; only that socket
test failed because this execution sandbox denies `bind(127.0.0.1, 0)`.
The same restriction prevented Streamlit from binding the authorized test port.

## Schema and archive/recovery evidence

- Empty and released seven-migration G001 databases upgrade through
  `008_portable_archives.sql`; migration is repeatable and transactional.
- Format-v1 full archives remain verifiable/restorable. Format-v2 verification
  covers full, platform, app-definition, and app-with-data scopes, selected/all
  active and retained apps, declared category truthfulness, structured
  relationships, portable paths, limits, and per-file/manifest hashes.
- Tampered metadata/files, missing or extra files, traversal, symlinks,
  case/Unicode/Windows collisions, newer formats/migrations, unsafe database
  paths, and insufficient space are rejected.
- Full recovery restores ownership, versions, datasets, app-user evidence,
  desired state, and immutable hashes into an independent root. Platform
  replacement and app definition/data imports have independent round trips.
- Mid-switch, preparation, and final published-file verification failures
  restore the prior database/files and remove partial IDs and reservations.

## Migration and factory-reset evidence

- Whole-installation and child-app migration cross-root drills use paths with
  spaces and non-ASCII characters. App export accepts stable slugs or
  source-local IDs; import requires explicit owner mapping, allocates new IDs
  and ports, preserves relationships and unrelated apps, and rejects repeats.
- Plans report included categories, target paths, free-space requirement,
  replacements, ID-remapping policy, prerequisites, collisions, and target
  dependency-policy incompatibilities. App merge plans truthfully report no
  replacement.
- Full and app imports finish with database integrity/foreign-key, ownership,
  stopped-runtime, record-file, and immutable-file hash verification.
- Factory-reset tests cover authorization, reauthentication, exact phrase,
  stale/expired/replayed plans, mandatory verified full backup, 183-day default
  protection, retention interaction, verified process/Caddy handling, durable
  request/handoff, switch interruption recovery, redacted audit, clean schema,
  backup discoverability, bootstrap requirement, and restoration from the
  protected archive.

## CLI, UI, configuration, and documentation

- CLI parsing/output tests cover all archive scopes, installation/app
  migration export/verify/plan/import, `--app-id`, mapping syntax, secure
  factory-reset plan/apply, and exit behavior. PowerShell and bash/macOS
  runbooks are copyable and keep password input off normal arguments.
- Fourteen Streamlit AppTest workflows cover empty/success/denial/validation,
  scoped backup/protection, migration conflict/applicable plans, and reset
  success/staleness/injected request failure. CLI and UI use the shared
  services; the UI never shells out.
- The checked-in example equals defaults, every example setting is documented,
  `retention.factory_reset_backup_days` defaults to 183, required docs exist,
  and CLI help exposes the documented command groups.
- Source/config/docs scans excluding repository `private/` found no private key
  or committed credential URL. Matches are synthetic redaction/rejection test
  fixtures. Repository `private/` contents were neither enumerated nor read.

## Packaging and installed-wheel checks

Offline wheel and sdist builds succeeded for WALoader and `waloader-sdk`:

```text
waloader-0.1.0-py3-none-any.whl
waloader-0.1.0.tar.gz
waloader_sdk-0.1.0-py3-none-any.whl
waloader_sdk-0.1.0.tar.gz
```

The main wheel and sdist contain migration 008, archive import, migration,
factory-reset modules, and the embedded SDK wheel/source. Both wheels import
from a clean temporary Python 3.12 environment. A wheel-only WALoader target,
using the existing offline runtime dependencies, migrated a new database
through all eight scripts with no pending migration.

The isolated `uv build` attempt could not fetch its build-system requirement
because network access is denied. The equivalent PEP 517 no-isolation build
used the already cached setuptools backend and completed without network.

## Unavailable external evidence

1. Rendered G002 browser testing was attempted at the user-authorized
   `http://127.0.0.1:8512`. Streamlit could not bind the loopback socket in
   this sandbox (`PermissionError`), and the in-app browser independently
   rejected the local URL under its current site permission. No alternate
   browser route was used. Run the rendered desktop/mobile/accessibility smoke
   on an unrestricted host; the complete Streamlit AppTest suite is green.
2. Run the native commands in `docs/release-checklist.md` on Windows 11 and Red
   Hat. Adapter and startup contracts are green here, but native hardware was
   unavailable.
3. Run the optional real-uv preparation gate against the corporate package
   index when that external source is available.

These are severity-3 evidence follow-ups, not known severity-1/2 product
defects.
