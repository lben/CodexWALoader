"""Locate the standalone SDK project in source and installed distributions."""

from __future__ import annotations

import os
import sys
from pathlib import Path


class SDKArtifactError(RuntimeError):
    """Raised when WALoader cannot locate its child-app SDK project."""


def resolve_sdk_project_dir() -> Path:
    """Return an SDK project containing source and, when built, a wheel."""
    configured = os.environ.get("WALOADER_SDK_PROJECT_DIR")
    candidates = [
        Path(configured).expanduser() if configured else None,
        Path(__file__).resolve().parents[2] / "sdk",
        Path(sys.prefix) / "waloader-sdk",
    ]
    for candidate in candidates:
        if candidate is not None and (candidate / "pyproject.toml").is_file():
            return candidate.resolve()
    raise SDKArtifactError(
        "WALoader SDK project is unavailable; reinstall the WALoader release "
        "artifact or set WALOADER_SDK_PROJECT_DIR"
    )
