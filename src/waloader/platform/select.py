"""Select an adapter without importing incompatible OS facilities."""

from __future__ import annotations

import os

from waloader.platform.base import PlatformAdapter
from waloader.platform.posix import PosixPlatformAdapter
from waloader.platform.windows import WindowsPlatformAdapter


def current_platform() -> PlatformAdapter:
    """Return the adapter for the current Python runtime."""
    if os.name == "nt":
        return WindowsPlatformAdapter()
    return PosixPlatformAdapter()
