# Release evidence — 2026-07-03

Status: all in-repository release gates are green. A broad rendered browser
pass found two UI compatibility/accessibility defects that were fixed. The
clean post-fix desktop/mobile browser, accessibility, and console rerun passed.

## Host and static/full suite

```text
Host: macOS 26.5.1 (Darwin 25.5.0, arm64)
Python: 3.12.2
uv: 0.11.26
Caddy: /opt/homebrew/bin/caddy

ruff format --check .       passed
ruff check .                passed
mypy src sdk/src            passed (strict)
pytest safe suite           204 passed, 1 integration skip, 1 socket deselected
coverage                    85.51% (threshold 85%)
uv lock --check             passed
```

The one deselected test binds a local listening socket, which this Codex
sandbox denies. It passed in the earlier native Stage 4 host run. The native
POSIX process launch/identity/group/verified-termination test passed in the
final suite. POSIX and Windows adapter contracts, paths, virtual-environment
executable layout, startup generation, and process ownership remain in the
default suite.

## Packaging and fresh install

The SDK was built before WALoader. Both projects produced wheel and sdist
artifacts without network access:

```text
waloader-0.1.0-py3-none-any.whl
waloader-0.1.0.tar.gz
waloader_sdk-0.1.0-py3-none-any.whl
waloader_sdk-0.1.0.tar.gz
```

The final wheels were reinstalled into the clean release environment. Imports
resolved from its `site-packages`, not the checkout, and reported WALoader
`0.1.0` and SDK contract `0.1`. The main wheel installed the standalone SDK
wheel and buildable SDK source under its environment prefix. A new
installed-wheel database applied migrations `001_initial.sql` through
`007_runtime_command_deployments.sql`; the second status check had no pending
migration.

## Functional drills

- The final bundle/dependency/preparation/deployment/recovery/controller
  selection passed all 61 tests.
- Bundle conformance, rejection, attachment mapping, and both checked-in
  examples passed.
- Deployment success, mandatory direct-listener gate, preparation failure,
  unhealthy-update rollback, rollback failure, Caddy reload failure, and
  command-crash idempotent promotion recovery passed.
- The controller is now the only online writer of observed child-process
  state. UI/CLI requests are authorized, bounded, staged, queued, and
  controller-executed. Claimed commands are requeued after controller loss,
  long handlers renew the short lease, and filesystem lifecycle switches
  recover after interruption.
- The temporary recovery drill restored users, ownership, app/version state,
  datasets, attachments, desired state, and hashes into a different root.
  Injected mid-restore failure restored the prior installation.
- Native Caddy generation and `caddy validate` passed.
- Periodic controller HTTP health persists check time and consecutive
  failures, honors interval/threshold, and drives crash transitions.
- Stale process identities are cleared without targeting unrelated processes,
  enabling safe optional post-reboot auto-resume.

The real uv candidate was attempted offline. It reached package installation
and stopped because this host's offline cache lacks installable pytest and
registry dependency distributions. The default deterministic candidate and
deployment suites pass, both SDK artifacts build, and validated embedded/
prebuilt SDK-wheel reuse is covered. This remains an optional external-index
gate.

## Rendered browser evidence

The in-app browser exercised the production-mode local fixture:

- generic invalid-login error, successful admin login, HTTP transport warning,
  empty and populated dashboards;
- create-app missing-bundle validation;
- rendered app configuration/lifecycle tabs;
- Dataset Concept creation plus missing-file validation;
- app-user creation and rendered management controls;
- administration overview, stopped-controller warning, platform-user controls,
  and validation error;
- desktop rendering and a 390×844 mobile viewport with the overlay sidebar
  collapsed, no horizontal overflow, wrapped warning, and a usable app card;
- accessibility smoke for document language/title, duplicate IDs, image alt
  text, interactive labels, heading order, and horizontal overflow.

That pass found skipped heading levels and Streamlit's expired
`use_container_width` API. Both were fixed, protected by AppTest assertions,
and the full 10-test Streamlit suite passed. After a clean restart, the final
browser pass verified:

- successful login and dashboard H1/H2 hierarchy;
- administration overview plus Platform users, Configuration, Apps & health,
  and Backups tab rendering, with admin section headings at H2;
- desktop and 390×844 mobile layout without horizontal overflow;
- document language/title, interactive labels, image alternatives, unique IDs,
  and contiguous heading levels; and
- no browser-console errors/warnings and no Streamlit width-API deprecation
  output.

## Consistency and security review

- Every example TOML setting appears in the configuration reference and the
  checked-in example equals defaults.
- Required docs, CLI groups, operations, and example bundles have executable
  consistency tests.
- Explicit source/docs/config scans found no private key or common committed
  credential form. Password literals in tests are synthetic fixtures.
- URL credentials, query secrets, and assignment-style secret values are
  redacted in commands, logs, UI diagnostics, and notification failures.
- Repository `private/` contents were neither enumerated nor read.
- Caddy host/config syntax and public URL credentials/query/fragment are
  rejected before command generation.
- Online runtime writes are controller-owned. Platform signal/process-group,
  executable, socket, atomic-file, and virtualenv-layout behavior is isolated
  behind adapters; startup target selection is the remaining intentional
  host selector.
- Health/notification/retention overrides refresh in the supervisor loop;
  Caddy listener/host changes remain explicitly restart-required.

## Outstanding external evidence

1. Run the native commands in `docs/release-checklist.md` on Windows 11 and Red
   Hat. The adapter tests and CI matrix are present; native hardware was
   unavailable here. This is severity-3 host evidence, not a known defect.
2. Run the gated real uv candidate test against the corporate/package index
   when that external source is available.
