# Minimal WALoader example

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

st.title("Minimal WALoader child")
st.write("The bundle was reconstructed successfully.")
````

````waloader-file
{"path": "pyproject.toml"}
[project]
name = "minimal-waloader-child"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
dependencies = []
````

````waloader-file
{"path": "tests/test_app_source.py"}
from pathlib import Path


def test_entrypoint_exists() -> None:
    assert Path(__file__).parents[1].joinpath("app.py").is_file()
````
