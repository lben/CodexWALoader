"""App-scoped immutable Dataset Concepts, inference, and replacement."""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from waloader.config import AppConfig
from waloader.db import AppRepository, AuditRepository, Database
from waloader.services.authorization import AuthorizationService, Principal

_CONCEPT = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_EXCEL = frozenset({".xlsx", ".xls"})


class DatasetError(ValueError):
    """Raised for invalid dataset operations."""


class SchemaConfirmationRequired(DatasetError):
    """Carries a reusable schema diff that must be confirmed before commit."""

    def __init__(self, diff: SchemaDiff) -> None:
        self.diff = diff
        super().__init__(diff.copyable_text())


@dataclass(frozen=True, slots=True)
class ColumnSchema:
    name: str
    dtype: str


@dataclass(frozen=True, slots=True)
class DatasetSchema:
    columns: tuple[ColumnSchema, ...]
    sheet_name: str | None

    def to_json(self) -> str:
        return json.dumps(
            {
                "columns": [
                    {"name": column.name, "dtype": column.dtype}
                    for column in self.columns
                ],
                "sheet_name": self.sheet_name,
            },
            separators=(",", ":"),
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, value: str) -> DatasetSchema:
        raw = json.loads(value)
        return cls(
            columns=tuple(
                ColumnSchema(str(item["name"]), str(item["dtype"]))
                for item in raw["columns"]
            ),
            sheet_name=(
                str(raw["sheet_name"]) if raw.get("sheet_name") is not None else None
            ),
        )


@dataclass(frozen=True, slots=True)
class SchemaDiff:
    added: tuple[ColumnSchema, ...]
    removed: tuple[ColumnSchema, ...]
    changed: tuple[tuple[str, str, str], ...]
    old_sheet: str | None
    new_sheet: str | None

    @property
    def has_changes(self) -> bool:
        return bool(
            self.added
            or self.removed
            or self.changed
            or self.old_sheet != self.new_sheet
        )

    def copyable_text(self) -> str:
        lines: list[str] = []
        if self.old_sheet != self.new_sheet:
            lines.append(f"sheet: {self.old_sheet!r} -> {self.new_sheet!r}")
        lines.extend(f"+ {item.name}: {item.dtype}" for item in self.added)
        lines.extend(f"- {item.name}: {item.dtype}" for item in self.removed)
        lines.extend(f"~ {name}: {old} -> {new}" for name, old, new in self.changed)
        return "\n".join(lines) or "No schema changes"


@dataclass(frozen=True, slots=True)
class DatasetVersionResult:
    concept_id: int
    concept_name: str
    version_number: int
    relative_path: str
    schema: DatasetSchema
    diff: SchemaDiff | None


def infer_schema(
    content: bytes,
    extension: str,
    *,
    sheet_name: str | None = None,
) -> DatasetSchema:
    """Infer column names and pandas dtypes without retaining business rows."""
    normalized = extension.lower()
    if normalized in _EXCEL:
        if not sheet_name or not sheet_name.strip():
            raise DatasetError("Excel uploads require a sheet name")
        try:
            frame = pd.read_excel(
                io.BytesIO(content), sheet_name=sheet_name, nrows=10_000
            )
        except Exception as exc:
            raise DatasetError(
                f"cannot read Excel sheet {sheet_name!r}: {exc}"
            ) from exc
        stored_sheet = sheet_name
    elif normalized == ".csv":
        if sheet_name is not None:
            raise DatasetError("CSV uploads do not accept a sheet name")
        try:
            frame = pd.read_csv(io.BytesIO(content), nrows=10_000)
        except Exception as exc:
            raise DatasetError(f"cannot read CSV: {exc}") from exc
        stored_sheet = None
    elif normalized == ".parquet":
        if sheet_name is not None:
            raise DatasetError("Parquet uploads do not accept a sheet name")
        try:
            schema = pq.read_schema(io.BytesIO(content))  # type: ignore[no-untyped-call]
            frame = schema.empty_table().to_pandas()
        except Exception as exc:
            raise DatasetError(f"cannot read Parquet: {exc}") from exc
        stored_sheet = None
    else:
        raise DatasetError(f"unsupported dataset extension: {extension}")
    columns = tuple(
        ColumnSchema(str(name), str(dtype))
        for name, dtype in zip(frame.columns, frame.dtypes, strict=True)
    )
    return DatasetSchema(columns=columns, sheet_name=stored_sheet)


