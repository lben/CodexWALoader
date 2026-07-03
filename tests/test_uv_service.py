from __future__ import annotations

import subprocess
import zipfile
from pathlib import Path

import pytest

from waloader.config import load_config
from waloader.platform import current_platform
from waloader.services.uv import (
    CommandResult,
    CommandRunner,
    UvError,
    UvService,
    redact_text,
)


class RecordingRunner(CommandRunner):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[list[str], Path, dict[str, str]]] = []

    def run(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout: float,
    ) -> CommandResult:
        del timeout
        self.calls.append((command, cwd, env))
        if len(command) > 1 and command[1] == "venv":
            environment = Path(command[2])
            (environment / "bin").mkdir(parents=True)
            (environment / "bin/python").touch()
        if len(command) > 1 and command[1] == "lock":
            (cwd / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        if len(command) > 1 and command[1] == "build":
            output = Path(command[command.index("--out-dir") + 1])
            output.mkdir(parents=True, exist_ok=True)
            (output / "waloader_sdk-0.1.0-py3-none-any.whl").touch()
        return CommandResult(tuple(command), 0, "", "")


def test_uv_environment_preflight_and_redaction(tmp_path: Path) -> None:
    protected = tmp_path / "private" / "uv.toml"
    config = load_config(
        environ={
            "WALOADER_UV_CONFIG_FILE": str(protected),
            "WALOADER_UV_CACHE_DIR": str(tmp_path / "cache"),
        }
    )
    service = UvService(config, current_platform())
    environment = service.environment({"EXISTING": "yes"})
    assert environment["EXISTING"] == "yes"
    assert environment["UV_CONFIG_FILE"] == str(protected)
    assert environment["UV_CACHE_DIR"] == str(tmp_path / "cache")
    assert service.preflight_command()[-2:] == [
        "--python",
        config.executables.python_binary,
    ]
    redacted = redact_text("https://user:password@example.test/a?token=secret&safe=yes")
    assert "password" not in redacted
    assert "secret" not in redacted
    assert "[REDACTED]" in redacted
    assignment = redact_text(
        "password: plain-text token = another api_key='third' safe=yes"
    )
    assert "plain-text" not in assignment
    assert "another" not in assignment
    assert "third" not in assignment
    assert "safe=yes" in assignment


def test_candidate_command_order_and_immutable_source(tmp_path: Path) -> None:
    source = tmp_path / "immutable-source"
    (source / "tests").mkdir(parents=True)
    (source / "app.py").write_text("pass\n", encoding="utf-8")
    (source / "tests/test_app.py").write_text(
        "def test_app(): assert True\n",
        encoding="utf-8",
    )
    (source / "pyproject.toml").write_text(
        '[project]\nname="sample"\nversion="0.1.0"\n',
        encoding="utf-8",
    )
    runner = RecordingRunner()
    service = UvService(load_config(environ={}), current_platform(), runner=runner)
    sdk_project = tmp_path / "sdk"
    sdk_project.mkdir()
    prepared = service.prepare_candidate(
        source_dir=source,
        environment_dir=tmp_path / "runtime" / ".venv",
        sdk_project_dir=sdk_project,
    )
    operations = [
        command[1] if command[0] == "uv" else "pytest"
        for command, _cwd, _env in runner.calls
    ]
    assert operations == ["venv", "lock", "sync", "build", "pip", "pytest"]
    assert prepared.lock_generated
    assert prepared.tests_run
    assert not (source / "uv.lock").exists()
    assert (prepared.working_source_dir / "uv.lock").is_file()


def test_candidate_reuses_valid_prebuilt_sdk_wheel(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("pass\n", encoding="utf-8")
    sdk = tmp_path / "sdk"
    distribution = sdk / "dist" / "waloader_sdk-0.1.0-py3-none-any.whl"
    distribution.parent.mkdir(parents=True)
    with zipfile.ZipFile(distribution, "w") as archive:
        archive.writestr(
            "waloader_sdk/__init__.py",
            'SDK_VERSION = "0.1"\n',
        )
        archive.writestr(
            "waloader_sdk-0.1.0.dist-info/METADATA",
            "Metadata-Version: 2.4\nName: waloader-sdk\nVersion: 0.1.0\n",
        )
    runner = RecordingRunner()
    prepared = UvService(
        load_config(environ={}),
        current_platform(),
        runner=runner,
    ).prepare_candidate(
        source_dir=source,
        environment_dir=tmp_path / "runtime/.venv",
        sdk_project_dir=sdk,
        run_tests=False,
    )
    operations = [command[1] for command, _cwd, _env in runner.calls]
    assert operations == ["venv", "pip"]
    assert not any(command[1] == "build" for command, _cwd, _env in runner.calls)
    assert (prepared.environment_dir.parent / "sdk-dist" / distribution.name).is_file()


def test_candidate_rejects_incompatible_prebuilt_sdk_wheel(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("pass\n", encoding="utf-8")
    sdk = tmp_path / "sdk"
    distribution = sdk / "dist" / "waloader_sdk-0.1.0-py3-none-any.whl"
    distribution.parent.mkdir(parents=True)
    with zipfile.ZipFile(distribution, "w") as archive:
        archive.writestr(
            "waloader_sdk/__init__.py",
            'SDK_VERSION = "9.9"\n',
        )
        archive.writestr(
            "waloader_sdk-0.1.0.dist-info/METADATA",
            "Metadata-Version: 2.4\nName: waloader-sdk\nVersion: 0.1.0\n",
        )
    service = UvService(
        load_config(environ={}),
        current_platform(),
        runner=RecordingRunner(),
    )
    with pytest.raises(UvError, match="incompatible"):
        service.prepare_candidate(
            source_dir=source,
            environment_dir=tmp_path / "runtime/.venv",
            sdk_project_dir=sdk,
            run_tests=False,
        )


def test_command_failure_is_redacted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def complete(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr="https://user:password@example.test/?token=secret",
        )

    monkeypatch.setattr(subprocess, "run", complete)
    with pytest.raises(UvError) as error:
        CommandRunner().run(
            ["uv", "test"],
            cwd=tmp_path,
            env={},
            timeout=1,
        )
    assert "password" not in str(error.value)
    assert "secret" not in str(error.value)
