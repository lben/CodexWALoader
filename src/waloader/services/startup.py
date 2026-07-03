"""Generate optional unprivileged host startup definitions."""

from __future__ import annotations

import plistlib
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from waloader.config import AppConfig


class StartupDefinitionError(ValueError):
    """Raised when a startup-definition target is unsupported."""


@dataclass(frozen=True, slots=True)
class StartupDefinition:
    target: str
    path: Path


class StartupDefinitionService:
    """Write inspectable definitions without installing or enabling them."""

    def __init__(
        self,
        config: AppConfig,
        *,
        config_path: Path | None,
        python_executable: Path | None = None,
        working_directory: Path | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path.resolve() if config_path is not None else None
        self.python_executable = (python_executable or Path(sys.executable)).resolve()
        self.working_directory = (working_directory or Path.cwd()).resolve()
        self.destination = config.paths.data_dir / "startup"

    def generate(self, target: str) -> tuple[StartupDefinition, ...]:
        selected = self._targets(target)
        self.destination.mkdir(parents=True, exist_ok=True)
        result: list[StartupDefinition] = []
        for item in selected:
            if item == "systemd":
                path = self.destination / "waloader.service"
                self._write(path, self._systemd())
            elif item == "windows":
                path = self.destination / "waloader-task.xml"
                self._write(path, self._windows())
            else:
                path = self.destination / "com.waloader.plist"
                self._write_bytes(path, self._launchd())
            result.append(StartupDefinition(item, path))
        return tuple(result)

    @staticmethod
    def _targets(target: str) -> tuple[str, ...]:
        if target == "all":
            return ("systemd", "windows", "launchd")
        if target == "current":
            if sys.platform == "win32":
                return ("windows",)
            if sys.platform == "darwin":
                return ("launchd",)
            return ("systemd",)
        if target not in {"systemd", "windows", "launchd"}:
            raise StartupDefinitionError(f"unsupported startup target: {target}")
        return (target,)

    def _arguments(self) -> tuple[str, ...]:
        result: tuple[str, ...] = ("-m", "waloader", "serve")
        if self.config_path is not None:
            result += ("--config", str(self.config_path))
        return result

    def _systemd(self) -> str:
        command = " ".join(
            _systemd_quote(item)
            for item in (str(self.python_executable), *self._arguments())
        )
        return "\n".join(
            [
                "[Unit]",
                "Description=WALoader application platform",
                "After=network.target",
                "",
                "[Service]",
                "Type=simple",
                f"WorkingDirectory={_systemd_quote(str(self.working_directory))}",
                f"ExecStart={command}",
                "Restart=on-failure",
                "RestartSec=5",
                "",
                "[Install]",
                "WantedBy=default.target",
                "",
            ]
        )

    def _windows(self) -> str:
        namespace = "http://schemas.microsoft.com/windows/2004/02/mit/task"
        ET.register_namespace("", namespace)
        task = ET.Element(f"{{{namespace}}}Task", version="1.4")
        triggers = ET.SubElement(task, f"{{{namespace}}}Triggers")
        logon = ET.SubElement(triggers, f"{{{namespace}}}LogonTrigger")
        ET.SubElement(logon, f"{{{namespace}}}Enabled").text = "true"
        principals = ET.SubElement(task, f"{{{namespace}}}Principals")
        principal = ET.SubElement(principals, f"{{{namespace}}}Principal", id="Author")
        ET.SubElement(principal, f"{{{namespace}}}LogonType").text = "InteractiveToken"
        ET.SubElement(principal, f"{{{namespace}}}RunLevel").text = "LeastPrivilege"
        settings = ET.SubElement(task, f"{{{namespace}}}Settings")
        ET.SubElement(
            settings,
            f"{{{namespace}}}MultipleInstancesPolicy",
        ).text = "IgnoreNew"
        ET.SubElement(
            settings,
            f"{{{namespace}}}ExecutionTimeLimit",
        ).text = "PT0S"
        ET.SubElement(
            settings,
            f"{{{namespace}}}StartWhenAvailable",
        ).text = "true"
        actions = ET.SubElement(task, f"{{{namespace}}}Actions", Context="Author")
        execute = ET.SubElement(actions, f"{{{namespace}}}Exec")
        ET.SubElement(execute, f"{{{namespace}}}Command").text = str(
            self.python_executable
        )
        ET.SubElement(execute, f"{{{namespace}}}Arguments").text = _windows_arguments(
            self._arguments()
        )
        ET.SubElement(execute, f"{{{namespace}}}WorkingDirectory").text = str(
            self.working_directory
        )
        return ET.tostring(task, encoding="unicode", xml_declaration=True) + "\n"

    def _launchd(self) -> bytes:
        log_dir = self.config.paths.logs_dir / "waloader"
        log_dir.mkdir(parents=True, exist_ok=True)
        value = {
            "Label": "com.waloader",
            "ProgramArguments": [
                str(self.python_executable),
                *self._arguments(),
            ],
            "WorkingDirectory": str(self.working_directory),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "StandardOutPath": str(log_dir / "stdout.log"),
            "StandardErrorPath": str(log_dir / "stderr.log"),
        }
        return plistlib.dumps(value, fmt=plistlib.FMT_XML, sort_keys=True)

    @staticmethod
    def _write(path: Path, content: str) -> None:
        StartupDefinitionService._write_bytes(path, content.encode("utf-8"))

    @staticmethod
    def _write_bytes(path: Path, content: bytes) -> None:
        temporary = path.with_suffix(f"{path.suffix}.tmp")
        temporary.write_bytes(content)
        temporary.replace(path)


def _systemd_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _windows_arguments(arguments: tuple[str, ...]) -> str:
    return " ".join(_windows_quote(item) for item in arguments)


def _windows_quote(value: str) -> str:
    if not value or any(character.isspace() or character == '"' for character in value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value
