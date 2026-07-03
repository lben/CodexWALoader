"""Canonical logical records for selective portable archives."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import cast

from waloader.domain import ArchiveScope, ArchiveSelection

RECORD_FORMAT_VERSION = 1

_PLATFORM_TABLES: dict[str, tuple[str, ...]] = {
    "users": (
        "id",
        "username",
        "email",
        "role",
        "password_hash",
        "active",
        "failed_login_count",
        "failed_login_window_started_at",
        "created_at",
        "updated_at",
    ),
    "settings": ("key", "value_json", "updated_by", "updated_at"),
    "dependency_approvals": ("normalized_name", "approved_by", "approved_at"),
    "audit_events": (
        "id",
        "actor_id",
        "action",
        "target_type",
        "target_id",
        "outcome",
        "details_json",
        "created_at",
    ),
    "maintenance_jobs": (
        "name",
        "last_started_at",
        "last_completed_at",
        "last_status",
        "result_json",
    ),
    "factory_reset_events": (
        "id",
        "backup_name",
        "protected_until",
        "outcome",
        "details_json",
        "created_at",
    ),
}

_APP_TABLES: dict[str, tuple[str, ...]] = {
    "owners": ("id", "username", "email"),
    "apps": (
        "id",
        "owner_id",
        "name",
        "slug",
        "description",
        "authentication_required",
        "current_version",
        "desired_state",
        "observed_state",
        "allocated_port",
        "deleted_at",
        "hard_delete_after",
        "created_at",
        "updated_at",
    ),
    "app_versions": (
        "id",
        "app_id",
        "version_number",
        "status",
        "bundle_sha256",
        "manifest_json",
        "sdk_version",
        "source_relative_path",
        "created_by",
        "created_at",
        "environment_json",
    ),
    "deployments": (
        "id",
        "app_id",
        "version_id",
        "kind",
        "status",
        "error_code",
        "redacted_diagnostics",
        "started_at",
        "completed_at",
        "runtime_command_id",
    ),
    "dataset_concepts": (
        "id",
        "app_id",
        "name",
        "current_version",
        "created_at",
    ),
    "dataset_versions": (
        "id",
        "concept_id",
        "version_number",
        "relative_path",
        "original_name",
        "extension",
        "sheet_name",
        "sha256",
        "size_bytes",
        "schema_json",
        "uploaded_by",
        "created_at",
    ),
    "app_users": (
        "id",
        "app_id",
        "username",
        "email",
        "password_hash",
        "observations",
        "active",
        "failed_login_count",
        "failed_login_window_started_at",
        "deleted_at",
        "created_at",
        "updated_at",
        "auth_version",
    ),
    "user_attachments": (
        "id",
        "app_user_id",
        "upload_name",
        "relative_path",
        "content_type",
        "sha256",
        "size_bytes",
        "uploaded_by",
        "created_at",
    ),
    "notifications": (
        "id",
        "app_id",
        "failure_event_key",
        "kind",
        "status",
        "recipient",
        "error",
        "sent_at",
        "created_at",
    ),
    "audit_events": (
        "id",
        "actor_id",
        "action",
        "target_type",
        "target_id",
        "outcome",
        "details_json",
        "created_at",
    ),
}

_APP_DATA_TABLES = frozenset(
    {
        "dataset_versions",
        "app_users",
        "user_attachments",
        "notifications",
    }
)


class ArchiveRecordError(ValueError):
    """Raised when canonical archive records violate their declared scope."""


def export_records(
    connection: sqlite3.Connection,
    selection: ArchiveSelection,
    app_ids: Sequence[int],
) -> dict[str, object]:
    """Export only records permitted by a selective archive scope."""
    if selection.scope is ArchiveScope.FULL:
        raise ArchiveRecordError("full archives use a consistent SQLite snapshot")
    platform = _export_platform(connection) if selection.includes_platform else {}
    apps = (
        _export_apps(
            connection,
            app_ids,
            include_data=selection.includes_app_data,
        )
        if selection.includes_apps
        else {}
    )
    return {
        "record_format_version": RECORD_FORMAT_VERSION,
        "scope": selection.scope.value,
        "platform": platform,
        "apps": apps,
    }


def write_records(path: Path, records: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(records, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def read_records(
    path: Path,
    *,
    expected_scope: ArchiveScope,
    max_rows: int,
) -> dict[str, object]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ArchiveRecordError(f"archive records cannot be read: {exc}") from exc
    if not isinstance(raw, dict):
        raise ArchiveRecordError("archive records root must be an object")
    if set(raw) != {"record_format_version", "scope", "platform", "apps"}:
        raise ArchiveRecordError("archive records contain unknown or missing fields")
    if raw["record_format_version"] != RECORD_FORMAT_VERSION:
        raise ArchiveRecordError("unsupported archive record format")
    if raw["scope"] != expected_scope.value:
        raise ArchiveRecordError("archive record scope does not match manifest")
    platform = _block(raw["platform"], _PLATFORM_TABLES, "platform")
    apps = _block(raw["apps"], _APP_TABLES, "apps")
    if expected_scope is ArchiveScope.PLATFORM:
        if apps:
            raise ArchiveRecordError("platform archive contains app records")
        if set(platform) != set(_PLATFORM_TABLES):
            raise ArchiveRecordError("platform archive records are incomplete")
    else:
        if platform:
            raise ArchiveRecordError("app archive contains platform records")
        if set(apps) != set(_APP_TABLES):
            raise ArchiveRecordError("app archive records are incomplete")
        if expected_scope is ArchiveScope.APPS:
            for table in _APP_DATA_TABLES:
                if apps[table]:
                    raise ArchiveRecordError(
                        "definition-only archive contains app data"
                    )
    count = sum(len(rows) for block in (platform, apps) for rows in block.values())
    if count > max_rows:
        raise ArchiveRecordError("archive exceeds configured logical-record limit")
    return cast(
        dict[str, object],
        {
            "record_format_version": RECORD_FORMAT_VERSION,
            "scope": expected_scope.value,
            "platform": platform,
            "apps": apps,
        },
    )


def record_block(
    records: Mapping[str, object],
    name: str,
) -> dict[str, list[dict[str, object]]]:
    value = records.get(name)
    if not isinstance(value, dict):
        raise ArchiveRecordError(f"archive {name} records are invalid")
    return cast(dict[str, list[dict[str, object]]], value)


def _export_platform(
    connection: sqlite3.Connection,
) -> dict[str, list[dict[str, object]]]:
    result = {
        "users": _rows(connection, "SELECT * FROM users ORDER BY id"),
        "settings": _rows(connection, "SELECT * FROM settings ORDER BY key"),
        "dependency_approvals": _rows(
            connection,
            "SELECT * FROM dependency_approvals ORDER BY normalized_name",
        ),
        "audit_events": _rows(
            connection,
            """
            SELECT * FROM audit_events
            WHERE target_type IN ('', 'user', 'setting', 'operator', 'dependency')
            ORDER BY id
            """,
        ),
        "maintenance_jobs": _rows(
            connection,
            "SELECT * FROM maintenance_jobs ORDER BY name",
        ),
        "factory_reset_events": _rows(
            connection,
            "SELECT * FROM factory_reset_events ORDER BY created_at, id",
        ),
    }
    for row in result["users"]:
        row["failed_login_count"] = 0
        row["failed_login_window_started_at"] = None
    return result


def _export_apps(
    connection: sqlite3.Connection,
    app_ids: Sequence[int],
    *,
    include_data: bool,
) -> dict[str, list[dict[str, object]]]:
    result: dict[str, list[dict[str, object]]] = {name: [] for name in _APP_TABLES}
    if not app_ids:
        return result
    placeholders = ",".join("?" for _ in app_ids)
    parameters = tuple(app_ids)
    owners = _rows(
        connection,
        f"""
        SELECT DISTINCT u.id, u.username, u.email
        FROM users AS u
        JOIN apps AS a ON a.owner_id = u.id
        WHERE a.id IN ({placeholders})
        ORDER BY u.id
        """,
        parameters,
    )
    apps = _rows(
        connection,
        f"SELECT * FROM apps WHERE id IN ({placeholders}) ORDER BY id",
        parameters,
    )
    for row in apps:
        row["allocated_port"] = None
        if row["deleted_at"] is None:
            row["desired_state"] = "stopped"
            row["observed_state"] = "stopped"
    versions = _rows(
        connection,
        f"""
        SELECT * FROM app_versions
        WHERE app_id IN ({placeholders})
        ORDER BY app_id, version_number
        """,
        parameters,
    )
    for row in versions:
        row["environment_json"] = "{}"
    deployments = _rows(
        connection,
        f"""
        SELECT * FROM deployments
        WHERE app_id IN ({placeholders})
        ORDER BY id
        """,
        parameters,
    )
    for row in deployments:
        row["runtime_command_id"] = None
    concepts = _rows(
        connection,
        f"""
        SELECT * FROM dataset_concepts
        WHERE app_id IN ({placeholders})
        ORDER BY app_id, id
        """,
        parameters,
    )
    if not include_data:
        for row in concepts:
            row["current_version"] = None
    concept_ids = tuple(int(cast(int, row["id"])) for row in concepts)
    app_users: list[dict[str, object]] = []
    dataset_versions: list[dict[str, object]] = []
    attachments: list[dict[str, object]] = []
    notifications: list[dict[str, object]] = []
    if include_data:
        if concept_ids:
            concept_placeholders = ",".join("?" for _ in concept_ids)
            dataset_versions = _rows(
                connection,
                f"""
                SELECT * FROM dataset_versions
                WHERE concept_id IN ({concept_placeholders})
                ORDER BY concept_id, version_number
                """,
                concept_ids,
            )
        app_users = _rows(
            connection,
            f"""
            SELECT * FROM app_users
            WHERE app_id IN ({placeholders})
            ORDER BY app_id, id
            """,
            parameters,
        )
        for row in app_users:
            row["failed_login_count"] = 0
            row["failed_login_window_started_at"] = None
        app_user_ids = tuple(int(cast(int, row["id"])) for row in app_users)
        if app_user_ids:
            user_placeholders = ",".join("?" for _ in app_user_ids)
            attachments = _rows(
                connection,
                f"""
                SELECT * FROM user_attachments
                WHERE app_user_id IN ({user_placeholders})
                ORDER BY app_user_id, id
                """,
                app_user_ids,
            )
        notifications = _rows(
            connection,
            f"""
            SELECT * FROM notifications
            WHERE app_id IN ({placeholders})
            ORDER BY app_id, id
            """,
            parameters,
        )
    audit = _rows(
        connection,
        f"""
        SELECT * FROM audit_events
        WHERE target_type = 'app'
          AND CAST(target_id AS INTEGER) IN ({placeholders})
        ORDER BY id
        """,
        parameters,
    )
    result.update(
        {
            "owners": owners,
            "apps": apps,
            "app_versions": versions,
            "deployments": deployments,
            "dataset_concepts": concepts,
            "dataset_versions": dataset_versions,
            "app_users": app_users,
            "user_attachments": attachments,
            "notifications": notifications,
            "audit_events": audit,
        }
    )
    return result


def _rows(
    connection: sqlite3.Connection,
    query: str,
    parameters: Iterable[object] = (),
) -> list[dict[str, object]]:
    return [
        {str(key): row[key] for key in tuple(row.keys())}
        for row in connection.execute(query, tuple(parameters)).fetchall()
    ]


def _block(
    value: object,
    tables: Mapping[str, tuple[str, ...]],
    name: str,
) -> dict[str, list[dict[str, object]]]:
    if not isinstance(value, dict):
        raise ArchiveRecordError(f"archive {name} records must be an object")
    raw = cast(dict[object, object], value)
    if not raw:
        return {}
    if set(raw) != set(tables):
        raise ArchiveRecordError(
            f"archive {name} records contain unknown or missing tables"
        )
    result: dict[str, list[dict[str, object]]] = {}
    for table, columns in tables.items():
        rows = raw[table]
        if not isinstance(rows, list):
            raise ArchiveRecordError(f"archive {table} records must be an array")
        validated: list[dict[str, object]] = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(columns):
                raise ArchiveRecordError(
                    f"archive {table} record has unknown or missing fields"
                )
            converted = {str(key): item for key, item in row.items()}
            if not all(_scalar(item) for item in converted.values()):
                raise ArchiveRecordError(
                    f"archive {table} record contains a nested value"
                )
            validated.append(converted)
        result[table] = validated
    return result


def _scalar(value: object) -> bool:
    return value is None or isinstance(value, (bool, int, float, str))
