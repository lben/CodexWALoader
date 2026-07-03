"""Strict TOML configuration with portable derived defaults."""

from __future__ import annotations

import os
import re
import tomllib
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

DEFAULT_CONFIG_PATH = Path("config/waloader.toml")
ALLOWED_MODES = frozenset({"development", "production"})
ALLOWED_DATASET_EXTENSIONS = frozenset({".csv", ".xlsx", ".xls", ".parquet"})
_HOST = re.compile(
    r"^(?:localhost|(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)"
    r"(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*"
    r"|(?:\d{1,3}\.){3}\d{1,3})$"
)

_ALLOWED_KEYS: dict[str, frozenset[str]] = {
    "app": frozenset({"mode", "public_base_url"}),
    "paths": frozenset({"data_dir"}),
    "executables": frozenset({"python_binary", "uv_binary", "caddy_binary"}),
    "uv": frozenset(
        {
            "config_file",
            "cache_dir",
            "system_certs",
            "ssl_cert_file",
            "ssl_cert_dir",
            "allow_insecure_hosts",
            "preflight_packages",
        }
    ),
    "ports": frozenset(
        {"waloader_port", "child_app_start", "child_app_end", "caddy_public_port"}
    ),
    "caddy": frozenset({"enabled", "public_host"}),
    "uploads": frozenset(
        {
            "max_markdown_bundle_mb",
            "max_bundle_text_files",
            "max_bundle_text_file_mb",
            "max_bundle_text_total_mb",
            "max_bundle_attachments",
            "max_bundle_attachment_mb",
            "max_bundle_attachment_total_mb",
            "max_dataset_file_mb",
            "allowed_dataset_extensions",
            "default_excel_sheet_name",
        }
    ),
    "archives": frozenset({"max_archive_mb", "max_files", "max_record_rows"}),
    "dependencies_policy": frozenset(
        {
            "allow_app_dependencies",
            "allow_direct_url_dependencies",
            "allow_vcs_dependencies",
            "allow_path_dependencies",
            "require_admin_approval_for_new_dependencies",
        }
    ),
    "health": frozenset(
        {
            "interval_seconds",
            "timeout_seconds",
            "failure_threshold",
            "production_grace_seconds",
        }
    ),
    "retention": frozenset(
        {
            "backup_days",
            "factory_reset_backup_days",
            "log_days",
            "deleted_app_days",
            "backup_interval_hours",
        }
    ),
    "notifications": frozenset(
        {"enabled", "sender_email", "cooldown_minutes", "adapter"}
    ),
    "runtime": frozenset(
        {
            "stop_timeout_seconds",
            "command_poll_seconds",
            "command_timeout_seconds",
            "controller_lease_seconds",
            "auto_resume_after_restart",
        }
    ),
    "security": frozenset({"session_hours", "login_attempts", "login_window_minutes"}),
}

DYNAMIC_OVERRIDES = frozenset(
    {
        "caddy.enabled",
        "caddy.public_host",
        "health.interval_seconds",
        "health.timeout_seconds",
        "health.failure_threshold",
        "notifications.enabled",
        "notifications.cooldown_minutes",
        "retention.backup_days",
        "retention.factory_reset_backup_days",
        "retention.log_days",
        "retention.deleted_app_days",
    }
)


class ConfigError(ValueError):
    """Raised when configuration cannot be loaded or validated."""


@dataclass(frozen=True, slots=True)
class PathsConfig:
    """Mutable state root and all portable derived paths."""

    data_dir: Path

    @property
    def database_path(self) -> Path:
        return self.data_dir / "waloader.db"

    @property
    def apps_dir(self) -> Path:
        return self.data_dir / "apps"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def uv_cache_dir(self) -> Path:
        return self.data_dir / "uv-cache"

    @property
    def caddy_config_path(self) -> Path:
        return self.data_dir / "caddy" / "Caddyfile"

    @property
    def caddy_logs_dir(self) -> Path:
        return self.logs_dir / "caddy"

    @property
    def attachments_dir(self) -> Path:
        return self.data_dir / "attachments"

    @property
    def deleted_apps_dir(self) -> Path:
        return self.data_dir / "deleted-apps"

    def directories(self) -> tuple[Path, ...]:
        """Return directories WALoader owns and may create."""
        return (
            self.data_dir,
            self.apps_dir,
            self.logs_dir,
            self.backups_dir,
            self.uploads_dir,
            self.tmp_dir,
            self.uv_cache_dir,
            self.caddy_config_path.parent,
            self.caddy_logs_dir,
            self.attachments_dir,
            self.deleted_apps_dir,
        )


