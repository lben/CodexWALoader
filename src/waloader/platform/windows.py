"""Windows process-group behavior without importing Windows-only modules."""

from __future__ import annotations

import signal
import subprocess

import psutil

from waloader.platform.base import PlatformAdapter


class WindowsPlatformAdapter(PlatformAdapter):
    name = "windows"

    def spawn_kwargs(self) -> dict[str, object]:
        creation_flag = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
        return {"creationflags": creation_flag}

    def graceful_stop(self, process: psutil.Process) -> None:
        try:
            ctrl_break = int(getattr(signal, "CTRL_BREAK_EVENT", 1))
            process.send_signal(ctrl_break)
        except (AttributeError, OSError, psutil.NoSuchProcess):
            try:
                process.terminate()
            except psutil.NoSuchProcess:
                return
