"""Windows process-group behavior without importing Windows-only modules."""

from __future__ import annotations

import signal
import subprocess
from pathlib import Path

import psutil

from waloader.platform.base import PlatformAdapter


class WindowsPlatformAdapter(PlatformAdapter):
    name = "windows"

    def spawn_kwargs(self) -> dict[str, object]:
        creation_flag = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
        return {"creationflags": creation_flag}

    def virtualenv_python(self, environment_dir: Path) -> Path:
        return environment_dir / "Scripts" / "python.exe"

    def graceful_stop(self, process: psutil.Process) -> None:
        try:
            ctrl_break = int(getattr(signal, "CTRL_BREAK_EVENT", 1))
            process.send_signal(ctrl_break)
        except (AttributeError, OSError, psutil.NoSuchProcess):
            try:
                process.terminate()
            except psutil.NoSuchProcess:
                return
