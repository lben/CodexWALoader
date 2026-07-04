# Release validation

Run from a clean checkout with Python 3.12 and uv:

```powershell
uv sync --locked --group dev
uv run ruff format --check .
uv run ruff check .
uv run mypy src sdk/src
uv run pytest
uv build sdk --wheel --out-dir sdk/dist
uv build
```

The commands are identical on Linux/bash and macOS. The default suite gates
corporate binaries and network-dependent integration while retaining local
fakes. Build the SDK wheel before WALoader so the WALoader wheel embeds that
standalone child artifact plus its buildable SDK source fallback. Run the real
candidate preparation when the configured package source is available:

```powershell
$env:WALOADER_INTEGRATION_UV = (Get-Command uv).Source
uv run pytest tests/integration/test_real_uv_candidate.py
```

```bash
WALOADER_INTEGRATION_UV="$(command -v uv)" \
  uv run pytest tests/integration/test_real_uv_candidate.py
```

Release evidence must also include:

1. wheel and sdist build for WALoader and `waloader-sdk`;
2. both wheels imported from a fresh temporary environment;
3. empty-database migration with no pending scripts;
4. bundle conformance suite;
5. deployment success/failure/rollback suite;
6. format-v1 and format-v2 archive compatibility;
7. full, platform, definition-only, and with-data recovery drills;
8. whole-installation and selected-app cross-root migration, including
   ID/owner/path remapping and final-verification rollback;
9. factory-reset success, protected-backup recovery, authorization, backup,
   process, and switch-failure drills;
10. local Streamlit startup and rendered desktop/mobile admin recovery flows;
11. example/config/docs/CLI consistency and secret/private-access scan; and
12. native checks on every available host.

The release is not green unless `migration app export --help` documents both
`--app` and `--app-id`, restore/migration plans expose included categories,
target paths, ID remapping, dependency incompatibilities, and replacements,
and `admin factory-reset --help` exposes plan/apply without a password option.

## Native smoke commands

Windows PowerShell:

```powershell
uv sync --locked --group dev
uv run pytest tests/test_platform.py tests/test_paths.py tests/test_startup.py
uv run pytest tests/test_scoped_backups.py tests/test_migrations.py `
  tests/test_factory_reset.py
uv run waloader config validate --config config/waloader.toml
uv run waloader db migrate --config config/waloader.toml
uv run waloader startup generate --target windows `
  --config config/waloader.toml
uv run waloader serve --config config/waloader.toml
```

Red Hat/Linux bash:

```bash
uv sync --locked --group dev
uv run pytest tests/test_platform.py tests/test_paths.py tests/test_startup.py
uv run pytest tests/test_scoped_backups.py tests/test_migrations.py \
  tests/test_factory_reset.py
uv run waloader config validate --config config/waloader.toml
uv run waloader db migrate --config config/waloader.toml
uv run waloader startup generate --target systemd \
  --config config/waloader.toml
uv run waloader serve --config config/waloader.toml
```

macOS uses the Linux commands with `--target launchd`. Do not claim native
Windows or Red Hat execution based only on adapter tests; record those exact
commands as outstanding host evidence when the hardware is unavailable.
