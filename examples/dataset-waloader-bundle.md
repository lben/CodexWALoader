# Dataset-aware WALoader example

Create a Dataset Concept named `positions` while creating the app or from its
configuration page, then upload CSV, Parquet, XLSX, or XLS data.

````waloader-metadata
{
  "format_version": 1,
  "entrypoint": "app.py",
  "attachments": []
}
````

````waloader-file
{"path": "app.py"}
import streamlit as st

from waloader_sdk.datasets import load_dataset, show_no_data_message


st.title("Positions")
positions = load_dataset("positions")
if positions.empty:
    show_no_data_message()
else:
    st.dataframe(positions, use_container_width=True)
````

````waloader-file
{"path": "pyproject.toml"}
[project]
name = "waloader-positions-example"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
dependencies = [
  "pandas>=2.2",
  "streamlit>=1.42",
]
````

````waloader-file
{"path": "tests/test_source.py"}
from pathlib import Path


def test_source_uses_app_scoped_sdk() -> None:
    source = Path(__file__).parents[1].joinpath("app.py").read_text()
    assert 'load_dataset("positions")' in source
    assert "waloader.services" not in source
````
