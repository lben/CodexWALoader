"""Generate the platform-owned child launcher and immutable runtime context."""

from __future__ import annotations

import json
import os
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path


class AuthGateError(ValueError):
    """Raised when a launcher cannot safely identify its child entrypoint."""


@dataclass(frozen=True, slots=True)
class GateLaunch:
    command: tuple[str, ...]
    environment: dict[str, str]
    wrapper_path: Path
    context_path: Path


def create_gate_launch(
    *,
    runtime_dir: Path,
    python_binary: str,
    app_id: int,
    app_slug: str,
    version: int,
    source_dir: Path,
    entrypoint: Path,
    database_path: Path,
    authentication_required: bool,
    host: str,
    port: int,
    login_attempts: int = 5,
    login_window_minutes: int = 15,
    base_url_path: str = "",
    parent_environment: dict[str, str] | None = None,
) -> GateLaunch:
    """Write a fixed launcher that always runs before trusted child code."""
    resolved_source = source_dir.resolve(strict=False)
    resolved_entrypoint = entrypoint.resolve(strict=False)
    try:
        resolved_entrypoint.relative_to(resolved_source)
    except ValueError as exc:
        raise AuthGateError("entrypoint is outside the child source directory") from exc
    if resolved_entrypoint.suffix.casefold() != ".py":
        raise AuthGateError("entrypoint must be a Python file")
    if app_id <= 0 or version <= 0:
        raise AuthGateError("app_id and version must be positive")
    if login_attempts <= 0 or login_window_minutes <= 0:
        raise AuthGateError("login throttle settings must be positive")

    runtime_dir.mkdir(parents=True, exist_ok=True)
    wrapper_path = runtime_dir / "waloader_gate.py"
    context_path = runtime_dir / "context.json"
    wrapper_path.write_text(
        "from waloader_sdk.auth import run_gated_app\n\nrun_gated_app()\n",
        encoding="utf-8",
    )
    context = {
        "app_id": app_id,
        "app_slug": app_slug,
        "version": version,
        "source_dir": str(resolved_source),
        "entrypoint": str(resolved_entrypoint),
        "database_path": str(database_path),
        "authentication_required": authentication_required,
        "login_attempts": login_attempts,
        "login_window_minutes": login_window_minutes,
    }
    context_path.write_text(
        json.dumps(context, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    with suppress(OSError):
        context_path.chmod(0o600)

    command = [
        python_binary,
        "-m",
        "streamlit",
        "run",
        str(wrapper_path),
        "--server.address",
        host,
        "--server.port",
        str(port),
        "--server.headless",
        "true",
    ]
    normalized_base = base_url_path.strip("/")
    if normalized_base:
        command.extend(["--server.baseUrlPath", normalized_base])
    environment = dict(os.environ if parent_environment is None else parent_environment)
    environment["WALOADER_CONTEXT_FILE"] = str(context_path)
    return GateLaunch(
        command=tuple(command),
        environment=environment,
        wrapper_path=wrapper_path,
        context_path=context_path,
    )
