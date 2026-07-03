# WALoader SDK

`waloader-sdk` is a separately built wheel installed into each child
application virtual environment through uv. The shared uv cache avoids repeated
downloads while each app retains an explicit compatible SDK version.

Build the SDK wheel before the main WALoader release. The main wheel carries
the standalone wheel plus its buildable SDK project as installation data, so
controller-side deployments work from a fresh installed environment rather
than relying on the repository or `PYTHONPATH`. An operator may override the
artifact project with `WALOADER_SDK_PROJECT_DIR` for release engineering.

Child applications may import `waloader_sdk`; they must not import the internal
`waloader` package. The SDK wheel is tested to contain no platform internals.

## Compatibility

The initial public contract is:

```python
from waloader_sdk import SDK_VERSION

assert SDK_VERSION == "0.1"
```

Deployment records the SDK version in the app-version manifest and fails before
launch when a requested contract is unsupported.

## Runtime context

WALoader writes a mode-`0600` context file where supported and passes only its
path as `WALOADER_CONTEXT_FILE`. The SDK validates the exact fields, positive
app/version IDs, and entrypoint containment beneath the source directory.

The context is produced by WALoader. Child code should not edit it or construct
its own.

## Authentication

WALoader launches `waloader_sdk.auth.run_gated_app` before the uploaded
entrypoint. `require_login(app_slug=...)` remains available as a compatibility
and view helper, but it is not the enforcement mechanism.

```python
from waloader_sdk.auth import require_login

user = require_login()
```

`change_password(current_password, new_password)` changes the signed-in child
user's Argon2 password and advances their authentication version, revoking
other child sessions. `logout()` clears the current child session and reruns
the mandatory gate. Failed child logins are throttled using the immutable
launcher context.

## Dataset Concepts

`waloader_sdk.datasets.load_dataset(concept)` scopes the query to the
launcher's app ID and returns an empty DataFrame when the concept has no current
upload. `show_no_data_message()` renders the standard italic empty state.

```python
from waloader_sdk.datasets import load_dataset, show_no_data_message

positions = load_dataset("positions")
if positions.empty:
    show_no_data_message()
```

See `examples/dataset-waloader-bundle.md` for a complete uploadable child app.
