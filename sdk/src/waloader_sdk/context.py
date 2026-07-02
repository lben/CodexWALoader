"""Validated runtime context supplied by the WALoader-owned launcher."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class RuntimeContextError(RuntimeError):
    """Raised when the launcher context is absent or malformed."""


@dataclass(frozen=True, slots=True)
class RuntimeContext:
    app_id: int
    app_slug: str
    version: int
    source_dir: Path
    entrypoint: Path
    database_path: Path
    authentication_required: bool

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> RuntimeContext:
        expected = {
            "app_id",
            "app_slug",
            "version",
            "source_dir",
            "entrypoint",
            "database_path",
            "authentication_required",
        }
        if set(value) != expected:
            raise RuntimeContextError(
                "runtime context fields do not match SDK contract"
            )
        if (
            not isinstance(value["app_id"], int)
            or isinstance(value["app_id"], bool)
            or value["app_id"] <= 0
        ):
            raise RuntimeContextError("app_id must be a positive integer")
        if (
            not isinstance(value["version"], int)
            or isinstance(value["version"], bool)
            or value["version"] <= 0
        ):
            raise RuntimeContextError("version must be a positive integer")
        if not isinstance(value["app_slug"], str) or not value["app_slug"]:
            raise RuntimeContextError("app_slug must be nonempty")
        if not isinstance(value["authentication_required"], bool):
            raise RuntimeContextError("authentication_required must be boolean")

        source_dir = Path(_text(value, "source_dir")).resolve(strict=False)
        entrypoint = Path(_text(value, "entrypoint")).resolve(strict=False)
        try:
            entrypoint.relative_to(source_dir)
        except ValueError as exc:
            raise RuntimeContextError("entrypoint is outside source_dir") from exc
        return cls(
            app_id=value["app_id"],
            app_slug=value["app_slug"],
            version=value["version"],
            source_dir=source_dir,
            entrypoint=entrypoint,
            database_path=Path(_text(value, "database_path")),
            authentication_required=value["authentication_required"],
        )

    @classmethod
    def from_environment(cls) -> RuntimeContext:
        path_value = os.environ.get("WALOADER_CONTEXT_FILE", "")
        if not path_value:
            raise RuntimeContextError("WALOADER_CONTEXT_FILE is not set")
        path = Path(path_value)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeContextError(f"cannot load runtime context: {exc}") from exc
        if not isinstance(raw, dict):
            raise RuntimeContextError("runtime context root must be an object")
        return cls.from_mapping(raw)


def _text(value: dict[str, Any], key: str) -> str:
    result = value[key]
    if not isinstance(result, str) or not result:
        raise RuntimeContextError(f"{key} must be nonempty")
    return result
