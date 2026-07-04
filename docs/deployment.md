# Deployment and rollback

Creation, retry, update, and update retry use one service and state machine.
Uploaded code is trusted, but no candidate disturbs a running version until all
static validation, dependency installation, and uploaded tests have passed.

## Transaction

1. Authenticate and authorize the app owner/admin, transactionally queue the
   request, and stage bounded upload bytes under the owned data directory.
2. Let the single controller parse and validate the bundle, attachments, paths,
   dependencies, and policy.
3. Create an immutable version and runtime build copy.
4. Create/sync its virtual environment, install the standalone SDK, and run
   uploaded tests.
5. Reserve a new port or retain the prior stable port.
6. Generate and validate the mandatory launcher and Caddy configuration.
7. At the switch point, stop the verified old process.
8. Launch the candidate and check PID identity, socket, and Streamlit HTTP
   health using configured retries/timeouts.
9. Reload Caddy only for a new route.
10. Atomically mark the candidate current only after all checks succeed.

The current-version database pointer never references an unverified candidate.
The deployment row is linked to its runtime command. If the controller exits
after promotion but before command completion, the next exclusive controller
returns the committed result instead of creating another version.

## Failure and rollback

Preparation failures leave a running version untouched. After the switch point,
WALoader stops a failed candidate and rebuilds the previous launcher from its
immutable manifest, existing versioned environment, stable port, and mandatory
authentication setting.

The prior version remains current throughout. If restart and health succeed,
the app returns to `running`, while the candidate/deployment records remain
`deployment_failed` with redacted diagnostics. If rollback cannot become
healthy, state becomes `rollback_failed`; WALoader never reports success.

Caddy validation/reload failure is also a deployment failure. It cannot promote
a version or silently expose a route that weakens authentication.

## Imported versions

Portable archives deliberately omit virtual environments and source-host
ports. Migration import reserves target ports through the same allocator used
by deployment. With `migration ... import --prepare`, WALoader reconstructs
the current environment, installs the packaged SDK, and runs child tests before
committing the import. A preparation failure rolls back the imported files,
IDs, relationships, and reservation.

Preparation does not modify immutable imported sources. WALoader performs a
final source/file hash, ownership, foreign-key, and runtime-state verification
after preparation and before commit; failure rolls back the entire import.

Without `--prepare`, versions are marked `preparation_required` and remain
stopped. They must be redeployed before resume; WALoader never falls back to a
source-host environment or `PYTHONPATH`. Private uv/index/certificate
configuration is an external target prerequisite and is not copied.

## Diagnostics

Deployment records distinguish preparation, deployment, and rollback outcomes.
Commands and errors are bounded and redact URL credentials and common secret
query values. App runtime output is written under:

```text
data/logs/apps/<slug>/<version>/runtime.log
```
