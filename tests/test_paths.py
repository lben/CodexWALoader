from __future__ import annotations

from pathlib import Path

import pytest

from waloader.config import PathsConfig
from waloader.paths import (
    PathSafetyError,
    ensure_owned_directories,
    is_protected_path,
    normalize_relative_path,
    portable_collision_key,
    safe_join,
)


@pytest.mark.parametrize(
    "value",
    [
        "/absolute.py",
        "../escape.py",
        "a/../escape.py",
        "C:/drive.py",
        r"folder\\windows.py",
        "private/value.py",
        ".git/config",
        "CON.txt",
        "folder/trailing.",
        " folder/file.py",
        "folder/\x00.py",
    ],
)
def test_invalid_portable_paths(value: str) -> None:
    with pytest.raises(PathSafetyError):
        normalize_relative_path(value)


def test_unicode_is_normalized_and_collides_portably() -> None:
    decomposed = "cafe\u0301/App.py"
    composed = "CAFÉ/app.py"
    assert normalize_relative_path(decomposed) == "café/App.py"
    assert portable_collision_key(decomposed) == portable_collision_key(composed)


def test_safe_join_contains_destination(tmp_path: Path) -> None:
    assert safe_join(tmp_path, "folder/app.py") == tmp_path / "folder" / "app.py"


def test_safe_join_rejects_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PathSafetyError, match="outside"):
        safe_join(root, "link/secret.py")


def test_protected_paths_are_lexical(tmp_path: Path) -> None:
    project = tmp_path / "project"
    credential = tmp_path / "credentials" / "uv.toml"
    assert is_protected_path(project / "private" / "x", project_root=project)
    assert is_protected_path(
        credential,
        project_root=project,
        configured_private_paths=(credential,),
    )
    assert not is_protected_path(
        tmp_path / "private" / "tmp",
        project_root=project,
        configured_private_paths=(credential,),
    )


def test_ensure_owned_directories(tmp_path: Path) -> None:
    paths = PathsConfig(tmp_path / "data with spaces")
    ensure_owned_directories(paths)
    assert all(path.is_dir() for path in paths.directories())


def test_ensure_owned_directories_rejects_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    data = tmp_path / "data"
    data.symlink_to(target, target_is_directory=True)
    with pytest.raises(PathSafetyError, match="symlink"):
        ensure_owned_directories(PathsConfig(data))
