from __future__ import annotations

import io
import json
import threading
from pathlib import Path

import pandas as pd
import pytest
from waloader_sdk.datasets import NO_DATA_MESSAGE, load_dataset

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.services.authorization import Principal
from waloader.services.datasets import (
    ColumnSchema,
    DatasetError,
    DatasetSchema,
    DatasetService,
    SchemaConfirmationRequired,
    diff_schemas,
    infer_schema,
)


def setup(tmp_path: Path) -> tuple[Database, object, Principal, int, DatasetService]:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    owner = UserRepository(database).create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    app = AppRepository(database).create(
        owner_id=owner.id,
        name="Sample",
        slug="sample",
    )
    principal = Principal(owner.id, Role.APP_OWNER)
    return database, config, principal, app.id, DatasetService(database, config)


def test_schema_diff_copyable() -> None:
    old = DatasetSchema(
        (ColumnSchema("id", "int64"), ColumnSchema("old", "object")),
        None,
    )
    new = DatasetSchema(
        (ColumnSchema("id", "object"), ColumnSchema("new", "float64")),
        None,
    )
    diff = diff_schemas(old, new)
    assert diff.has_changes
    assert "+ new: float64" in diff.copyable_text()
    assert "- old: object" in diff.copyable_text()
    assert "~ id: int64 -> object" in diff.copyable_text()


