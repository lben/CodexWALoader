# Architecture

WALoader is one Python 3.12 application with a separately packaged child SDK.
It needs only a writable data directory and user-level processes. SQLite is the
durable source of truth; no container, root service, Redis, Celery, cron, or
global Python installation is required.

```text
Browser
  │
  ├── /waloader ──> optional Caddy ──> WALoader Streamlit UI
  │                                      │
  │                                      ├── authorized services
  │                                      └── SQLite + immutable files
  │
  └── /apps/<slug> ─> optional Caddy ─> mandatory SDK gate ─> child app
                                            │
                                            └── app-scoped SDK context

Foreground supervisor
  ├── one controller lock + renewable SQLite lease
  ├── process reconciliation and persisted HTTP health thresholds
  ├── command queue, crash notification, and scheduled maintenance
  ├── WALoader Streamlit child process
  └── Caddy only when configured and owned by WALoader
```

## Package boundaries

- `waloader.domain` contains portable states and records without UI or OS
  imports.
- `waloader.config` loads strict TOML, environment, and validated database
  overrides.
- `waloader.db` owns migrations, connections, transactions, repositories, and
  the portable maintenance lock.
- `waloader.services` owns authorization and every product operation.
- `waloader.platform` isolates process-group, signal, executable, lock, socket,
  virtual-environment executable layout, and atomic-file behavior behind POSIX
  and Windows adapters.
- `waloader.runtime` owns the single controller and foreground supervisor.
- `waloader.ui` is a thin Streamlit presentation over services.
- `waloader.cli` calls the same services for local operator workflows.
- `waloader_sdk` is the only supported interface imported by child apps.

## Storage layout

All mutable paths derive from `paths.data_dir`. SQLite stores identities,
ownership, desired/observed state, immutable-version metadata, commands,
leases, settings, audits, and backup metadata. Files store original bundles,
immutable sources/manifests, version environments, datasets, evidence
attachments, logs, backups, and retained deleted-app archives.

Database pointers to immutable files change inside explicit transactions.
Version promotion, dataset replacement, backup publication, and restore
switching validate staged state before atomic same-filesystem renames.

The archive service is also the portable migration engine. A typed scope and
purpose distinguish manual backup from installation/app migration without
creating a second format. Full import checkpoints SQLite before switching its
main file; selective import remaps IDs and paths inside one database
transaction while staged files remain rollback-capable. Both clear runtime
identity, and migration asks the normal port allocator and uv preparation
adapters for target-specific state. Before commit, imports independently
re-hash published archive files and verify foreign keys, ownership, remapped
record files, and stopped runtime state; a final-verification failure follows
the same database/filesystem rollback path as an earlier switch failure.

Factory reset uses another thin client over shared services, not a shell
deletion routine. A reauthenticated one-time plan is bound to state generation.
The offline service publishes a protected full archive, stages a newly migrated
database plus empty mutable directories, and switches them with same-filesystem
renames. A root-level journal records `switching` versus `committed`; startup
recovers an interrupted switch before opening SQLite. Backups, static
configuration, the installed application, and uv cache are outside the reset
item set.

## Runtime ownership

`waloader serve` is the normal entry point. The controller holds both a file
lock and database lease, reconciles full process identities rather than PIDs,
checks live apps at the configured interval, persists consecutive failures,
and marks failure only at the threshold. UI and CLI runtime mutations cross a
transactional command queue; the controller alone executes them and writes
observed process state. Interrupted claimed commands return to pending when the
next exclusive controller starts. Desired state is independent from observed
state. Automatic reboot resume is opt-in; the safe default leaves
restored/rebooted apps stopped for inspection.

Each child version has its own environment and a built/installed SDK wheel.
The WALoader release embeds the standalone SDK artifact and its source project,
so an installed wheel does not depend on the source checkout. The shared uv
cache saves downloads but is not an import mechanism. Caddy and child processes
are stopped only after their recorded PID, creation time, executable, and
command fingerprint still match.

## Security boundary

Child code and build dependencies are trusted employee code and can access
everything available to the host user. Virtual environments isolate package
versions, not files, processes, networks, or credentials. Bundle, path,
dependency, size, authorization, and mandatory-gate validation prevents
accidental cross-project damage; it is not a malicious-code sandbox.

WALoader never opens configured private credential references. Authenticated
HTTP is supported with an explicit warning because TLS may be externally
controlled. See [`security-boundary.md`](security-boundary.md) for the complete
model.
