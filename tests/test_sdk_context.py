from __future__ import annotations

import json
from pathlib import Path

import pytest
from waloader_sdk.context import RuntimeContext, RuntimeContextError


def _context(tmp_path: Path) -> dict[str, object]:
    source = tmp_path / "source"
    source.mkdir()
    entrypoint = source / "app.py"
    entrypoint.write_text("pass\n", encoding="utf-8")
    return {
        "app_id": 1,
        "app_slug": "sample",
        "version": 2,
        "source_dir": str(source),
        "entrypoint": str(entrypoint),
        "database_path": str(tmp_path / "waloader.db"),
        "authentication_required": True,
    }


def test_context_from_mapping_and_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    value = _context(tmp_path)
    context = RuntimeContext.from_mapping(value)
    assert context.app_id == 1
    path = tmp_path / "context.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    monkeypatch.setenv("WALOADER_CONTEXT_FILE", str(path))
    assert RuntimeContext.from_environment() == context


def test_context_rejects_unknown_fields_and_escape(tmp_path: Path) -> None:
    value = _context(tmp_path)
    value["unknown"] = True
    with pytest.raises(RuntimeContextError, match="fields"):
        RuntimeContext.from_mapping(value)
    value.pop("unknown")
    value["entrypoint"] = str(tmp_path / "outside.py")
    with pytest.raises(RuntimeContextError, match="outside"):
        RuntimeContext.from_mapping(value)
