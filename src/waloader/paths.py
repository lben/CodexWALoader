"""Cross-platform path validation and owned-directory helpers."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path, PurePosixPath

from waloader.config import PathsConfig

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{number}" for number in range(1, 10)),
        *(f"LPT{number}" for number in range(1, 10)),
    }
)
_PROHIBITED_PARTS = frozenset(
    {
        ".git",
        ".venv",
        "__pycache__",
        "data",
        "private",
    }
)


class PathSafetyError(ValueError):
    """Raised when a path violates WALoader's portable safety contract."""


def normalize_relative_path(value: str) -> str:
    """Validate and normalize a portable bundle-relative path."""
    if not value or value != value.strip():
        raise PathSafetyError("path must be nonempty without surrounding whitespace")
    if "\\" in value:
        raise PathSafetyError("bundle paths must use forward slashes")
    if _CONTROL_CHARACTERS.search(value):
        raise PathSafetyError("path contains a control character")
    if value.startswith("/") or value.startswith("//"):
        raise PathSafetyError("absolute and UNC paths are not allowed")
    if re.match(r"^[A-Za-z]:", value):
        raise PathSafetyError("drive-qualified paths are not allowed")

    path = PurePosixPath(value)
    if path.is_absolute():
        raise PathSafetyError("absolute paths are not allowed")
    parts = path.parts
    if not parts:
        raise PathSafetyError("path must contain at least one segment")

    normalized: list[str] = []
    for part in parts:
        if part in {"", ".", ".."}:
            raise PathSafetyError("empty, current, and parent segments are not allowed")
        if part != part.strip():
            raise PathSafetyError("path segments may not have surrounding whitespace")
        if part.endswith((".", " ")):
            raise PathSafetyError("path segments may not end in a dot or space")
        result = unicodedata.normalize("NFC", part)
        stem = result.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED:
            raise PathSafetyError(f"Windows-reserved path segment: {part}")
        if result.casefold() in _PROHIBITED_PARTS:
            raise PathSafetyError(f"prohibited path segment: {part}")
        normalized.append(result)
    return "/".join(normalized)


def portable_collision_key(value: str) -> str:
    """Return the case-insensitive Unicode key used for collision detection."""
    normalized = normalize_relative_path(value)
    return unicodedata.normalize("NFC", normalized).casefold()


def safe_join(root: Path, relative: str) -> Path:
    """Join a validated path and prove its resolved destination is contained."""
    normalized = normalize_relative_path(relative)
    resolved_root = root.resolve(strict=False)
    destination = (root / Path(*PurePosixPath(normalized).parts)).resolve(strict=False)
    try:
        destination.relative_to(resolved_root)
    except ValueError as exc:
        raise PathSafetyError("path resolves outside the destination root") from exc
    return destination


def is_protected_path(
    path: Path,
    *,
    project_root: Path,
    configured_private_paths: tuple[Path, ...] = (),
) -> bool:
    """Check a path lexically without opening protected content."""

    def absolute(candidate: Path) -> Path:
        return candidate.absolute()

    target = absolute(path)
    protected = (
        absolute(project_root / "private"),
        *(absolute(item) for item in configured_private_paths),
    )
    return any(target == root or root in target.parents for root in protected)


def ensure_owned_directories(paths: PathsConfig) -> None:
    """Create WALoader-owned directories while rejecting symlink components."""
    for directory in paths.directories():
        current = directory
        existing: list[Path] = []
        while current != current.parent:
            existing.append(current)
            current = current.parent
        for component in reversed(existing):
            if component.exists() and component.is_symlink():
                raise PathSafetyError(
                    f"WALoader-owned directory may not be a symlink: {component}"
                )
        directory.mkdir(parents=True, exist_ok=True)
        if not directory.is_dir():
            raise PathSafetyError(f"path is not a directory: {directory}")
