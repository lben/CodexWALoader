from __future__ import annotations

from types import SimpleNamespace

import pytest

from waloader.services.health import HealthService


class Response:
    status = 200

    def __enter__(self) -> Response:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class Identity:
    def __init__(self, alive: bool) -> None:
        self.alive = alive

    def matches_live_process(self) -> bool:
        return self.alive


class Processes:
    def __init__(self, alive: bool) -> None:
        self.alive = alive

    def get(self, app_id: int) -> object | None:
        del app_id
        return SimpleNamespace(identity=Identity(self.alive)) if self.alive else None


def test_dead_process_short_circuits() -> None:
    result = HealthService(Processes(False)).check(  # type: ignore[arg-type]
        1,
        host="127.0.0.1",
        port=1,
    )
    assert not result.healthy
    assert result.reason == "process is not alive"


def test_port_and_http_health(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("waloader.services.health._port_open", lambda *_args: True)
    monkeypatch.setattr(
        "waloader.services.health.urllib.request.urlopen",
        lambda *_args, **_kwargs: Response(),
    )
    result = HealthService(Processes(True)).check(  # type: ignore[arg-type]
        1,
        host="127.0.0.1",
        port=8601,
        base_url_path="apps/sample",
    )
    assert result.healthy


def test_closed_port_and_failed_http(monkeypatch: pytest.MonkeyPatch) -> None:
    service = HealthService(Processes(True))  # type: ignore[arg-type]
    monkeypatch.setattr("waloader.services.health._port_open", lambda *_args: False)
    closed = service.check(1, host="127.0.0.1", port=8601)
    assert closed.reason == "port is not accepting"

    monkeypatch.setattr("waloader.services.health._port_open", lambda *_args: True)

    def fail(*_args: object, **_kwargs: object) -> object:
        raise OSError("offline")

    monkeypatch.setattr("waloader.services.health.urllib.request.urlopen", fail)
    unhealthy = service.check(1, host="127.0.0.1", port=8601)
    assert unhealthy.reason == "HTTP health check failed"
