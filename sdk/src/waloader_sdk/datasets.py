"""App-scoped Dataset Concept loading."""

from __future__ import annotations

import sqlite3

import pandas as pd

from waloader_sdk.context import RuntimeContext

NO_DATA_MESSAGE = "No data uploaded yet"


class DatasetAccessError(RuntimeError):
    """Raised when stored metadata points outside WALoader state."""


def load_dataset(concept: str) -> pd.DataFrame:
    """Load the current dataset for this launcher-selected app only."""
    context = RuntimeContext.from_environment()
    database_uri = context.database_path.resolve(strict=False).as_uri()
    connection = sqlite3.connect(
        f"{database_uri}?mode=ro",
        uri=True,
    )
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            """
            SELECT dv.relative_path, dv.extension, dv.sheet_name
            FROM dataset_concepts AS dc
            JOIN dataset_versions AS dv
              ON dv.concept_id = dc.id AND dv.version_number = dc.current_version
            WHERE dc.app_id = ? AND dc.name = ? COLLATE NOCASE
            """,
            (context.app_id, concept),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        return pd.DataFrame()
    data_root = context.database_path.parent.resolve(strict=False)
    path = (data_root / str(row["relative_path"])).resolve(strict=False)
    try:
        path.relative_to(data_root)
    except ValueError as exc:
        raise DatasetAccessError("dataset path escapes WALoader data root") from exc
    extension = str(row["extension"])
    if extension == ".csv":
        return pd.read_csv(path)
    if extension == ".parquet":
        return pd.read_parquet(path)
    if extension in {".xlsx", ".xls"}:
        return pd.read_excel(path, sheet_name=str(row["sheet_name"]))
    raise DatasetAccessError(f"unsupported stored dataset extension: {extension}")


def show_no_data_message() -> None:
    """Render the standard italic empty state in a child Streamlit app."""
    import streamlit as st

    st.markdown(f"*{NO_DATA_MESSAGE}*")
