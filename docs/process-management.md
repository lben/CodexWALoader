# Process management and controller

`waloader serve` will be the production entry point after deployment
orchestration is connected. The runtime design already separates Streamlit UI
reruns from one controller:

- a cross-platform file lock prevents two local controllers;
- a renewable SQLite lease detects stale ownership;
- UI/CLI enqueue idempotent commands;
- only the controller claims commands and writes observed runtime state;
- desired state remains separate from observed process state.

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
uv run waloader app stop APP_SLUG
uv run waloader app reconcile
uv run waloader controller status
uv run waloader controller run-once
```

### Linux/bash and macOS

The commands are identical.

## Startup and reboot

Foreground operation is always supported and requires no elevated privileges.
An application cannot guarantee its own reboot startup; production continuity
requires cooperation from the host:

- Linux: user-level systemd when allowed;
- Windows: Task Scheduler or user startup;
- macOS development: launchd.

WALoader generates optional definitions in Stage 10. Without one, restart
WALoader manually after reboot. Startup reconciliation validates all stored
identities and never trusts backed-up or stale PIDs.