@dataclass(frozen=True, slots=True)
class ExecutablesConfig:
    python_binary: str
    uv_binary: str
    caddy_binary: str


@dataclass(frozen=True, slots=True)
class UvConfig:
    config_file: str
    cache_dir: Path
    system_certs: bool
    ssl_cert_file: str
    ssl_cert_dir: str
    allow_insecure_hosts: tuple[str, ...]
    preflight_packages: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PortsConfig:
    waloader_port: int
    child_app_start: int
    child_app_end: int
    caddy_public_port: int


@dataclass(frozen=True, slots=True)
class CaddyConfig:
    enabled: bool
    public_host: str


@dataclass(frozen=True, slots=True)
class UploadsConfig:
    max_markdown_bundle_mb: int
    max_bundle_text_files: int
    max_bundle_text_file_mb: int
    max_bundle_text_total_mb: int
    max_bundle_attachments: int
    max_bundle_attachment_mb: int
    max_bundle_attachment_total_mb: int
    max_dataset_file_mb: int
    allowed_dataset_extensions: tuple[str, ...]
    default_excel_sheet_name: str


@dataclass(frozen=True, slots=True)
class ArchivesConfig:
    max_archive_mb: int
    max_files: int
    max_record_rows: int


@dataclass(frozen=True, slots=True)
class DependencyPolicyConfig:
    allow_app_dependencies: bool
    allow_direct_url_dependencies: bool
    allow_vcs_dependencies: bool
    allow_path_dependencies: bool
    require_admin_approval_for_new_dependencies: bool


@dataclass(frozen=True, slots=True)
class HealthConfig:
    interval_seconds: float
    timeout_seconds: float
    failure_threshold: int
    production_grace_seconds: int


@dataclass(frozen=True, slots=True)
class RetentionConfig:
    backup_days: int
    factory_reset_backup_days: int
    log_days: int
    deleted_app_days: int
    backup_interval_hours: int


@dataclass(frozen=True, slots=True)
class NotificationsConfig:
    enabled: bool
    sender_email: str
    cooldown_minutes: int
    adapter: str


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    stop_timeout_seconds: float
    command_poll_seconds: float
    command_timeout_seconds: float
    controller_lease_seconds: int
    auto_resume_after_restart: bool


