"""Process, socket, and local HTTP health checks."""

from __future__ import annotations

import socket
import urllib.error
import urllib.request
from dataclasses import dataclass

from waloader.services.processes import ProcessManager


@dataclass(frozen=True, slots=True)
class HealthResult:
    healthy: bool
    process_alive: bool
    port_open: bool
    http_healthy: bool
    reason: str


class HealthService:
    def __init__(self, processes: ProcessManager) -> None:
        self.processes = processes

    def check(
        self,
        app_id: int,
        *,
        host: str,
        port: int,
        base_url_path: str = "",
        timeout: float = 5.0,
    ) -> HealthResult:
        process = self.processes.get(app_id)
        process_alive = process is not None and process.identity.matches_live_process()
        if not process_alive:
            return HealthResult(False, False, False, False, "process is not alive")
        port_open = _port_open(host, port, timeout)
        if not port_open:
            return HealthResult(False, True, False, False, "port is not accepting")
        path = base_url_path.strip("/")
        prefix = f"/{path}" if path else ""
        url = f"http://{host}:{port}{prefix}/_stcore/health"
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                http_healthy = 200 <= response.status < 300
        except (OSError, urllib.error.URLError):
            http_healthy = False
        if not http_healthy:
            return HealthResult(False, True, True, False, "HTTP health check failed")
        return HealthResult(True, True, True, True, "")


def _port_open(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
