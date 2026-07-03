from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

import psutil
import pytest

from waloader.platform import (
    InstanceLock,
    LockUnavailable,
    PosixPlatformAdapter,
    ProcessIdentity,
    WindowsPlatformAdapter,
    current_platform,
)


def test_adapter_contracts() -> None:
    posix = PosixPlatformAdapter()
    windows_adapter = WindowsPlatformAdapter()
    assert posix.spawn_kwargs() == {"start_new_session": True}
    windows = windows_adapter.spawn_kwargs()
    assert isinstance(windows["creationflags"], int)
    assert windows["creationflags"] != 0
    assert posix.virtualenv_python(Path("venv")) == Path("venv/bin/python")
    assert windows_adapter.virtualenv_python(Path("venv")) == Path(
        "venv/Scripts/python.exe"
    )
    assert current_platform().name == ("windows" if os.name == "nt" else "posix")


def test_instance_lock_rejects_second_owner(tmp_path: Path) -> None:
    first = InstanceLock(tmp_path / "controller.lock")
    second = InstanceLock(tmp_path / "controller.lock")
    first.acquire()
    try:
        with pytest.raises(LockUnavailable):
            second.acquire()
    finally:
        first.release()
    second.acquire()
    second.release()


def test_resolve_executable_and_atomic_replace(tmp_path: Path) -> None:
    adapter = current_platform()
    assert adapter.resolve_executable(sys.executable).is_file()
    source = tmp_path / "source"
    destination = tmp_path / "nested" / "destination"
    source.write_text("new", encoding="utf-8")
    adapter.atomic_replace(source, destination)
    assert destination.read_text(encoding="utf-8") == "new"
    assert not source.exists()


def test_port_probe_detects_occupied_port() -> None:
    adapter = current_platform()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        assert not adapter.is_port_available("127.0.0.1", port)


def test_process_identity_for_current_process() -> None:
    identity = ProcessIdentity.capture(os.getpid())
    assert identity.pid == os.getpid()
    assert identity.matches_live_process()


def test_process_identity_retries_transient_inspection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = ProcessIdentity(
        pid=123,
        create_time=10.0,
        executable=sys.executable,
        command_fingerprint="expected",
    )
    transient = ProcessIdentity(
        pid=123,
        create_time=10.0,
        executable=sys.executable,
        command_fingerprint="transient",
    )
    captures = iter((transient, expected))

    def capture(_cls: type[ProcessIdentity], pid: int) -> ProcessIdentity:
        assert pid == expected.pid
        return next(captures)

    monkeypatch.setattr(ProcessIdentity, "capture", classmethod(capture))
    assert expected.matches_live_process(retry_delay=0)


def test_native_adapter_launch_and_verified_termination(tmp_path: Path) -> None:
    adapter = current_platform()
    process = adapter.launch(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=tmp_path,
        env=dict(os.environ),
    )
    try:
        identity = ProcessIdentity.capture_stable(process.pid)
        assert identity.matches_live_process()
        adapter.terminate_owned(identity, timeout=2)
        assert process.poll() is not None
    finally:
        if process.poll() is None:
            psutil.Process(process.pid).kill()
