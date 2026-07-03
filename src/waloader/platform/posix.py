"""POSIX process-group behavior shared by macOS and Linux."""

from __future__ import annotations

import os
import signal
from pathlib import Path

import psutil

from waloader.platform.base import PlatformAdapter


class PosixPlatformAdapter(PlatformAdapter):
    name = "posix"

    def spawn_kwargs(self) -> dict[str, object]:
        return {"start_new_session": True}

    def virtualenv_python(self, environment_dir: Path) -> Path:
        return environment_dir / "bin" / "python"

    def graceful_stop(self, process: psutil.Process) -> None:
        try:
            process_group = os.getpgid(process.pid)
            os.killpg(process_group, signal.SIGTERM)
        except (ProcessLookupError, psutil.NoSuchProcess):
            return
