from __future__ import annotations

import plistlib
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from waloader.config import load_config
from waloader.paths import ensure_owned_directories
from waloader.services.startup import (
    StartupDefinitionError,
    StartupDefinitionService,
)


def test_generates_portable_user_startup_definitions_with_quoted_paths(
    tmp_path: Path,
) -> None:
    data = tmp_path / "state with spaces"
    config_path = tmp_path / "config with spaces.toml"
    config = load_config(environ={"WALOADER_DATA_DIR": str(data)})
    ensure_owned_directories(config.paths)
    service = StartupDefinitionService(
        config,
        config_path=config_path,
        python_executable=tmp_path / "Python Dir/python",
        working_directory=tmp_path / "Working Dir",
    )
    definitions = service.generate("all")
    assert tuple(item.target for item in definitions) == (
        "systemd",
        "windows",
        "launchd",
    )

    systemd = definitions[0].path.read_text(encoding="utf-8")
    assert 'ExecStart="' in systemd
    assert '"--config"' in systemd
    assert str(config_path.resolve()) in systemd
    assert "WantedBy=default.target" in systemd

    windows_root = ET.parse(definitions[1].path).getroot()
    namespace = {"task": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    arguments = windows_root.find(".//task:Arguments", namespace)
    run_level = windows_root.find(".//task:RunLevel", namespace)
    assert arguments is not None
    assert f'"{config_path.resolve()}"' in str(arguments.text)
    assert run_level is not None and run_level.text == "LeastPrivilege"

    launchd = plistlib.loads(definitions[2].path.read_bytes())
    assert launchd["Label"] == "com.waloader"
    assert launchd["ProgramArguments"][-1] == str(config_path.resolve())
    assert launchd["RunAtLoad"] is True


def test_rejects_unknown_startup_target(tmp_path: Path) -> None:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    service = StartupDefinitionService(config, config_path=None)
    with pytest.raises(StartupDefinitionError, match="unsupported"):
        service.generate("cron")
