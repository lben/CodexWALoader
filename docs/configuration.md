# Configuration reference

WALoader loads configuration in this order:

1. safe built-in defaults;
2. the selected TOML file;
3. documented `WALOADER_` environment variables;
4. allowlisted database-managed runtime overrides.

Unknown sections and settings are errors. A missing explicitly selected file
is an error; an absent default `config/waloader.toml` uses defaults. The local
configuration file is ignored by Git.

All settings are nonsecret unless noted. Paths to protected credential files
are safe to commit only as machine-neutral placeholders—never commit a real
user-specific path when it reveals sensitive infrastructure. WALoader stores
such paths opaquely and does not read their contents.

## Validation and display

### Windows PowerShell

```powershell
uv run waloader config validate --config config/waloader.toml
uv run waloader config show --config config/waloader.toml
uv run waloader db migrate --config config/waloader.toml
uv run waloader db status --config config/waloader.toml
```

### Linux/bash and macOS

```bash
uv run waloader config validate --config config/waloader.toml
uv run waloader config show --config config/waloader.toml
uv run waloader db migrate --config config/waloader.toml
uv run waloader db status --config config/waloader.toml
```

`config show` displays effective values and derived paths. It never reads
protected referenced files.

## Database-managed overrides

Administrators can change only the following allowlisted settings from the
Administration page or local CLI:

```text
caddy.enabled
caddy.public_host
health.interval_seconds
health.timeout_seconds
health.failure_threshold
notifications.enabled
notifications.cooldown_minutes
retention.backup_days
retention.log_days
retention.deleted_app_days
```

The database layer has the highest precedence and every write is validated
through the complete configuration loader before it is committed. Use:

```powershell
uv run waloader settings list --as-admin admin --config config/waloader.toml
uv run waloader settings set retention.log_days 90 --as-admin admin `
  --config config/waloader.toml
uv run waloader settings clear retention.log_days --confirm --as-admin admin `
  --config config/waloader.toml
```

Linux/bash and macOS use the same commands without PowerShell line
continuations. `settings set` accepts a JSON value. Local management commands
rely on the host account and data-directory permissions, require an active
administrator username for authorization/audit attribution, and never accept
or print password hashes.

Changing `caddy.enabled` or `caddy.public_host` requires restarting
`waloader serve`, because listener addresses and Streamlit base paths are
process-start settings. The UI marks these overrides as restart-required.

## Application and paths

| Setting | Default | Allowed / effect | Missing or wrong | Restart |
| --- | --- | --- | --- | --- |
| `app.mode` | `development` | `development` enables developer diagnostics; `production` enables production presentation and warnings. | Missing uses default; any other value is rejected. | Yes |
| `app.public_base_url` | empty | Empty derives local URLs; otherwise an HTTP(S) externally visible base URL, including externally terminated HTTPS. Paths are allowed; credentials, query, and fragment are not. | Invalid/credential-bearing URL rejected before routing. | Yes |
| `paths.data_dir` | `data` | Any nonempty portable path. Roots all mutable state. | Missing uses default; empty rejected. | Yes |

Derived paths are not independent settings:

```text
database_path      = <data_dir>/waloader.db
apps_dir           = <data_dir>/apps
logs_dir           = <data_dir>/logs
backups_dir        = <data_dir>/backups
uploads_dir        = <data_dir>/uploads
tmp_dir            = <data_dir>/tmp
uv_cache_dir       = <data_dir>/uv-cache
caddy_config_path  = <data_dir>/caddy/Caddyfile
caddy_logs_dir     = <data_dir>/logs/caddy
attachments_dir    = <data_dir>/attachments
deleted_apps_dir   = <data_dir>/deleted-apps
```

WALoader rejects symlinked owned-directory components. Paths containing spaces
and non-ASCII characters are supported.

## Executables and uv