def diff_schemas(old: DatasetSchema, new: DatasetSchema) -> SchemaDiff:
    old_types = {column.name: column.dtype for column in old.columns}
    new_types = {column.name: column.dtype for column in new.columns}
    added = tuple(column for column in new.columns if column.name not in old_types)
    removed = tuple(column for column in old.columns if column.name not in new_types)
    changed = tuple(
        (name, old_types[name], new_types[name])
        for name in old_types.keys() & new_types.keys()
        if old_types[name] != new_types[name]
    )
    return SchemaDiff(
        added=added,
        removed=removed,
        changed=tuple(sorted(changed)),
        old_sheet=old.sheet_name,
        new_sheet=new.sheet_name,
    )


class DatasetService:
    def __init__(self, database: Database, config: AppConfig) -> None:
        self.database = database
        self.config = config
        self.authorization = AuthorizationService(database)
        self.apps = AppRepository(database)
        self.audit = AuditRepository(database)

    def create_concept(
        self,
        *,
        principal: Principal,
        app_id: int,
        name: str,
    ) -> int:
        self.authorization.require_app_owner(principal, app_id)
        normalized = name.strip().lower()
        if _CONCEPT.fullmatch(normalized) is None:
            raise DatasetError(
                "concept names use lowercase letters, numbers, underscores, "
                "and must start with a letter"
            )
        try:
            with self.database.transaction(immediate=True) as connection:
                cursor = connection.execute(
                    "INSERT INTO dataset_concepts(app_id, name) VALUES (?, ?)",
                    (app_id, normalized),
                )
                Database.touch_state(connection)
        except sqlite3.IntegrityError as exc:
            raise DatasetError(f"dataset concept already exists: {normalized}") from exc
        self.audit.record(
            actor_id=principal.user_id,
            action="dataset_concept.create",
            target_type="app",
            target_id=str(app_id),
            outcome="success",
            details={"concept": normalized},
        )
        assert cursor.lastrowid is not None
        return int(cursor.lastrowid)

    def list_concepts(
        self,
        *,
        principal: Principal,
        app_id: int,
    ) -> tuple[dict[str, object], ...]:
        self.authorization.require_app_owner(principal, app_id)
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT id, name, current_version FROM dataset_concepts
                WHERE app_id = ? ORDER BY name
                """,
                (app_id,),
            ).fetchall()
        return tuple(dict(row) for row in rows)

    def delete_concept(
        self,
        *,
        principal: Principal,
        app_id: int,
        concept_id: int,
        confirmed: bool,
    ) -> None:
        self.authorization.require_app_owner(principal, app_id)
        if not confirmed:
            raise DatasetError("concept deletion requires confirmation")
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT name FROM dataset_concepts WHERE id = ? AND app_id = ?",
                (concept_id, app_id),
            ).fetchone()
        if row is None:
            raise DatasetError("dataset concept does not exist")
        app = self.apps.get(app_id)
        assert app is not None
        concept_dir = (
            self.config.paths.apps_dir / app.slug / "datasets" / str(concept_id)
        )
        archive: Path | None = None
        if concept_dir.exists():
            archive = (
                self.config.paths.apps_dir
                / app.slug
                / "datasets"
                / ".deleted"
                / f"{concept_id}-{uuid.uuid4().hex}"
            )
            archive.parent.mkdir(parents=True, exist_ok=True)
            concept_dir.replace(archive)
        try:
            with self.database.transaction(immediate=True) as connection:
                connection.execute(
                    "DELETE FROM dataset_concepts WHERE id = ? AND app_id = ?",
                    (concept_id, app_id),
                )
                Database.touch_state(connection)
        except BaseException:
            if archive is not None:
                concept_dir.parent.mkdir(parents=True, exist_ok=True)
                archive.replace(concept_dir)
            raise
        self.audit.record(
            actor_id=principal.user_id,
            action="dataset_concept.delete",
            target_type="app",
            target_id=str(app_id),
            outcome="success",
            details={"concept": str(row["name"])},
        )

    def upload(
        self,
        *,
        principal: Principal,
        app_id: int,
        concept_id: int,
        original_name: str,
        content: bytes,
        sheet_name: str | None = None,
        confirm_schema_change: bool = False,
    ) -> DatasetVersionResult:
        self.authorization.require_app_owner(principal, app_id)
        if len(content) > self.config.uploads.max_dataset_file_mb * 1024 * 1024:
            raise DatasetError("dataset exceeds configured byte limit")
        extension = Path(original_name).suffix.lower()
        if extension not in self.config.uploads.allowed_dataset_extensions:
            raise DatasetError(f"dataset extension is not allowed: {extension}")
        schema = infer_schema(content, extension, sheet_name=sheet_name)
        app = self.apps.get(app_id)
        assert app is not None
        temporary = self.config.paths.tmp_dir / f"dataset-{uuid.uuid4().hex}.tmp"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(content)
        target: Path | None = None
        number = 0
        relative = ""
        concept_name = ""
        diff: SchemaDiff | None = None
        try:
            with self.database.transaction(immediate=True) as connection:
                concept = connection.execute(
                    """
                    SELECT id, name, current_version FROM dataset_concepts
                    WHERE id = ? AND app_id = ?
                    """,
                    (concept_id, app_id),
                ).fetchone()
                if concept is None:
                    raise DatasetError("dataset concept does not exist")
                concept_name = str(concept["name"])
                old_version = (
                    connection.execute(
                        """
                        SELECT schema_json FROM dataset_versions
                        WHERE concept_id = ? AND version_number = ?
                        """,
                        (concept_id, concept["current_version"]),
                    ).fetchone()
                    if concept["current_version"] is not None
                    else None
                )
                diff = (
                    diff_schemas(
                        DatasetSchema.from_json(old_version["schema_json"]),
                        schema,
                    )
                    if old_version is not None
                    else None
                )
                if diff is not None and diff.has_changes and not confirm_schema_change:
                    raise SchemaConfirmationRequired(diff)
                number = int(
                    connection.execute(
                        """
                        SELECT COALESCE(MAX(version_number), 0) + 1
                        FROM dataset_versions WHERE concept_id = ?
                        """,
                        (concept_id,),
                    ).fetchone()[0]
                )
                relative = (
                    f"apps/{app.slug}/datasets/{concept_id}/"
                    f"{number:06d}/dataset{extension}"
                )
                target = self.config.paths.data_dir / relative
                target.parent.mkdir(parents=True, exist_ok=False)
                temporary.replace(target)
                connection.execute(
                    """
                    INSERT INTO dataset_versions(
                        concept_id, version_number, relative_path, original_name,
                        extension, sheet_name, sha256, size_bytes, schema_json,
                        uploaded_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        concept_id,
                        number,
                        relative,
                        Path(original_name).name,
                        extension,
                        schema.sheet_name,
                        hashlib.sha256(content).hexdigest(),
                        len(content),
                        schema.to_json(),
                        principal.user_id,
                    ),
                )
                connection.execute(
                    "UPDATE dataset_concepts SET current_version = ? WHERE id = ?",
                    (number, concept_id),
                )
                Database.touch_state(connection)
        except BaseException:
            temporary.unlink(missing_ok=True)
            if target is not None:
                shutil.rmtree(target.parent, ignore_errors=True)
            raise
        self.audit.record(
            actor_id=principal.user_id,
            action="dataset.upload",
            target_type="dataset_concept",
            target_id=str(concept_id),
            outcome="success",
            details={"version": number},
        )
        return DatasetVersionResult(
            concept_id=concept_id,
            concept_name=concept_name,
            version_number=number,
            relative_path=relative,
            schema=schema,
            diff=diff,
        )