def test_csv_atomic_replacement_confirmation_and_sdk_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database, config, principal, app_id, service = setup(tmp_path)
    concept = service.create_concept(
        principal=principal,
        app_id=app_id,
        name="positions",
    )
    first = service.upload(
        principal=principal,
        app_id=app_id,
        concept_id=concept,
        original_name="positions.csv",
        content=b"id,amount\n1,10.5\n",
    )
    assert first.version_number == 1
    assert first.schema.sheet_name is None
    with pytest.raises(SchemaConfirmationRequired) as required:
        service.upload(
            principal=principal,
            app_id=app_id,
            concept_id=concept,
            original_name="positions.csv",
            content=b"id,description\n2,new\n",
        )
    assert required.value.diff.has_changes
    with database.connect() as connection:
        current = connection.execute(
            "SELECT current_version FROM dataset_concepts WHERE id = ?",
            (concept,),
        ).fetchone()[0]
    assert current == 1

    second = service.upload(
        principal=principal,
        app_id=app_id,
        concept_id=concept,
        original_name="positions.csv",
        content=b"id,description\n2,new\n",
        confirm_schema_change=True,
    )
    assert second.version_number == 2

    source = tmp_path / "source"
    source.mkdir()
    entrypoint = source / "app.py"
    entrypoint.write_text("pass\n", encoding="utf-8")
    context = tmp_path / "context.json"
    context.write_text(
        json.dumps(
            {
                "app_id": app_id,
                "app_slug": "sample",
                "version": 1,
                "source_dir": str(source),
                "entrypoint": str(entrypoint),
                "database_path": str(database.path),
                "authentication_required": False,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("WALOADER_CONTEXT_FILE", str(context))
    loaded = load_dataset("positions")
    assert loaded.to_dict(orient="records") == [{"id": 2, "description": "new"}]
    assert load_dataset("missing").empty
    assert NO_DATA_MESSAGE == "No data uploaded yet"
    assert (
        config.paths.data_dir in (config.paths.data_dir / second.relative_path).parents
    )


def test_parquet_and_excel_inference(tmp_path: Path) -> None:
    frame = pd.DataFrame({"id": [1], "value": [2.5]})
    parquet = io.BytesIO()
    frame.to_parquet(parquet, index=False)
    parquet_schema = infer_schema(parquet.getvalue(), ".parquet")
    assert [item.name for item in parquet_schema.columns] == ["id", "value"]

    excel = io.BytesIO()
    frame.to_excel(excel, sheet_name="Data", index=False)
    excel_schema = infer_schema(excel.getvalue(), ".xlsx", sheet_name="Data")
    assert excel_schema.sheet_name == "Data"
    with pytest.raises(DatasetError, match="sheet name"):
        infer_schema(excel.getvalue(), ".xlsx")
    with pytest.raises(DatasetError, match="do not accept"):
        infer_schema(b"id\n1\n", ".csv", sheet_name="Sheet1")


def test_excel_upload_persists_sheet_and_compares_both_sheets(tmp_path: Path) -> None:
    database, _config, principal, app_id, service = setup(tmp_path)
    concept = service.create_concept(
        principal=principal,
        app_id=app_id,
        name="workbook",
    )
    frame = pd.DataFrame({"id": [1], "value": [2.5]})
    first_bytes = io.BytesIO()
    frame.to_excel(first_bytes, sheet_name="Original", index=False)
    first = service.upload(
        principal=principal,
        app_id=app_id,
        concept_id=concept,
        original_name="workbook.xlsx",
        content=first_bytes.getvalue(),
        sheet_name="Original",
    )
    assert first.schema.sheet_name == "Original"
    with database.connect() as connection:
        stored_sheet = connection.execute(
            """
            SELECT sheet_name FROM dataset_versions
            WHERE concept_id = ? AND version_number = 1
            """,
            (concept,),
        ).fetchone()[0]
    assert stored_sheet == "Original"

    replacement_bytes = io.BytesIO()
    frame.to_excel(replacement_bytes, sheet_name="Replacement", index=False)
    with pytest.raises(SchemaConfirmationRequired) as required:
        service.upload(
            principal=principal,
            app_id=app_id,
            concept_id=concept,
            original_name="workbook.xlsx",
            content=replacement_bytes.getvalue(),
            sheet_name="Replacement",
        )
    assert required.value.diff.old_sheet == "Original"
    assert required.value.diff.new_sheet == "Replacement"
    second = service.upload(
        principal=principal,
        app_id=app_id,
        concept_id=concept,
        original_name="workbook.xlsx",
        content=replacement_bytes.getvalue(),
        sheet_name="Replacement",
        confirm_schema_change=True,
    )
    assert second.version_number == 2
    assert second.schema.sheet_name == "Replacement"


def test_parquet_and_legacy_xls_immutable_uploads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database, _config, principal, app_id, service = setup(tmp_path)
    parquet_concept = service.create_concept(
        principal=principal,
        app_id=app_id,
        name="parquet_data",
    )
    parquet = io.BytesIO()
    pd.DataFrame({"id": [1], "value": [2.5]}).to_parquet(parquet, index=False)
    parquet_result = service.upload(
        principal=principal,
        app_id=app_id,
        concept_id=parquet_concept,
        original_name="data.parquet",
        content=parquet.getvalue(),
    )
    assert parquet_result.version_number == 1
    assert parquet_result.schema.sheet_name is None

    def read_excel(
        _value: object,
        *,
        sheet_name: str,
        nrows: int,
    ) -> pd.DataFrame:
        assert sheet_name == "Legacy"
        assert nrows == 10_000
        return pd.DataFrame({"legacy": [1]})

    monkeypatch.setattr(pd, "read_excel", read_excel)
    xls_concept = service.create_concept(
        principal=principal,
        app_id=app_id,
        name="legacy_data",
    )
    xls_result = service.upload(
        principal=principal,
        app_id=app_id,
        concept_id=xls_concept,
        original_name="legacy.xls",
        content=b"legacy-xls",
        sheet_name="Legacy",
    )
    assert xls_result.version_number == 1
    assert xls_result.schema.sheet_name == "Legacy"
    with database.connect() as connection:
        formats = {
            (row["extension"], row["sheet_name"])
            for row in connection.execute(
                "SELECT extension, sheet_name FROM dataset_versions"
            )
        }
    assert formats == {(".parquet", None), (".xls", "Legacy")}


def test_replacement_keeps_old_version_readable_until_pointer_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database, _config, principal, app_id, service = setup(tmp_path)
    concept = service.create_concept(
        principal=principal,
        app_id=app_id,
        name="atomic_data",
    )
    service.upload(
        principal=principal,
        app_id=app_id,
        concept_id=concept,
        original_name="atomic.csv",
        content=b"id,value\n1,old\n",
    )
    source = tmp_path / "source"
    source.mkdir()
    entrypoint = source / "app.py"
    entrypoint.write_text("pass\n", encoding="utf-8")
    context = tmp_path / "context.json"
    context.write_text(
        json.dumps(
            {
                "app_id": app_id,
                "app_slug": "sample",
                "version": 1,
                "source_dir": str(source),
                "entrypoint": str(entrypoint),
                "database_path": str(database.path),
                "authentication_required": False,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("WALOADER_CONTEXT_FILE", str(context))

    moved = threading.Event()
    release = threading.Event()
    original_replace = Path.replace

    def delayed_replace(source_path: Path, target: Path) -> Path:
        result = original_replace(source_path, target)
        if source_path.name.startswith("dataset-"):
            moved.set()
            assert release.wait(timeout=5)
        return result

    monkeypatch.setattr(Path, "replace", delayed_replace)
    replacement_errors: list[BaseException] = []
    stale_errors: list[BaseException] = []

    def replace() -> None:
        try:
            service.upload(
                principal=principal,
                app_id=app_id,
                concept_id=concept,
                original_name="atomic.csv",
                content=b"id,new_value\n2,new\n",
                confirm_schema_change=True,
            )
        except BaseException as exc:
            replacement_errors.append(exc)

    def stale_replace() -> None:
        try:
            service.upload(
                principal=principal,
                app_id=app_id,
                concept_id=concept,
                original_name="atomic.csv",
                content=b"id,value\n3,stale\n",
            )
        except BaseException as exc:
            stale_errors.append(exc)

    worker = threading.Thread(target=replace)
    worker.start()
    assert moved.wait(timeout=5)
    stale_worker = threading.Thread(target=stale_replace)
    stale_worker.start()
    assert load_dataset("atomic_data").to_dict(orient="records") == [
        {"id": 1, "value": "old"}
    ]
    release.set()
    worker.join(timeout=5)
    stale_worker.join(timeout=5)
    assert not worker.is_alive()
    assert not stale_worker.is_alive()
    assert replacement_errors == []
    assert len(stale_errors) == 1
    assert isinstance(stale_errors[0], SchemaConfirmationRequired)
    assert load_dataset("atomic_data").to_dict(orient="records") == [
        {"id": 2, "new_value": "new"}
    ]


def test_legacy_xls_uses_selected_sheet(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def read_excel(
        _value: object,
        *,
        sheet_name: str,
        nrows: int,
    ) -> pd.DataFrame:
        seen.update(sheet_name=sheet_name, nrows=nrows)
        return pd.DataFrame({"legacy": [1]})

    monkeypatch.setattr(pd, "read_excel", read_excel)
    schema = infer_schema(b"legacy-xls", ".xls", sheet_name="Legacy")
    assert schema.sheet_name == "Legacy"
    assert seen == {"sheet_name": "Legacy", "nrows": 10_000}


def test_concept_validation_listing_and_confirmed_delete(tmp_path: Path) -> None:
    database, config, principal, app_id, service = setup(tmp_path)
    with pytest.raises(DatasetError, match="lowercase"):
        service.create_concept(principal=principal, app_id=app_id, name="not valid")
    concept = service.create_concept(
        principal=principal,
        app_id=app_id,
        name="clients",
    )
    with pytest.raises(DatasetError, match="already exists"):
        service.create_concept(
            principal=principal,
            app_id=app_id,
            name="CLIENTS",
        )
    service.upload(
        principal=principal,
        app_id=app_id,
        concept_id=concept,
        original_name="clients.csv",
        content=b"id\n1\n",
    )
    assert service.list_concepts(principal=principal, app_id=app_id)[0]["name"] == (
        "clients"
    )
    with pytest.raises(DatasetError, match="confirmation"):
        service.delete_concept(
            principal=principal,
            app_id=app_id,
            concept_id=concept,
            confirmed=False,
        )
    service.delete_concept(
        principal=principal,
        app_id=app_id,
        concept_id=concept,
        confirmed=True,
    )
    with database.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM dataset_concepts WHERE id = ?",
            (concept,),
        ).fetchone()[0]
    assert count == 0
    archives = list(
        (config.paths.apps_dir / "sample" / "datasets" / ".deleted").glob(
            f"{concept}-*"
        )
    )
    assert len(archives) == 1
    assert (archives[0] / "000001" / "dataset.csv").read_bytes() == b"id\n1\n"