| Setting | Default | Allowed / effect | Missing or wrong | Secret / commit |
| --- | --- | --- | --- | --- |
| `executables.python_binary` | `python` | PATH name or executable path used for child environments. | Deployment/preflight reports not found. | Not secret; portable names safe. |
| `executables.uv_binary` | `uv` | PATH name or executable path. | Dependency operations report not found. | Not secret; portable names safe. |
| `executables.caddy_binary` | `caddy` | PATH name or executable path. Used only when Caddy enabled. | Caddy operations fail clearly; direct fallback is conditional. | Not secret; portable names safe. |
| `uv.config_file` | empty | Opaque uv-native configuration path. WALoader passes it as `UV_CONFIG_FILE`. | Empty omits it; wrong path is reported by uv. | Contents may be secret; never inspect/commit them. |
| `uv.cache_dir` | derived | Nonempty path passed as `UV_CACHE_DIR`. | Missing derives; wrong/unwritable path fails preflight. | Not secret. |
| `uv.system_certs` | `true` | Boolean passed as `UV_SYSTEM_CERTS`. | Invalid boolean rejected. | Not secret. |
| `uv.ssl_cert_file` | empty | Opaque path passed as `SSL_CERT_FILE`. | Empty omits it; wrong path fails uv TLS. | Certificate may be internal; do not copy contents. |
| `uv.ssl_cert_dir` | empty | Opaque path passed as `SSL_CERT_DIR`. | Empty omits it; wrong path fails uv TLS. | May identify internal infrastructure. |
| `uv.allow_insecure_hosts` | `[]` | Explicit host list; empty is safest. | Non-string arrays rejected. | Not usually secret; commit only approved placeholders. |
| `uv.preflight_packages` | `["pandas"]` | Normal index package names used for dry-run preflight. | Invalid array rejected; empty disables package probe. | Not secret. |

Environment equivalents:

```text
WALOADER_PYTHON_BINARY
WALOADER_UV_BINARY
WALOADER_CADDY_BINARY
WALOADER_UV_CONFIG_FILE
WALOADER_UV_CACHE_DIR
WALOADER_UV_SYSTEM_CERTS
```

## Ports and Caddy

| Setting | Default | Allowed / effect | Failure behavior | Dynamic |
| --- | --- | --- | --- | --- |
| `ports.waloader_port` | `8501` | Integer 1–65535 outside child range. | Invalid/collision rejected. | No |
| `ports.child_app_start` | `8601` | First child port. | Invalid or reversed range rejected. | No |
| `ports.child_app_end` | `8999` | Last child port. | Invalid or reversed range rejected. | No |
| `ports.caddy_public_port` | `8080` | Unprivileged public Caddy port. | Invalid rejected; bind errors reported. | No |
| `caddy.enabled` | `false` | Enables generated Caddy routing. | Missing binary/config error cannot weaken authentication. | Yes |
| `caddy.public_host` | `localhost` | `localhost`, IPv4, or DNS host used for listeners and generated routes. | Empty, invalid IPv4, scheme/path, whitespace, or Caddy syntax rejected. | Yes |

Environment equivalents are `WALOADER_CADDY_ENABLED` and
`WALOADER_CADDY_PUBLIC_HOST`.

## Uploads and dependency policy

| Setting | Default | Allowed / effect | Failure behavior |
| --- | --- | --- | --- |
| `uploads.max_markdown_bundle_mb` | `10` | Positive integer MiB limit. | Oversized uploads rejected before parsing. |
| `uploads.max_bundle_text_files` | `500` | Positive reconstructed text-file count. | Excess files rejected before reconstruction. |
| `uploads.max_bundle_text_file_mb` | `2` | Positive per-text-file MiB limit. | Oversized file block rejected. |
| `uploads.max_bundle_text_total_mb` | `25` | Positive aggregate text MiB limit. | Oversized reconstructed project rejected. |
| `uploads.max_bundle_attachments` | `50` | Positive declared attachment count. | Excess declarations rejected. |
| `uploads.max_bundle_attachment_mb` | `100` | Positive per-attachment MiB limit. | Oversized asset rejected before storage. |
| `uploads.max_bundle_attachment_total_mb` | `500` | Positive aggregate attachment MiB limit. | Oversized attachment set rejected. |
| `uploads.max_dataset_file_mb` | `250` | Positive integer MiB limit. | Oversized datasets rejected before storage. |
| `uploads.allowed_dataset_extensions` | CSV, XLSX, XLS, Parquet | Subset of `.csv`, `.xlsx`, `.xls`, `.parquet`. | Unknown extensions/settings rejected. |
| `uploads.default_excel_sheet_name` | `Sheet1` | Nonempty default UI value. | Empty rejected. |
| `archives.max_archive_mb` | `10240` | Positive maximum verified archive payload size in MiB. | Oversized archives are rejected before import. |
| `archives.max_files` | `100000` | Positive maximum declared regular-file count. | Excess files are rejected during creation or verification. |
| `archives.max_record_rows` | `1000000` | Positive maximum canonical logical-record count. | Excess selective records are rejected before import. |
| `dependencies_policy.allow_app_dependencies` | `true` | Allows normal approved-index dependencies. | `false` rejects non-base app dependencies. |
| `dependencies_policy.allow_direct_url_dependencies` | `false` | Allows or rejects direct URLs. | Disallowed forms fail before uv. |
| `dependencies_policy.allow_vcs_dependencies` | `false` | Allows or rejects VCS dependencies. | Disallowed forms fail before uv. |
| `dependencies_policy.allow_path_dependencies` | `false` | Allows or rejects local paths. | Disallowed forms fail before uv. |
| `dependencies_policy.require_admin_approval_for_new_dependencies` | `false` | When true, new names remain pending until approved. | Deployment waits with a clear policy result. |

