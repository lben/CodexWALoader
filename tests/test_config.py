from __future__ import annotations

from pathlib import Path

import pytest

from waloader.config import ConfigError, load_config


def test_defaults() -> None:
    config = load_config(environ={})
    assert config.mode == "development"
    assert config.data_dir == Path("data")
    assert config.paths.database_path == Path("data/waloader.db")
    assert config.uv.cache_dir == Path("data/uv-cache")
    assert config.executables.uv_binary == "uv"
    assert config.ports.child_app_start == 8601
    assert config.caddy.enabled is False
    assert config.uploads.allowed_dataset_extensions == (
        ".csv",
        ".xlsx",
        ".xls",
        ".parquet",
    )
    assert config.dependencies_policy.allow_direct_url_dependencies is False
    assert config.runtime.auto_resume_after_restart is False
    assert config.retention.factory_reset_backup_days == 183
    assert config.archives.max_archive_mb == 10_240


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


def test_unknown_setting_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "waloader.toml"
    path.write_text("[app]\nmade_up = true\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown configuration setting"):
        load_config(path, environ={})


def test_environment_boolean_and_opaque_private_reference(tmp_path: Path) -> None:
    protected_reference = tmp_path / "private" / "uv.toml"
    config = load_config(
        environ={
            "WALOADER_UV_CONFIG_FILE": str(protected_reference),
            "WALOADER_UV_SYSTEM_CERTS": "false",
            "WALOADER_CADDY_ENABLED": "true",
        }
    )
    assert config.uv.config_file == str(protected_reference)
    assert config.uv.system_certs is False
    assert config.caddy.enabled is True


def test_dynamic_overrides_are_allowlisted() -> None:
    config = load_config(
        environ={},
        database_overrides={
            "health.failure_threshold": 7,
            "retention.factory_reset_backup_days": 365,
        },
    )
    assert config.health.failure_threshold == 7
    assert config.retention.factory_reset_backup_days == 365
    with pytest.raises(ConfigError, match="not dynamically mutable"):
        load_config(
            environ={},
            database_overrides={"executables.python_binary": "surprise"},
        )


def test_invalid_port_layout(tmp_path: Path) -> None:
    path = tmp_path / "waloader.toml"
    path.write_text(
        "[ports]\nwaloader_port = 8601\nchild_app_start = 8601\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="outside the child app range"):
        load_config(path, environ={})


def test_notification_adapter_validation(tmp_path: Path) -> None:
    path = tmp_path / "waloader.toml"
    path.write_text(
        '[notifications]\nadapter = "unknown"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=r"notifications\.adapter"):
        load_config(path, environ={})
    path.write_text(
        '[notifications]\nenabled = true\nadapter = "corporate"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=r"sender_email"):
        load_config(path, environ={})


def test_safe_dict_has_sections_and_derived_paths() -> None:
    value = load_config(environ={}).safe_dict()
    assert value["app"]["mode"] == "development"
    assert value["paths"]["database_path"] == "data/waloader.db"


@pytest.mark.parametrize(
    ("content", "setting"),
    [
        ('[app]\npublic_base_url = "tools.example.test"\n', "public_base_url"),
        (
            '[app]\npublic_base_url = "https://user:pass@example.test"\n',
            "public_base_url",
        ),
        ('[caddy]\npublic_host = "localhost { respond hacked }"\n', "public_host"),
        ('[caddy]\npublic_host = "999.1.1.1"\n', "public_host"),
    ],
)
def test_public_urls_and_hosts_reject_unsafe_values(
    tmp_path: Path,
    content: str,
    setting: str,
) -> None:
    path = tmp_path / "unsafe.toml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=setting):
        load_config(path, environ={})


def test_public_https_url_is_normalized(tmp_path: Path) -> None:
    path = tmp_path / "safe.toml"
    path.write_text(
        '[app]\npublic_base_url = "https://tools.example.test/base/"\n',
        encoding="utf-8",
    )
    assert load_config(path, environ={}).public_base_url == (
        "https://tools.example.test/base"
    )


def test_checked_in_example_matches_defaults() -> None:
    example = load_config(Path("config/waloader.example.toml"), environ={})
    defaults = load_config(environ={})
    assert example == defaults


def test_factory_reset_retention_environment_and_validation(tmp_path: Path) -> None:
    from_environment = load_config(environ={"WALOADER_FACTORY_RESET_BACKUP_DAYS": "91"})
    assert from_environment.retention.factory_reset_backup_days == 91

    path = tmp_path / "invalid.toml"
    path.write_text(
        "[retention]\nfactory_reset_backup_days = 0\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="factory_reset_backup_days"):
        load_config(path, environ={})
