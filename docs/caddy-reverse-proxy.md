# Caddy reverse proxy

Caddy is optional. WALoader generates its configuration from SQLite; operators
do not hand-edit routes during normal use.

Defaults:

```text
http://localhost:8080/waloader
http://localhost:8080/apps/<app_slug>
```

WALoader itself listens on port 8501. Child apps receive stable allocated ports
from 8601–8999 and bind to loopback when proxied. Generated `handle` routes do
not strip the Streamlit base path and support Streamlit's HTTP/WebSocket
traffic through Caddy's `reverse_proxy`.

## Commands

### Windows PowerShell

```powershell
uv run waloader caddy generate
uv run waloader caddy validate
uv run waloader caddy start
uv run waloader caddy status
uv run waloader caddy reload
uv run waloader caddy stop
```

### Linux/bash and macOS

The commands are identical.

The Caddy executable is resolved from `executables.caddy_binary`; root access
and port 80 are not assumed.

## Process safety

WALoader stores Caddy's PID, creation time, executable, and command fingerprint.
It stops only a matching live process. Missing/corrupt/stale process metadata
reports Caddy stopped and never targets an arbitrary PID.

## HTTP and external TLS

WALoader emits an HTTP Caddy address by default. Corporate infrastructure may
terminate HTTPS in front of Caddy by setting the public base URL accordingly.
WALoader does not issue certificates. Authenticated intranet HTTP remains
available with a visible warning.

A Caddy validation/reload failure cannot promote a new deployment. Direct-port
fallback is allowed only when it preserves the same authentication gate.
