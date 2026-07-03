"""Redacted uv command construction and candidate environment preparation."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path

from waloader.config import AppConfig
from waloader.platform import PlatformAdapter

_CREDENTIAL_URL = re.compile(r"(?P<scheme>https?://)[^/@\s]+@")
_SECRET_QUERY = re.compile(r"(?i)(token|password|passwd|secret|api[_-]?key)=([^&\s]+)")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(token|password|passwd|secret|api[_-]?key)\s*[:=]\s*"
    r"(?!\[REDACTED\])([^\s,;&]+)"
)
_SDK_CONTRACT = 'SDK_VERSION = "0.1"'


class UvError(RuntimeError):
    """Raised when a redacted uv or candidate-test command fails."""


@dataclass(frozen=True, slots=True)
class CommandResult:
    command: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True, slots=True)
class PreparedEnvironment:
    environment_dir: Path
    python: Path
    working_source_dir: Path
    lock_generated: bool
    tests_run: bool
    results: tuple[CommandResult, ...]


class CommandRunner:
    """Argument-vector subprocess runner with bounded captured diagnostics."""

    def __init__(self, *, output_limit: int = 200_000) -> None:
        self.output_limit = output_limit

    def run(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout: float,
    ) -> CommandResult:
        try:
            completed = subprocess.run(
                command,
                cwd=cwd,
                env=env,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            safe_command = tuple(redact_text(part) for part in command)
            raise UvError(
                f"command could not complete: {' '.join(safe_command)}: {exc}"
            ) from exc
        result = CommandResult(
            command=tuple(redact_text(part) for part in command),
            returncode=completed.returncode,
            stdout=redact_text(completed.stdout[-self.output_limit :]),
            stderr=redact_text(completed.stderr[-self.output_limit :]),
        )
        if result.returncode:
            detail = result.stderr or result.stdout or "no command output"
            raise UvError(
                f"command failed ({result.returncode}): "
                f"{' '.join(result.command)}\n{detail}"
            )
        return result


class UvService:
    """Use one operator-configured uv environment for every operation."""

    def __init__(
        self,
        config: AppConfig,
        platform: PlatformAdapter,
        *,
        runner: CommandRunner | None = None,
    ) -> None:
        self.config = config
        self.platform = platform
        self.runner = runner or CommandRunner()

    def environment(
        self,
        parent: dict[str, str] | None = None,
    ) -> dict[str, str]:
        env = dict(os.environ if parent is None else parent)
        uv = self.config.uv
        if uv.config_file:
            env["UV_CONFIG_FILE"] = uv.config_file
        env["UV_CACHE_DIR"] = str(uv.cache_dir)
        env["UV_SYSTEM_CERTS"] = "true" if uv.system_certs else "false"
        if uv.ssl_cert_file:
            env["SSL_CERT_FILE"] = uv.ssl_cert_file
        if uv.ssl_cert_dir:
            env["SSL_CERT_DIR"] = uv.ssl_cert_dir
        if uv.allow_insecure_hosts:
            env["UV_INSECURE_HOST"] = " ".join(uv.allow_insecure_hosts)
        return env

    def preflight_command(self) -> list[str]:
        return [
            self.config.executables.uv_binary,
            "pip",
            "install",
            "--dry-run",
            *self.config.uv.preflight_packages,
            "--python",
            self.config.executables.python_binary,
        ]

    def preflight(self, *, timeout: float = 120) -> CommandResult:
        return self.runner.run(
            self.preflight_command(),
            cwd=Path.cwd(),
            env=self.environment(),
            timeout=timeout,
        )

    def prepare_candidate(
        self,
        *,
        source_dir: Path,
        environment_dir: Path,
        sdk_project_dir: Path,
        run_tests: bool = True,
        timeout: float = 600,
    ) -> PreparedEnvironment:
        """Create, lock, sync, install SDK, then run candidate tests."""
        uv_binary = self.config.executables.uv_binary
        base_env = self.environment()
        results: list[CommandResult] = []
        working_source = environment_dir.parent / "build-source"
        if working_source.exists():
            raise UvError(f"candidate build source already exists: {working_source}")
        working_source.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source_dir, working_source)
        results.append(
            self.runner.run(
                [
                    uv_binary,
                    "venv",
                    str(environment_dir),
                    "--python",
                    self.config.executables.python_binary,
                ],
                cwd=working_source,
                env=base_env,
                timeout=timeout,
            )
        )
        child_python = self.platform.virtualenv_python(environment_dir)

        pyproject = working_source / "pyproject.toml"
        lock = working_source / "uv.lock"
        lock_generated = False
        project_env = dict(base_env)
        project_env["UV_PROJECT_ENVIRONMENT"] = str(environment_dir)
        if pyproject.is_file():
            if not lock.is_file():
                results.append(
                    self.runner.run(
                        [uv_binary, "lock", "--project", str(working_source)],
                        cwd=working_source,
                        env=project_env,
                        timeout=timeout,
                    )
                )
                lock_generated = True
            results.append(
                self.runner.run(
                    [
                        uv_binary,
                        "sync",
                        "--project",
                        str(working_source),
                        "--python",
                        self.config.executables.python_binary,
                        "--locked",
                    ],
                    cwd=working_source,
                    env=project_env,
                    timeout=timeout,
                )
            )

        sdk_dist = environment_dir.parent / "sdk-dist"
        prebuilt = sorted((sdk_project_dir / "dist").glob("waloader_sdk-*.whl"))
        if prebuilt:
            source_wheel = prebuilt[-1]
            _validate_sdk_wheel(source_wheel)
            sdk_dist.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_wheel, sdk_dist / source_wheel.name)
        else:
            results.append(
                self.runner.run(
                    [
                        uv_binary,
                        "build",
                        "--project",
                        str(sdk_project_dir),
                        "--wheel",
                        "--out-dir",
                        str(sdk_dist),
                    ],
                    cwd=sdk_project_dir,
                    env=base_env,
                    timeout=timeout,
                )
            )
        wheels = sorted(sdk_dist.glob("waloader_sdk-*.whl"))
        if not wheels:
            raise UvError("SDK build produced no wheel")
        install = [
            uv_binary,
            "pip",
            "install",
            "--python",
            str(child_python),
            str(wheels[-1]),
        ]
        tests_dir = working_source / "tests"
        tests_run = run_tests and tests_dir.is_dir()
        if tests_run:
            install.append("pytest")
        results.append(
            self.runner.run(
                install,
                cwd=working_source,
                env=base_env,
                timeout=timeout,
            )
        )
        if tests_run:
            results.append(
                self.runner.run(
                    [str(child_python), "-m", "pytest", str(tests_dir)],
                    cwd=working_source,
                    env=base_env,
                    timeout=timeout,
                )
            )
        return PreparedEnvironment(
            environment_dir=environment_dir,
            python=child_python,
            working_source_dir=working_source,
            lock_generated=lock_generated,
            tests_run=tests_run,
            results=tuple(results),
        )


def redact_text(value: str) -> str:
    """Remove common URL credentials and secret query values."""
    result = _CREDENTIAL_URL.sub(r"\g<scheme>[REDACTED]@", value)
    result = _SECRET_QUERY.sub(r"\1=[REDACTED]", result)
    return _SECRET_ASSIGNMENT.sub(r"\1=[REDACTED]", result)


def _validate_sdk_wheel(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            if archive.testzip() is not None:
                raise UvError("prebuilt SDK wheel contains corrupt members")
            source = archive.read("waloader_sdk/__init__.py").decode("utf-8")
            metadata_names = [
                name
                for name in archive.namelist()
                if name.endswith(".dist-info/METADATA")
            ]
            if len(metadata_names) != 1:
                raise UvError("prebuilt SDK wheel metadata is missing or ambiguous")
            metadata = archive.read(metadata_names[0]).decode(
                "utf-8",
                errors="replace",
            )
    except (OSError, KeyError, UnicodeDecodeError, zipfile.BadZipFile) as exc:
        raise UvError(f"prebuilt SDK wheel is invalid: {exc}") from exc
    if "Name: waloader-sdk\n" not in metadata or _SDK_CONTRACT not in source:
        raise UvError("prebuilt SDK wheel is incompatible with SDK contract 0.1")