@dataclass(frozen=True, slots=True)
class SecurityConfig:
    session_hours: int
    login_attempts: int
    login_window_minutes: int


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Complete effective WALoader configuration."""

    mode: str
    public_base_url: str
    paths: PathsConfig
    executables: ExecutablesConfig
    uv: UvConfig
    ports: PortsConfig
    caddy: CaddyConfig
    uploads: UploadsConfig
    archives: ArchivesConfig
    dependencies_policy: DependencyPolicyConfig
    health: HealthConfig
    retention: RetentionConfig
    notifications: NotificationsConfig
    runtime: RuntimeConfig
    security: SecurityConfig

    @property
    def data_dir(self) -> Path:
        """Compatibility alias for the root path."""
        return self.paths.data_dir

    def safe_dict(self) -> dict[str, Any]:
        """Return nonsecret configuration suitable for diagnostics."""
        value = asdict(self)
        value["app"] = {
            "mode": value.pop("mode"),
            "public_base_url": value.pop("public_base_url"),
        }
        value["paths"] = {
            "data_dir": str(self.paths.data_dir),
            "database_path": str(self.paths.database_path),
            "apps_dir": str(self.paths.apps_dir),
            "logs_dir": str(self.paths.logs_dir),
            "backups_dir": str(self.paths.backups_dir),
            "uploads_dir": str(self.paths.uploads_dir),
            "tmp_dir": str(self.paths.tmp_dir),
            "uv_cache_dir": str(self.paths.uv_cache_dir),
            "caddy_config_path": str(self.paths.caddy_config_path),
            "caddy_logs_dir": str(self.paths.caddy_logs_dir),
            "attachments_dir": str(self.paths.attachments_dir),
            "deleted_apps_dir": str(self.paths.deleted_apps_dir),
        }
        value["uv"]["cache_dir"] = str(self.uv.cache_dir)
        return value


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            value = tomllib.load(stream)
    except FileNotFoundError as exc:
        raise ConfigError(f"configuration file does not exist: {path}") from exc
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read configuration file {path}: {exc}") from exc
    return value


def _validate_known_keys(data: dict[str, Any]) -> None:
    unknown_sections = set(data) - set(_ALLOWED_KEYS)
    if unknown_sections:
        names = ", ".join(sorted(unknown_sections))
        raise ConfigError(f"unknown configuration section(s): {names}")
    for section, value in data.items():
        if not isinstance(value, dict):
            raise ConfigError(f"{section} must be a TOML table")
        unknown_keys = set(value) - set(_ALLOWED_KEYS[section])
        if unknown_keys:
            names = ", ".join(f"{section}.{key}" for key in sorted(unknown_keys))
            raise ConfigError(f"unknown configuration setting(s): {names}")


def _table(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a TOML table")
    return value


def _text(value: object, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{name} must be a string")
    result = value.strip()
    if not allow_empty and not result:
        raise ConfigError(f"{name} must be a nonempty string")
    return result


def _bool(value: object, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    raise ConfigError(f"{name} must be true or false")


def _int(
    value: object, name: str, *, minimum: int = 1, maximum: int | None = None
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        suffix = f" through {maximum}" if maximum is not None else " or greater"
        raise ConfigError(f"{name} must be {minimum}{suffix}")
    return value


def _float(value: object, name: str, *, minimum: float = 0.01) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number")
    result = float(value)
    if result < minimum:
        raise ConfigError(f"{name} must be at least {minimum}")
    return result


def _strings(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{name} must be an array of strings")
    return tuple(item.strip() for item in value if item.strip())


def _public_url(value: object) -> str:
    result = _text(value, "app.public_base_url", allow_empty=True)
    if not result:
        return ""
    try:
        parsed = urlsplit(result)
    except ValueError as exc:
        raise ConfigError(f"app.public_base_url is invalid: {exc}") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ConfigError(
            "app.public_base_url must be an HTTP(S) URL without credentials, "
            "query, or fragment"
        )
    return result.rstrip("/")


def _public_host(value: object) -> str:
    result = _text(value, "caddy.public_host")
    if _HOST.fullmatch(result) is None:
        raise ConfigError(
            "caddy.public_host must be localhost, an IPv4 address, or a DNS name"
        )
    if (
        result.count(".") == 3
        and all(part.isdigit() for part in result.split("."))
        and any(int(part) > 255 for part in result.split("."))
    ):
        raise ConfigError("caddy.public_host contains an invalid IPv4 address")
    return result


def _set_override(data: dict[str, Any], dotted: str, value: object) -> None:
    section, key = dotted.split(".", 1)
    current = data.setdefault(section, {})
    if not isinstance(current, dict):
        raise ConfigError(f"{section} must be a TOML table")
    current[key] = value


def _apply_environment(data: dict[str, Any], environ: dict[str, str]) -> None:
    mapping = {
        "WALOADER_MODE": "app.mode",
        "WALOADER_PUBLIC_BASE_URL": "app.public_base_url",
        "WALOADER_DATA_DIR": "paths.data_dir",
        "WALOADER_PYTHON_BINARY": "executables.python_binary",
        "WALOADER_UV_BINARY": "executables.uv_binary",
        "WALOADER_CADDY_BINARY": "executables.caddy_binary",
        "WALOADER_UV_CONFIG_FILE": "uv.config_file",
        "WALOADER_UV_CACHE_DIR": "uv.cache_dir",
        "WALOADER_UV_SYSTEM_CERTS": "uv.system_certs",
        "WALOADER_CADDY_ENABLED": "caddy.enabled",
        "WALOADER_CADDY_PUBLIC_HOST": "caddy.public_host",
        "WALOADER_FACTORY_RESET_BACKUP_DAYS": ("retention.factory_reset_backup_days"),
    }
    for environment_name, dotted in mapping.items():
        if environment_name in environ:
            value: object = environ[environment_name]
            if environment_name == "WALOADER_FACTORY_RESET_BACKUP_DAYS":
                with suppress(ValueError):
                    value = int(environ[environment_name])
            _set_override(data, dotted, value)


def load_config(
    path: Path | None = None,
    *,
    environ: dict[str, str] | None = None,
    database_overrides: dict[str, object] | None = None,
) -> AppConfig:
    """Load defaults, TOML, environment, then permitted database overrides."""
    selected = path
    if selected is None and DEFAULT_CONFIG_PATH.is_file():
        selected = DEFAULT_CONFIG_PATH
    source = _read_toml(selected) if selected is not None else {}
    _validate_known_keys(source)

    environment = dict(os.environ if environ is None else environ)
    _apply_environment(source, environment)
    for dotted, value in (database_overrides or {}).items():
        if dotted not in DYNAMIC_OVERRIDES:
            raise ConfigError(f"setting is not dynamically mutable: {dotted}")
        _set_override(source, dotted, value)
    _validate_known_keys(source)

    app = _table(source, "app")
    paths = _table(source, "paths")
    executables = _table(source, "executables")
    uv = _table(source, "uv")
    ports = _table(source, "ports")
    caddy = _table(source, "caddy")
    uploads = _table(source, "uploads")
    archives = _table(source, "archives")
    policy = _table(source, "dependencies_policy")
    health = _table(source, "health")
    retention = _table(source, "retention")
    notifications = _table(source, "notifications")
    runtime = _table(source, "runtime")
    security = _table(source, "security")

    mode = _text(app.get("mode", "development"), "app.mode")
    if mode not in ALLOWED_MODES:
        allowed = ", ".join(sorted(ALLOWED_MODES))
        raise ConfigError(f"app.mode must be one of: {allowed}")
    public_base_url = _public_url(app.get("public_base_url", ""))
    data_dir = Path(_text(paths.get("data_dir", "data"), "paths.data_dir")).expanduser()
    paths_config = PathsConfig(data_dir=data_dir)

    uv_cache_value = uv.get("cache_dir", str(paths_config.uv_cache_dir))
    uv_cache_dir = Path(_text(uv_cache_value, "uv.cache_dir")).expanduser()

    extensions = _strings(
        uploads.get(
            "allowed_dataset_extensions",
            [".csv", ".xlsx", ".xls", ".parquet"],
        ),
        "uploads.allowed_dataset_extensions",
    )
    normalized_extensions = tuple(item.lower() for item in extensions)
    invalid_extensions = set(normalized_extensions) - set(ALLOWED_DATASET_EXTENSIONS)
    if invalid_extensions:
        names = ", ".join(sorted(invalid_extensions))
        raise ConfigError(f"unsupported dataset extension(s): {names}")

    ports_config = PortsConfig(
        waloader_port=_int(
            ports.get("waloader_port", 8501),
            "ports.waloader_port",
            maximum=65535,
        ),
        child_app_start=_int(
            ports.get("child_app_start", 8601),
            "ports.child_app_start",
            maximum=65535,
        ),
        child_app_end=_int(
            ports.get("child_app_end", 8999),
            "ports.child_app_end",
            maximum=65535,
        ),
        caddy_public_port=_int(
            ports.get("caddy_public_port", 8080),
            "ports.caddy_public_port",
            maximum=65535,
        ),
    )
    if ports_config.child_app_start > ports_config.child_app_end:
        raise ConfigError("ports.child_app_start must not exceed child_app_end")
    if ports_config.waloader_port in range(
        ports_config.child_app_start,
        ports_config.child_app_end + 1,
    ):
        raise ConfigError("ports.waloader_port must be outside the child app range")

    notifications_enabled = _bool(
        notifications.get("enabled", False),
        "notifications.enabled",
    )
    notifications_sender = _text(
        notifications.get("sender_email", ""),
        "notifications.sender_email",
        allow_empty=True,
    )
    notifications_adapter = _text(
        notifications.get("adapter", "null"),
        "notifications.adapter",
    )
    if notifications_adapter not in {"null", "corporate"}:
        raise ConfigError("notifications.adapter must be one of: corporate, null")
    if (
        notifications_enabled
        and notifications_adapter == "corporate"
        and not notifications_sender
    ):
        raise ConfigError(
            "notifications.sender_email is required for the corporate adapter"
        )

    return AppConfig(
        mode=mode,
        public_base_url=public_base_url,
        paths=paths_config,
        executables=ExecutablesConfig(
            python_binary=_text(
                executables.get("python_binary", "python"),
                "executables.python_binary",
            ),
            uv_binary=_text(
                executables.get("uv_binary", "uv"), "executables.uv_binary"
            ),
            caddy_binary=_text(
                executables.get("caddy_binary", "caddy"),
                "executables.caddy_binary",
            ),
        ),
        uv=UvConfig(
            config_file=_text(
                uv.get("config_file", ""),
                "uv.config_file",
                allow_empty=True,
            ),
            cache_dir=uv_cache_dir,
            system_certs=_bool(uv.get("system_certs", True), "uv.system_certs"),
            ssl_cert_file=_text(
                uv.get("ssl_cert_file", ""),
                "uv.ssl_cert_file",
                allow_empty=True,
            ),
            ssl_cert_dir=_text(
                uv.get("ssl_cert_dir", ""),
                "uv.ssl_cert_dir",
                allow_empty=True,
            ),
            allow_insecure_hosts=_strings(
                uv.get("allow_insecure_hosts", []),
                "uv.allow_insecure_hosts",
            ),
            preflight_packages=_strings(
                uv.get("preflight_packages", ["pandas"]),
                "uv.preflight_packages",
            ),
        ),
        ports=ports_config,
        caddy=CaddyConfig(
            enabled=_bool(caddy.get("enabled", False), "caddy.enabled"),
            public_host=_public_host(caddy.get("public_host", "localhost")),
        ),
        uploads=UploadsConfig(
            max_markdown_bundle_mb=_int(
                uploads.get("max_markdown_bundle_mb", 10),
                "uploads.max_markdown_bundle_mb",
            ),
            max_bundle_text_files=_int(
                uploads.get("max_bundle_text_files", 500),
                "uploads.max_bundle_text_files",
            ),
            max_bundle_text_file_mb=_int(
                uploads.get("max_bundle_text_file_mb", 2),
                "uploads.max_bundle_text_file_mb",
            ),
            max_bundle_text_total_mb=_int(
                uploads.get("max_bundle_text_total_mb", 25),
                "uploads.max_bundle_text_total_mb",
            ),
            max_bundle_attachments=_int(
                uploads.get("max_bundle_attachments", 50),
                "uploads.max_bundle_attachments",
            ),
            max_bundle_attachment_mb=_int(
                uploads.get("max_bundle_attachment_mb", 100),
                "uploads.max_bundle_attachment_mb",
            ),
            max_bundle_attachment_total_mb=_int(
                uploads.get("max_bundle_attachment_total_mb", 500),
                "uploads.max_bundle_attachment_total_mb",
            ),
            max_dataset_file_mb=_int(
                uploads.get("max_dataset_file_mb", 250),
                "uploads.max_dataset_file_mb",
            ),
            allowed_dataset_extensions=normalized_extensions,
            default_excel_sheet_name=_text(
                uploads.get("default_excel_sheet_name", "Sheet1"),
                "uploads.default_excel_sheet_name",
            ),
        ),
        archives=ArchivesConfig(
            max_archive_mb=_int(
                archives.get("max_archive_mb", 10_240),
                "archives.max_archive_mb",
            ),
            max_files=_int(
                archives.get("max_files", 100_000),
                "archives.max_files",
            ),
            max_record_rows=_int(
                archives.get("max_record_rows", 1_000_000),
                "archives.max_record_rows",
            ),
        ),
        dependencies_policy=DependencyPolicyConfig(
            allow_app_dependencies=_bool(
                policy.get("allow_app_dependencies", True),
                "dependencies_policy.allow_app_dependencies",
            ),
            allow_direct_url_dependencies=_bool(
                policy.get("allow_direct_url_dependencies", False),
                "dependencies_policy.allow_direct_url_dependencies",
            ),
            allow_vcs_dependencies=_bool(
                policy.get("allow_vcs_dependencies", False),
                "dependencies_policy.allow_vcs_dependencies",
            ),
            allow_path_dependencies=_bool(
                policy.get("allow_path_dependencies", False),
                "dependencies_policy.allow_path_dependencies",
            ),
            require_admin_approval_for_new_dependencies=_bool(
                policy.get("require_admin_approval_for_new_dependencies", False),
                "dependencies_policy.require_admin_approval_for_new_dependencies",
            ),
        ),
        health=HealthConfig(
            interval_seconds=_float(
                health.get("interval_seconds", 30.0),
                "health.interval_seconds",
            ),
            timeout_seconds=_float(
                health.get("timeout_seconds", 5.0),
                "health.timeout_seconds",
            ),
            failure_threshold=_int(
                health.get("failure_threshold", 3),
                "health.failure_threshold",
            ),
            production_grace_seconds=_int(
                health.get("production_grace_seconds", 120),
                "health.production_grace_seconds",
                minimum=0,
            ),
        ),
        retention=RetentionConfig(
            backup_days=_int(
                retention.get("backup_days", 183),
                "retention.backup_days",
            ),
            factory_reset_backup_days=_int(
                retention.get("factory_reset_backup_days", 183),
                "retention.factory_reset_backup_days",
            ),
            log_days=_int(retention.get("log_days", 183), "retention.log_days"),
            deleted_app_days=_int(
                retention.get("deleted_app_days", 183),
                "retention.deleted_app_days",
            ),
            backup_interval_hours=_int(
                retention.get("backup_interval_hours", 24),
                "retention.backup_interval_hours",
            ),
        ),
        notifications=NotificationsConfig(
            enabled=notifications_enabled,
            sender_email=notifications_sender,
            cooldown_minutes=_int(
                notifications.get("cooldown_minutes", 60),
                "notifications.cooldown_minutes",
            ),
            adapter=notifications_adapter,
        ),
        runtime=RuntimeConfig(
            stop_timeout_seconds=_float(
                runtime.get("stop_timeout_seconds", 10.0),
                "runtime.stop_timeout_seconds",
            ),
            command_poll_seconds=_float(
                runtime.get("command_poll_seconds", 1.0),
                "runtime.command_poll_seconds",
            ),
            command_timeout_seconds=_float(
                runtime.get("command_timeout_seconds", 3600.0),
                "runtime.command_timeout_seconds",
            ),
            controller_lease_seconds=_int(
                runtime.get("controller_lease_seconds", 30),
                "runtime.controller_lease_seconds",
            ),
            auto_resume_after_restart=_bool(
                runtime.get("auto_resume_after_restart", False),
                "runtime.auto_resume_after_restart",
            ),
        ),
        security=SecurityConfig(
            session_hours=_int(
                security.get("session_hours", 12),
                "security.session_hours",
            ),
            login_attempts=_int(
                security.get("login_attempts", 5),
                "security.login_attempts",
            ),
            login_window_minutes=_int(
                security.get("login_window_minutes", 15),
                "security.login_window_minutes",
            ),
        ),
    )
