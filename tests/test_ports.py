from __future__ import annotations

from pathlib import Path

import psutil
import pytest

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.platform import PlatformAdapter
from waloader.services.ports import PortAllocationError, PortAllocator


class PortPlatform(PlatformAdapter):
    name = "fake"

    def __init__(self, unavailable: set[int] | None = None) -> None:
        self.unavailable = unavailable or set()

    def spawn_kwargs(self) -> dict[str, object]:
        return {}

    def graceful_stop(self, process: psutil.Process) -> None:
        del process

    def virtualenv_python(self, environment_dir: Path) -> Path:
        return environment_dir / "bin" / "python"

    def is_port_available(self, host: str, port: int) -> bool:
        del host
        return port not in self.unavailable


def _apps(tmp_path: Path) -> tuple[Database, object, object]:
    database = Database(tmp_path / "waloader.db")
    database.migrate()
    owner = UserRepository(database).create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    first = AppRepository(database).create(
        owner_id=owner.id,
        name="First",
        slug="first",
    )
    second = AppRepository(database).create(
        owner_id=owner.id,
        name="Second",
        slug="second",
    )
    return database, first, second


def test_reservations_are_unique_stable_and_reassign_when_occupied(
    tmp_path: Path,
) -> None:
    database, first, second = _apps(tmp_path)
    config = load_config(environ={}).ports
    platform = PortPlatform({config.child_app_start})
    allocator = PortAllocator(database, config, platform)
    first_port = allocator.reserve(first.id)  # type: ignore[attr-defined]
    assert first_port == config.child_app_start + 1
    assert allocator.reserve(first.id) == first_port  # type: ignore[attr-defined]
    second_port = allocator.reserve(second.id)  # type: ignore[attr-defined]
    assert second_port == config.child_app_start + 2
    platform.unavailable.add(first_port)
    replacement = allocator.reserve(first.id)  # type: ignore[attr-defined]
    assert replacement == config.child_app_start + 3
    allocator.release(second.id)  # type: ignore[attr-defined]
    with database.connect() as connection:
        released = connection.execute(
            "SELECT allocated_port FROM apps WHERE id = ?",
            (second.id,),  # type: ignore[attr-defined]
        ).fetchone()[0]
    assert released is None


def test_no_available_port(tmp_path: Path) -> None:
    database, first, _second = _apps(tmp_path)
    config = load_config(environ={}).ports
    unavailable = set(range(config.child_app_start, config.child_app_end + 1))
    with pytest.raises(PortAllocationError, match="no available"):
        PortAllocator(database, config, PortPlatform(unavailable)).reserve(
            first.id  # type: ignore[attr-defined]
        )


def test_missing_app_cannot_reserve(tmp_path: Path) -> None:
    database, _first, _second = _apps(tmp_path)
    with pytest.raises(PortAllocationError, match="does not exist"):
        PortAllocator(
            database,
            load_config(environ={}).ports,
            PortPlatform(),
        ).reserve(999)


def test_caller_owned_reservation_rolls_back_with_outer_transaction(
    tmp_path: Path,
) -> None:
    database, first, _second = _apps(tmp_path)
    allocator = PortAllocator(
        database,
        load_config(environ={}).ports,
        PortPlatform(),
    )
    with (
        pytest.raises(RuntimeError, match="rollback"),
        database.transaction(immediate=True) as connection,
    ):
        allocator.reserve_in_transaction(
            connection,
            first.id,  # type: ignore[attr-defined]
        )
        raise RuntimeError("rollback")
    with database.connect() as connection:
        assert (
            connection.execute(
                "SELECT allocated_port FROM apps WHERE id = ?",
                (first.id,),  # type: ignore[attr-defined]
            ).fetchone()[0]
            is None
        )
        assert (
            connection.execute("SELECT COUNT(*) FROM port_reservations").fetchone()[0]
            == 0
        )
