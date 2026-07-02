# Configuration

WALoader reads TOML configuration without executing it. Configuration
precedence begins with built-in defaults, then a TOML file, then documented
`WALOADER_` environment variables. Later stages add explicitly documented
database-managed runtime settings.

The local default path is `config/waloader.toml`. That file is ignored by Git.
Use `--config` to select another path. A missing explicitly requested file is
an error; an absent default file uses safe defaults.

## Initial settings

| Setting | Environment | Default | Allowed values | Restart | Secret |
| --- | --- | --- | --- | --- | --- |
| `app.mode` | `WALOADER_MODE` | `development` | `development`, `production` | Yes | No |
| `paths.data_dir` | `WALOADER_DATA_DIR` | `data` | Nonempty filesystem path | Yes | No |

`paths.data_dir` is the root from which the database, apps, logs, backups,
uploads, temporary files, uv cache, and generated Caddy paths will be derived.
Those derivations are implemented in Stage 1.

## Validation

### Windows PowerShell

```powershell
uv run waloader config validate --config config/waloader.toml
uv run waloader config show --config config/waloader.toml
```

### Linux/bash and macOS

```bash
uv run waloader config validate --config config/waloader.toml
uv run waloader config show --config config/waloader.toml
```

`config show` is designed to be safe for diagnostics. As secret-bearing
settings are added, it will redact them.

## Protected private references

WALoader may store an opaque path to a corporate uv configuration or similar
credential file and pass that path to its owning executable. WALoader and its
agents must not open, copy, log, back up, or display the contents of protected
credential paths.
