"""Database-backed child port reservations with real socket probes."""

from __future__ import annotations

import sqlite3

from waloader.config import PortsConfig
from waloader.db import Database
from waloader.platform import PlatformAdapter


class PortAllocationError(RuntimeError):
    """Raised when no safe child port can be reserved."""


class PortAllocator:
    def __init__(
        self,
        database: Database,
        config: PortsConfig,
        platform: PlatformAdapter,
        *,
        bind_host: str = "127.0.0.1",
    ) -> None:
        self.database = database
        self.config = config
        self.platform = platform
        self.bind_host = bind_host

    def reserve(self, app_id: int) -> int:
        """Reuse an available stable port or atomically select a new one."""
        with self.database.transaction(immediate=True) as connection:
            port = self.reserve_in_transaction(connection, app_id)
            Database.touch_state(connection)
            return port

    def reserve_in_transaction(
        self,
        connection: sqlite3.Connection,
        app_id: int,
    ) -> int:
        """Reserve a port while a larger caller-owned transaction is active."""
        app = connection.execute(
            "SELECT allocated_port FROM apps WHERE id = ? AND deleted_at IS NULL",
            (app_id,),
        ).fetchone()
        if app is None:
            raise PortAllocationError("app does not exist")
        existing = app["allocated_port"]
        if existing is not None and self.platform.is_port_available(
            self.bind_host,
            int(existing),
        ):
            self._upsert(connection, app_id, int(existing))
            self._set_port(connection, app_id, int(existing))
            return int(existing)

        reserved = {
            int(row["port"])
            for row in connection.execute("SELECT port, app_id FROM port_reservations")
            if int(row["app_id"]) != app_id
        }
        for port in range(
            self.config.child_app_start,
            self.config.child_app_end + 1,
        ):
            if port in reserved or not self.platform.is_port_available(
                self.bind_host,
                port,
            ):
                continue
            connection.execute(
                "DELETE FROM port_reservations WHERE app_id = ?",
                (app_id,),
            )
            try:
                self._upsert(connection, app_id, port)
            except sqlite3.IntegrityError as exc:
                if "port_reservations.port" in str(exc):
                    continue
                raise
            self._set_port(connection, app_id, port)
            return port
        raise PortAllocationError("no available child app port")

    def release(self, app_id: int) -> None:
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                "DELETE FROM port_reservations WHERE app_id = ?",
                (app_id,),
            )
            connection.execute(
                "UPDATE apps SET allocated_port = NULL WHERE id = ?",
                (app_id,),
            )
            connection.execute(
                "UPDATE runtime_processes SET port = NULL WHERE app_id = ?",
                (app_id,),
            )
            Database.touch_state(connection)

    @staticmethod
    def _upsert(
        connection: sqlite3.Connection,
        app_id: int,
        port: int,
    ) -> None:
        connection.execute(
            """
            INSERT INTO port_reservations(port, app_id)
            VALUES (?, ?)
            ON CONFLICT(app_id) DO UPDATE SET port = excluded.port
            """,
            (port, app_id),
        )

    @staticmethod
    def _set_port(
        connection: sqlite3.Connection,
        app_id: int,
        port: int,
    ) -> None:
        connection.execute(
            """
            UPDATE apps
            SET allocated_port = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (port, app_id),
        )
        connection.execute(
            "UPDATE runtime_processes SET port = ? WHERE app_id = ?",
            (port, app_id),
        )