## Health, retention, notifications, and runtime

| Setting | Default | Allowed / effect | Failure behavior | Dynamic |
| --- | --- | --- | --- | --- |
| `health.interval_seconds` | `30.0` | Positive controller HTTP-health check interval, persisted per app. | Invalid rejected. | Yes |
| `health.timeout_seconds` | `5.0` | Positive socket/HTTP timeout. | Invalid rejected. | Yes |
| `health.failure_threshold` | `3` | Positive consecutive failures before failed. | Invalid rejected. | Yes |
| `health.production_grace_seconds` | `120` | Nonnegative post-start grace before crash mail. | Invalid rejected. | No |
| `retention.backup_days` | `183` | Positive valid-backup retention. | Invalid rejected; newest valid backup is always kept. | Yes |
| `retention.factory_reset_backup_days` | `183` | Minimum protection assigned to future verified factory-reset safety backups. | Invalid rejected; existing protection dates are never shortened. | Yes |
| `retention.log_days` | `183` | Positive log retention. | Invalid rejected. | Yes |
| `retention.deleted_app_days` | `183` | Positive soft-delete retention. | Invalid rejected. | Yes |
| `retention.backup_interval_hours` | `24` | Positive schedule interval. | Invalid rejected. | No |
| `notifications.enabled` | `false` | Enables configured adapter. | Disabled is a no-op; bad adapter reports configuration failure. | Yes |
| `notifications.sender_email` | empty | Sender passed to adapter. | Required when enabled by applicable adapter. | No |
| `notifications.cooldown_minutes` | `60` | Positive dedupe cooldown. | Invalid rejected. | Yes |
| `notifications.adapter` | `null` | `null` or `corporate`. The latter uses the injected `send_mail(subject, sender, recipients, html_body)` adapter. | Unknown adapter and enabled corporate delivery without a sender fail validation; missing runtime wiring records a failed delivery. | No |
| `runtime.stop_timeout_seconds` | `10.0` | Grace before verified force-stop. | Invalid rejected. | No |
| `runtime.command_poll_seconds` | `1.0` | Controller command polling interval. | Invalid rejected. | No |
| `runtime.command_timeout_seconds` | `3600.0` | Maximum UI/CLI wait for a queued controller operation, including deployment preparation. | Invalid rejected; a caller timeout does not cancel controller cleanup. | No |
| `runtime.controller_lease_seconds` | `30` | Positive stale-controller lease. | Invalid rejected. | No |
| `runtime.auto_resume_after_restart` | `false` | If true, reconciler may resume desired-running apps after checks. | Invalid boolean rejected. | No |

`WALOADER_FACTORY_RESET_BACKUP_DAYS` is the environment equivalent of
`retention.factory_reset_backup_days`. Factory-reset archive protection is
independent of ordinary backup retention.

## Security

| Setting | Default | Allowed / effect | Failure behavior |
| --- | --- | --- | --- |
| `security.session_hours` | `12` | Positive session lifetime. | Invalid rejected. |
| `security.login_attempts` | `5` | Positive attempts per throttle window. | Invalid rejected. |
| `security.login_window_minutes` | `15` | Positive throttle window. | Invalid rejected. |

No password, token, private key, or package-index credential belongs in this
file. Use the owning corporate tool’s protected configuration and reference it
opaquely.
