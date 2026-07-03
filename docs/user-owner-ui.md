# User and app-owner interface

WALoader's Streamlit interface is a thin client over the same authorization
and operation services used by its tests and command-line tools. It does not
duplicate deployment, dataset, authentication, or lifecycle rules.

## Start and sign in

Create the first administrator before starting a fresh installation:

### Windows PowerShell

```powershell
uv run waloader admin bootstrap --username admin --email admin@example.test `
  --config config/waloader.toml
uv run waloader serve --config config/waloader.toml
```

### Linux/bash and macOS

```bash
uv run waloader admin bootstrap --username admin --email admin@example.test \
  --config config/waloader.toml
uv run waloader serve --config config/waloader.toml
```

The bootstrap command prompts twice without echoing the password. Use
`--password-stdin` only with a protected input source.

With Caddy disabled, the UI listens on `caddy.public_host` and
`ports.waloader_port`. With Caddy enabled, it listens on loopback beneath
`/waloader`; Caddy supplies the public route. Set `app.public_base_url` to the
externally visible URL when corporate infrastructure terminates HTTPS.
Production HTTP remains usable but the signed-in interface displays a warning.

Sessions expire according to `security.session_hours`. Signing out revokes the
current session. Changing a platform password revokes existing sessions and
requires a new sign-in. Authentication failures deliberately do not reveal
whether an account exists.

## Dashboard and app creation

App owners see only their own active and retained deleted applications.
Administrators can see all applications. Each card displays name, non-color
status text, description, a link when running, and a configuration action.

The create form accepts:

- app name, description, and mandatory child-authentication choice;
- a live deterministic slug preview and availability result;
- optional initial Dataset Concept names, one per line;
- one Markdown bundle;
- the project attachments declared by that bundle, uploaded separately.

WALoader validates and reconstructs the bundle, prepares an isolated immutable
version, tests it, launches it through the mandatory gate, checks health, and
only then promotes it. A failed create keeps its app record so the owner can
correct the input and use **Retry failed create**. Updates use the same form and
transactional rollback path.

Only approved employees should upload projects: child projects are trusted
code, not sandboxed code.

## App configuration

The configuration screen provides:

- visible state, version, port, authentication mode, and routed URL;
- stop, resume, and restart operations;
- child authentication changes while the app is stopped;
- update and failed-update retry;
- immutable version history and redacted runtime diagnostics;
- soft deletion with explicit confirmation and retained restore in stopped
  state.

Deployment and lifecycle mutations are queued for the single controller. If
`waloader serve` is not running, the UI reports that requirement without
starting a scheduler inside Streamlit.

Errors use a shared presentation with a safe, copyable diagnostic. Secrets,
credential-bearing URLs, and sensitive environment values are redacted.

## Dataset Concepts

Concept names are app-scoped lowercase identifiers. Owners can add and delete
concepts, upload `.csv`, `.parquet`, `.xlsx`, and `.xls` data, and select the
stored Excel sheet. Replacements remain immutable.

When a replacement adds, removes, or changes columns or changes the Excel
sheet, WALoader displays a copyable schema diff. Check the confirmation box and
submit the same upload again to accept that change. Deletion also requires an
explicit confirmation. Child apps continue to see the previous complete
version until a replacement commits.

## Child-app users

For each owned app, an owner can create, edit, deactivate/reactivate, and
retention-delete child users; reset passwords; store observations; and add,
download, or confirmed-delete evidence attachments. Password reset revokes
other child sessions. The platform's authorization services enforce app scope
even if a user attempts to bypass the interface.

## UI validation

`tests/test_ui_app.py` uses Streamlit's application-test runtime for login and
authorization, dashboard and empty states, create/update/retry, slug preview,
Dataset Concepts and schema confirmation, child users and attachments,
lifecycle, transport warnings, errors, and password changes. Rendered browser
and responsive/accessibility smoke verification is part of the final release
gate.
