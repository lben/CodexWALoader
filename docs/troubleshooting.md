# Troubleshooting

Start with nonsecret status:

```powershell
uv run waloader config show --config config/waloader.toml
uv run waloader db status --config config/waloader.toml
uv run waloader controller status --config config/waloader.toml
uv run waloader app list --config config/waloader.toml
```

The bash/macOS commands are identical. The Administration diagnostics download
adds database integrity, migrations, free space, app-state counts, Caddy, and
maintenance state without passwords, tokens, or private-file contents.

## WALoader does not start

- Run `config validate` and correct the exact unknown/invalid setting.
- Confirm Python is 3.12 and `uv` resolves on `PATH`.
- If another instance owns the controller lock/lease, inspect
  `controller status`; do not delete locks while that process is alive.
- Check whether `ports.waloader_port` is already occupied. WALoader never kills
  an unrelated process to reclaim a port.
- If Caddy is enabled, run `caddy validate`. Disable it only through validated
  configuration and restart; do not expose an authenticated child app through
  an unguarded listener.

## Deployment or update fails

- Copy the redacted diagnostic from the UI and inspect the version/deployment
  status and runtime log.
- Run `uv preflight` with the same config to test Python, uv, corporate index,
  certificate, and protected uv-config references.
- Correct bundle paths, hashes, dependency policy, uploaded tests, or health
  behavior, then use the displayed retry action.
- A preparation failure does not stop the current version. A post-switch
  failure restarts the previous immutable version. `rollback_failed` means the
  old version also could not become healthy and needs operator attention.

## App will not resume or is unhealthy

```powershell
uv run waloader app status APP_SLUG --config config/waloader.toml
uv run waloader app health APP_SLUG --as-admin ADMIN `
  --config config/waloader.toml
uv run waloader app logs APP_SLUG --as-admin ADMIN `
  --config config/waloader.toml
```

Check the persisted process/port/HTTP components separately. A stale or reused
PID is cleared and marked failed without killing it. Consecutive HTTP failures
must reach `health.failure_threshold`; a single transient failure remains
visible but does not immediately fail the app.

## Caddy route fails

- `caddy status`, `generate`, and `validate` show managed state and config.
- Confirm WALoader uses `/waloader` and children use `/apps/<slug>`.
- Behind external TLS, set `app.public_base_url` to the external HTTPS base;
  WALoader does not issue certificates.
- When Caddy is enabled, child listeners bind to loopback. Do not publish those
  ports as a fallback.

## Backup or restore fails

- Verify the selected backup first. Corrupt, incomplete, symlinked, checksum-
  mismatched, or newer-schema backups are rejected.
- Restore requires `waloader serve` to be stopped and all child apps to have
  no verified live process.
- Satisfy every opaque external prerequisite from the plan and ensure at least
  twice the backup size is free for stage plus rollback.
- A restore failure automatically switches prior items back; retain the
  mandatory pre-restore safety backup.

## Migration fails

- Confirm the archive directory was copied recursively into the target
  `backups` directory and was not renamed or edited.
- Use `migration installation verify|plan` only for a full migration archive,
  and `migration app verify|plan` only for an app migration archive.
- A whole-installation target may have its temporary bootstrap administrator,
  but no child apps. App migration needs every mapped target owner to exist.
- Resolve every slug/name/owner conflict explicitly and repeat the same maps
  on `import`.
- `no available child app port` means the configured target range is occupied
  or reserved; WALoader does not reuse a source port.
- If `--prepare` reports uv/index/certificate failure, provision the opaque
  private prerequisite on the target and retry. The failed import leaves no
  partial app, environment, or port reservation.
- A `dependency-policy` plan conflict names the source app/version and target
  rule. Approve the dependency or align target policy; do not bypass the plan.
- `final import file verification failed` means a published immutable file no
  longer matches the verified archive. The transaction removes the imported
  rows, files, and ports; preserve the archive and inspect storage before
  retrying.
- `duplicate-import` is intentional idempotency protection. Export a new
  archive rather than editing an existing manifest.

## Factory reset does not proceed

- `plan is stale` means state changed after planning. Review a new plan and use
  its new token; tokens are one-time and expire after ten minutes.
- Confirmation is exact and case-sensitive: `RESET WALOADER`.
- Offline CLI apply requires `waloader serve` to be stopped. The Administration
  web workflow queues controlled supervisor shutdown instead.
- A stale child PID/identity is never killed. Run reconciliation, inspect the
  process, and create a new plan.
- Backup creation or verification failure leaves the existing database/files
  in place. Correct disk-space/path/archive issues and create a new plan.
- A switch failure restores prior items and leaves the protected reset backup.
  Do not delete `.factory-reset-switch.json` manually; the next WALoader CLI/UI
  startup uses it to finish deterministic recovery.
- After success, login is intentionally unavailable until
  `waloader admin bootstrap` creates the new first administrator. Recovery
  metadata and the protected backup remain available afterward.

## Corporate or host restrictions

WALoader cannot grant firewall access, install corporate certificates, enable
systemd lingering, create Windows policies, or issue TLS certificates. Use the
foreground command when startup integration is unavailable and give host
administrators the generated, inspectable startup definition and exact port/
URL requirements.
