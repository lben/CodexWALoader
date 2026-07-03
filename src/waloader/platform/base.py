"""Shared process, lock, executable, and socket contracts."""

from __future__ import annotations

import hashlib
import os
import shutil
import socket
import subprocess
import time
from abc import ABC, abstractmethod
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import psutil
from filelock import FileLock, Timeout


class LockUnavailable(RuntimeError):
    """Raised when another controller owns the instance lock."""


class ProcessOwnershipError(RuntimeError):
    """Raised when a PID no longer identifies WALoader's recorded process."""


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    pid: int
    create_time: float
    executable: str
    command_fingerprint: str

    @staticmethod
    def fingerprint(command: list[str]) -> str:
        payload = "\0".join(command).encode("utf-8", errors="surrogateescape")
        return hashlib.sha256(payload).hexdigest()

    @classmethod
    def capture(cls, pid: int) -> ProcessIdentity:
        try:
            process = psutil.Process(pid)
            command = process.cmdline()
            executable = process.exe()
            create_time = process.create_time()
        except (psutil.Error, OSError) as exc:
            raise ProcessOwnershipError(f"cannot inspect process {pid}: {exc}") from exc
        return cls(
            pid=pid,
            create_time=create_time,
            executable=executable,
            command_fingerprint=cls.fingerprint(command),
        )

    @classmethod
    def capture_stable(
        cls,
        pid: int,
        *,
        timeout: float = 1.0,
        settle_delay: float = 0.05,
        stable_for: float = 0.1,
        poll_interval: float = 0.02,
    ) -> ProcessIdentity:
        """Capture after launch-time wrapper/re-exec identity changes settle."""
        time.sleep(settle_delay)
        deadline = time.monotonic() + timeout
        current = cls.capture(pid)
        stable_since = time.monotonic()
        while time.monotonic() < deadline:
            time.sleep(poll_interval)
            observed = cls.capture(pid)
            if observed != current:
                current = observed
                stable_since = time.monotonic()
            elif time.monotonic() - stable_since >= stable_for:
                return current
        raise ProcessOwnershipError(
            f"process {pid} identity did not stabilize within {timeout:g} seconds"
        )

    def matches_live_process(
        self,
        *,
        attempts: int = 3,
        retry_delay: float = 0.01,
    ) -> bool:
        """Verify the complete identity, tolerating brief inspection races."""
        for attempt in range(attempts):
            try:
                actual = self.capture(self.pid)
            except ProcessOwnershipError:
                actual = None
            if actual is not None and (
                abs(actual.create_time - self.create_time) < 0.001
                and os.path.normcase(actual.executable)
                == os.path.normcase(self.executable)
                and actual.command_fingerprint == self.command_fingerprint
            ):
                return True
            if attempt + 1 < attempts:
                time.sleep(retry_delay)
        return False


class InstanceLock:
    """Small cross-platform nonblocking lock wrapper."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = FileLock(path)
        self._held = False

    def acquire(self, *, timeout: float = 0) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._lock.acquire(timeout=timeout)
        except Timeout as exc:
            raise LockUnavailable(
                f"instance lock is already held: {self.path}"
            ) from exc
        self._held = True

    def release(self) -> None:
        if self._held:
            self._lock.release()
            self._held = False

    def __enter__(self) -> InstanceLock:
        self.acquire()
        return self

    def __exit__(self, *_args: object) -> None:
        self.release()


class PlatformAdapter(ABC):
    """OS boundary used by controller and process services."""

    name: str

    def resolve_executable(self, configured: str) -> Path:
        result = shutil.which(configured)
        if result is None:
            path = Path(configured).expanduser()
            if not path.is_file():
                raise FileNotFoundError(f"executable not found: {configured}")
            result = str(path)
        return Path(result)

    @abstractmethod
    def spawn_kwargs(self) -> dict[str, object]:
        """Return subprocess options that create an owned process group."""

    @abstractmethod
    def graceful_stop(self, process: psutil.Process) -> None:
        """Request graceful process-tree termination."""

    @abstractmethod
    def virtualenv_python(self, environment_dir: Path) -> Path:
        """Return the platform-specific Python path inside a virtual environment."""

    def force_stop(self, process: psutil.Process) -> None:
        """Force an owned process tree to exit."""
        children = process.children(recursive=True)
        for child in reversed(children):
            with suppress(psutil.NoSuchProcess):
                child.kill()
        with suppress(psutil.NoSuchProcess):
            process.kill()

    def terminate_owned(
        self,
        identity: ProcessIdentity,
        *,
        timeout: float,
    ) -> None:
        """Stop only a process whose full persisted identity still matches."""
        if not identity.matches_live_process():
            raise ProcessOwnershipError(
                f"process identity no longer matches PID {identity.pid}"
            )
        process = psutil.Process(identity.pid)
        self.graceful_stop(process)
        try:
            process.wait(timeout=timeout)
        except psutil.TimeoutExpired as exc:
            if not identity.matches_live_process():
                raise ProcessOwnershipError(
                    f"process identity changed while stopping PID {identity.pid}"
                ) from exc
            self.force_stop(process)
            process.wait(timeout=timeout)

    @staticmethod
    def is_port_available(host: str, port: int) -> bool:
        """Probe availability by binding, without claiming a reservation."""
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
            except OSError:
                return False
        return True

    @staticmethod
    def atomic_replace(source: Path, destination: Path) -> None:
        """Replace a file atomically on one filesystem."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.replace(destination)

    def launch(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        stdout: int | BinaryIO | None = subprocess.DEVNULL,
        stderr: int | BinaryIO | None = subprocess.DEVNULL,
    ) -> subprocess.Popen[bytes]:
        """Launch an argument-vector command without a shell."""
        options = self.spawn_kwargs()
        creation_value = options.get("creationflags", 0)
        creationflags = creation_value if isinstance(creation_value, int) else 0
        start_new_session = bool(options.get("start_new_session", False))
        return subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            shell=False,
            text=False,
            creationflags=creationflags,
            start_new_session=start_new_session,
        )
