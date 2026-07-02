"""Runtime-selected operating-system adapters."""

from waloader.platform.base import (
    InstanceLock,
    LockUnavailable,
    PlatformAdapter,
    ProcessIdentity,
    ProcessOwnershipError,
)
from waloader.platform.posix import PosixPlatformAdapter
from waloader.platform.select import current_platform
from waloader.platform.windows import WindowsPlatformAdapter

__all__ = [
    "InstanceLock",
    "LockUnavailable",
    "PlatformAdapter",
    "PosixPlatformAdapter",
    "ProcessIdentity",
    "ProcessOwnershipError",
    "WindowsPlatformAdapter",
    "current_platform",
]
