# WALoader

WALoader is an internal Streamlit application platform for deploying and
operating trusted, employee-authored Streamlit projects from deterministic
Markdown bundles.

The project targets Python 3.12 on Windows 11, macOS, and unprivileged
Linux/Red Hat systems. It does not require containers, root access, systemd, or
cron.

> WALoader validates uploaded projects but does not sandbox them. Only approved
> employees should be allowed to upload trusted code and dependencies.

## Current status

Implementation is proceeding through the internal stages in
[`goals/G001-complete-waloader.md`](goals/G001-complete-waloader.md). See
[`PROGRESS.md`](PROGRESS.md) for the current checkpoint.

## Prerequisites

- Python 3.12
- [uv](https://docs.astral.sh/uv/) available on `PATH`
- Caddy only when clean reverse-proxy URLs are desired

Private uv configuration may be referenced by path, but WALoader and its coding
agents must never inspect or print that file.

## Setup

### Windows PowerShell

```powershell
uv sync --group dev
Copy-Item config/waloader.example.toml config/waloader.toml
uv run waloader version
uv run waloader config validate --config config/waloader.toml
uv run waloader serve --config config/waloader.toml
uv run pytest
```

### Linux/bash

```bash
uv sync --group dev
cp config/waloader.example.toml config/waloader.toml
uv run waloader version
uv run waloader config validate --config config/waloader.toml
uv run waloader serve --config config/waloader.toml
uv run pytest
```

### macOS

Use the Linux/bash commands above. Homebrew is not required when Python 3.12
and uv are already available.

## Developer checks

```powershell
uv run ruff format --check .
uv run ruff check .
uv run mypy src
uv run pytest
```

Equivalent bash commands are identical.

## Minimal CLI

```text
waloader version
waloader serve [--config PATH]
waloader config validate [--config PATH]
waloader config show [--config PATH]
waloader db migrate [--config PATH]
waloader db status [--config PATH]
waloader admin bootstrap --username NAME --email ADDRESS [--password-stdin]
waloader admin user list|create|update|activate|deactivate|reset-password
waloader settings list|set|clear
waloader uv preflight [--config PATH]
waloader app list
waloader app status APP_SLUG
waloader app stop APP_SLUG
waloader app reconcile
waloader controller status
waloader controller run-once
waloader caddy generate|validate|start|status|reload|stop
waloader backup create|list|verify
waloader restore plan|verify|apply
waloader cleanup run
waloader startup generate [--target current|all|systemd|windows|launchd]
```

The first account is created with `waloader admin bootstrap`. See
[`docs/user-owner-ui.md`](docs/user-owner-ui.md) for login, deployment,
Dataset Concept, app-user, and lifecycle workflows.
Administrators should also read
[`docs/admin-operations.md`](docs/admin-operations.md) and
[`docs/process-management.md`](docs/process-management.md).

## Trust, HTTP, and production

Authenticated production use should prefer HTTPS terminated by corporate
infrastructure or an externally configured Caddy installation. Explicit
intranet HTTP remains supported because operators may not control certificates;
WALoader will display a warning rather than pretending transport is secure.

See `AGENTS.md` for durable engineering rules and the active goal for the
complete product contract.
