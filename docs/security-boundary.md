# Security and trust boundary

## Trusted-code model

WALoader accepts child applications, tests, and dependencies only from approved
employees. They are trusted code. Path, size, dependency, and format validation
protects against mistakes and accidental cross-project damage; it is not a
sandbox against a malicious uploader or dependency.

Per-app virtual environments isolate Python dependency versions. They do not
isolate files, processes, networks, credentials, or operating-system access.
Operators must not describe WALoader as a hostile-code execution service.

## Protected files and credentials

- Never place passwords, tokens, private keys, or authenticated package URLs in
  repository configuration.
- A corporate uv configuration or certificate path is stored opaquely and
  passed to uv. WALoader does not open or back it up.
- The repository-local `private/` directory is outside all application,
  backup, logging, parsing, and cleanup operations.
- macOS `/private/tmp` is an operating-system temporary directory and is not the
  repository's protected `private/` area.
- Errors and command displays redact credentials before presentation.

## Platform authentication

WALoader passwords use Argon2. Plaintext passwords are accepted only in memory
during a login/password operation and are never logged or stored. Session
tokens are random, returned once, and stored only as SHA-256 hashes. Sessions
expire, can be revoked, and all active sessions are revoked after password
change.

Login failures use a generic message. Missing and inactive accounts perform
password-hash work to reduce account-existence timing differences. Repeated
failures are throttled within the configured window. Authorization is checked
inside services, so hiding a button is never the security boundary.

The first administrator is created with:

```powershell
uv run waloader admin bootstrap `
  --username admin `
  --email admin@example.test
```

```bash
uv run waloader admin bootstrap \
  --username admin \
  --email admin@example.test
```

The interactive prompt is preferred. `--password-stdin` exists for controlled
automation so a password need not appear in process arguments or shell history.
A second bootstrap is rejected once an administrator exists.

## Mandatory child-app gate

Authentication for a child app is not voluntary:

1. WALoader writes an immutable runtime context for one app/version.
2. WALoader launches a fixed SDK wrapper as the Streamlit entrypoint—not the
   uploaded entrypoint.
3. The wrapper renders the app-scoped login gate when authentication is enabled.
4. Only after successful authentication does it execute the trusted child
   entrypoint.
5. The child listener remains on loopback behind Caddy when routed, so another
   public port does not bypass the wrapper.

The runtime context fixes the app ID; users cannot supply another app ID to an
SDK authentication call. The gate enforces configured throttling and rechecks
active/deleted/authentication-version state on each run. When Caddy is disabled,
the direct child listener still runs the fixed wrapper, so authentication does
not depend on cooperative uploaded code. Since uploaded code is trusted, this
gate prevents configuration and accidental-code bypass. It is not a sandbox
boundary against a malicious application deliberately starting another
listener.

Changing an app's authentication requirement is allowed only while the app is
not running or deploying. Its next launch receives the new immutable context;
there is no interval in which a previously launched unguarded listener is
silently reclassified as authenticated.

## HTTP and HTTPS

WALoader supports externally terminated HTTPS but does not generate
certificates or assume authority over corporate infrastructure. Authenticated
intranet HTTP is allowed when explicitly configured and displays a visible
warning. Operators should use corporate HTTPS when it is available.

## Auditing

Successful and failed security/lifecycle operations record actor, action,
target, outcome, timestamp, and nonsecret structured details. Audit data never
contains passwords, session tokens, uploaded business data, or protected-file
contents.
