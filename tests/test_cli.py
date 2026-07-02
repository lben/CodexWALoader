from __future__ import annotations

import json
from pathlib import Path

from waloader.cli import main


def test_version_command(capsys: object) -> None:
    assert main(["version"]) == 0
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert output.startswith("WALoader ")


def test_config_validate_uses_defaults(capsys: object) -> None:
    assert main(["config", "validate"]) == 0
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert output == "Configuration is valid.\n"


def test_config_show_is_json(capsys: object) -> None:
    assert main(["config", "show"]) == 0
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert json.loads(output)["app"]["mode"] == "development"


def test_missing_explicit_config_is_error(
    tmp_path: Path,
    capsys: object,
) -> None:
    missing = tmp_path / "missing.toml"
    assert main(["config", "validate", "--config", str(missing)]) == 2
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "Configuration error:" in output
    assert str(missing) in output
