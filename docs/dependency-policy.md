# Child dependency and uv policy

Child projects are trusted code, but WALoader rejects dependency forms that can
accidentally escape the approved corporate package source.

## Default policy

```toml
[dependencies_policy]
allow_app_dependencies = true
allow_direct_url_dependencies = false
allow_vcs_dependencies = false
allow_path_dependencies = false
require_admin_approval_for_new_dependencies = false
```

Normal PEP 508 package names and version constraints are allowed. WALoader
inspects project, optional, build-system, and dependency-group requirements;
`tool.uv` sources, indexes, and workspaces; and source entries in `uv.lock`.

Direct URLs, VCS, paths/editables, child-defined indexes, and workspaces are
rejected by default before uv runs. Corporate index selection belongs in the
operator's protected uv configuration, not a child project.

When `require_admin_approval_for_new_dependencies` is enabled, every normalized
dependency name must have an audited administrator approval in WALoader before
candidate creation. Approval never overrides source-form restrictions: an
approved name still cannot use a disallowed URL, VCS, path, index, or workspace.

Package installation and build backends can execute trusted code. A virtual
environment does not sandbox it.

## Preparation order

For every candidate WALoader:

1. validates bundle and dependency policy;
2. preserves immutable source;
3. copies source into a versioned runtime build area;
4. creates a per-version virtual environment with configured Python;
5. uses an uploaded lock or generates one in the runtime build copy;
6. syncs the project using the operator's uv environment;
7. validates and reuses a compatible prebuilt standalone WALoader SDK wheel
   from `sdk/dist` when present, otherwise builds it, then installs it;
8. installs pytest when uploaded tests exist;
9. runs those tests with bounded, redacted diagnostics.

The shared uv cache avoids repeated downloads. No child package is installed
globally.

Operators may build the SDK once before deploying apps:

```powershell
uv build sdk --wheel --out-dir sdk/dist
```

The bash/macOS command is identical. Build the SDK before the main WALoader
wheel. The main artifact embeds both the validated SDK wheel and buildable SDK
project under the installation prefix, so deployments do not depend on a
source checkout. WALoader checks the wheel archive, distribution name, and
public SDK contract before reuse. A corrupt or incompatible prebuilt artifact
fails preparation rather than silently falling back.

## Corporate uv configuration

WALoader passes supported opaque configuration using `UV_CONFIG_FILE`,
`UV_CACHE_DIR`, `UV_SYSTEM_CERTS`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, and
`UV_INSECURE_HOST`.

Preflight uses the same uv binary, Python, and environment:

```powershell
uv run waloader uv preflight --config config/waloader.toml
```

```bash
uv run waloader uv preflight --config config/waloader.toml
```

Commands and diagnostics redact URL credentials and common token/password query
parameters.
