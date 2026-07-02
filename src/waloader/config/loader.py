"""Minimal TOML configuration loader used by the project foundation."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path("config/waloader.toml")
ALLOWED_MODES = frozenset({"development", "production"})


class ConfigError(ValueError):
    """Raised when configuration cannot be loaded or validated."""


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Effective Stage 0 configuration."""

    mode: str = "development"
    data_dir: Path = Path("data")

    def safe_dict(self) -> dict[str, Any]:
        """Return configuration suitable for diagnostics."""
        return {
            "app": {"mode": self.mode},
            "paths": {"data_dir": str(self.data_dir)},
        }


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            value = tomllib.load(stream)
    except FileNotFoundError as exc:
        raise ConfigError(f"configuration file does not exist: {path}") from exc
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read configuration file {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ConfigError("configuration root must be a TOML table")
    return value


def _table(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a TOML table")
    return value


def _nonempty_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} must be a nonempty string")
    return value.strip()


def load_config(
    path: Path | None = None,
    *,
    environ: dict[str, str] | None = None,
) -> AppConfig:
    """Load defaults, an optional TOML file, and environment overrides."""
    source: dict[str, Any] = {}
    selected = path
    if selected is None and DEFAULT_CONFIG_PATH.is_file():
        selected = DEFAULT_CONFIG_PATH
    if selected is not None:
        source = _read_toml(selected)

    app = _table(source, "app")
    paths = _table(source, "paths")
    environment = os.environ if environ is None else environ

    mode = environment.get("WALOADER_MODE", app.get("mode", "development"))
    mode = _nonempty_text(mode, "app.mode")
    if mode not in ALLOWED_MODES:
        allowed = ", ".join(sorted(ALLOWED_MODES))
        raise ConfigError(f"app.mode must be one of: {allowed}")

    data_dir_value = environment.get(
        "WALOADER_DATA_DIR",
        paths.get("data_dir", "data"),
    )
    data_dir = Path(_nonempty_text(data_dir_value, "paths.data_dir")).expanduser()

    return AppConfig(mode=mode, data_dir=data_dir)
