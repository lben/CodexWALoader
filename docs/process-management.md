# Process management and controller

`waloader serve` is the foreground production entry point. It acquires the
single-controller lock and database lease, starts the controller, launches and
monitors the WALoader Streamlit process, and starts Caddy when configured and
not already running. On normal exit or Ctrl+C it closes the controller lease
and stops only the Caddy process it started.

The runtime separates Streamlit UI reruns from one controller:

- a cross-platform file lock prevents two local controllers;
- a renewable SQLite lease detects stale ownership;
- UI/CLI enqueue idempotent commands;
- only the controller claims commands and writes observed runtime state;
- desired state remains separate from observed process state.

Deploy, stop, resume, restart, deletion, restore, reconciliation, and manual
maintenance requests are authorized and inserted transactionally. Interactive
callers require a live controller and wait up to
`runtime.command_timeout_seconds`; an interrupted controller requeues its
claimed command when the next exclusive controller starts. The controller
renews its short crash-detection lease while a long command is executing.
Deployment bytes are staged under the owned data directory and removed by the
controller after success or failure. The controller also performs startup
reconciliation, crash classification/notification, heartbeat renewal, and
scheduled maintenance.
Streamlit reruns never create background scheduling threads.

Factory reset uses a separate durable one-time request because the UI process
cannot safely replace the database it is using. After the UI validates
reauthentication, plan token, state generation, and exact confirmation, the
supervisor observes the request, terminates Streamlit, releases the controller
lease, completes the protected backup and reset offline, then exits. On the
next start, any `switching` journal is resolved before SQLite is opened.

## Process identity

WALoader never trusts a PID alone. It records PID, process creation time,
executable, full command fingerprint, app/version, and port. Stop and force-stop
operate only when the live identity still matches. Reconciliation marks a stale
or reused PID failed and never kills the unrelated process.

Child applications run in owned process groups. WALoader requests graceful
termination, waits `runtime.stop_timeout_seconds`, verifies identity again, and
only then force-stops the owned tree.

## Commands

### Windows PowerShell

```powershell
uv run waloader app list
uv run waloader app status APP_SLUG
uv run waloader app stop APP_SLUG --as-admin ADMIN
uv run waloader app start APP_SLUG --as-admin ADMIN
uv run waloader app resume APP_SLUG --as-admin ADMIN
uv run waloader app restart APP_SLUG --as-admin ADMIN
uv run waloader app logs APP_SLUG --as-admin ADMIN
uv run waloader app health APP_SLUG --as-admin ADMIN
uv run waloader app reconcile --as-admin ADMIN
uv run waloader controller status
uv run waloader controller run-once
uv run waloader startup generate --target current
```

### Linux/bash and macOS

The commands are identical.

## Startup and reboot

Foreground operation is always supported and requires no elevated privileges.
An application cannot guarantee its own reboot startup; production continuity
requires cooperation from the host:

- Linux/Red Hat: a user-level systemd service when the host permits it;
- Windows 11: a least-privilege Task Scheduler logon task;
- macOS development/testing: a per-user launchd agent.

Generate definitions without installing them:

```powershell
uv run waloader startup generate --target windows --config config/waloader.toml
schtasks.exe /Create /TN WALoader /XML "data\startup\waloader-task.xml" /F
schtasks.exe /Run /TN WALoader
```

```bash
# Red Hat/Linux
uv run waloader startup generate --target systemd --config config/waloader.toml
mkdir -p ~/.config/systemd/user
cp data/startup/waloader.service ~/.config/systemd/user/waloader.service
systemctl --user daemon-reload
systemctl --user enable --now waloader.service

# macOS development/testing
uv run waloader startup generate --target launchd --config config/waloader.toml
mkdir -p ~/Library/LaunchAgents
cp data/startup/com.waloader.plist ~/Library/LaunchAgents/com.waloader.plist
launchctl bootstrap "gui/$(id -u)" \
  ~/Library/LaunchAgents/com.waloader.plist
```

The generator records the current Python executable, working directory, and
absolute config path. Inspect the generated file before installation and
regenerate it after moving the checkout or virtual environment. It never
installs, enables, or elevates anything.

A user-level systemd service may stop at logout unless the corporate host
permits user lingering; enabling lingering is an administrator-controlled host
policy, not something WALoader attempts. Task Scheduler uses the current
interactive user at logon. Without a permitted startup mechanism, restart
WALoader manually after reboot.

Startup reconciliation validates all stored identities and never trusts
backed-up or stale PIDs.

When `runtime.auto_resume_after_restart = true`, the supervisor first
reconciles and clears stale identities, then attempts only apps whose desired
state is `running` and which have a current immutable version. Failures are
redacted, persisted, and audited without preventing WALoader itself from
starting. The default remains `false` so an operator inspects apps after reboot
or restore.
