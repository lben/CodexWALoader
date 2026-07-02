from __future__ import annotations

from pathlib import Path

import pytest

from waloader.config import ConfigError, load_config


def test_defaults() -> None:
    config = load_config(environ={})
    assert config.mode == "development"
    assert config.data_dir == Path("data")


def test_toml_and_environment_precedence(tmp_path: Path) -> None:
    path = tmp_path / "waloader.toml"
    path.write_text(
        '[app]\nmode = "production"\n[paths]\ndata_dir = "from file"\n',
        encoding="utf-8",
    )

    config = load_config(
        path,
        environ={"WALOADER_DATA_DIR": "from environment"},
    )

    assert config.mode == "production"
    assert config.data_dir == Path("from environment")


@pytest.mark.parametrize("mode", ["", "test", "PRODUCTION"])
def test_invalid_mode(mode: str) -> None:
    with pytest.raises(ConfigError, match=r"app\.mode"):
        load_config(environ={"WALOADER_MODE": mode})


def test_invalid_table(tmp_path: Path) -> None:
    path = tmp_path / "waloader.toml"
    path.write_text('app = "development"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="app must be a TOML table"):
        load_config(path, environ={})
