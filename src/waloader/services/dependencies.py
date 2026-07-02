"""Static child dependency-policy validation before invoking uv."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement

from waloader.config import DependencyPolicyConfig
from waloader.services.bundles import ParsedBundle

_VCS_PREFIXES = ("git+", "hg+", "svn+", "bzr+")
_PATH_PATTERN = re.compile(r"(^|[\\/])(\.\.?)([\\/]|$)")


class DependencyPolicyError(ValueError):
    """Raised before uv when a child dependency violates configured policy."""


@dataclass(frozen=True, slots=True)
class DependencySummary:
    names: tuple[str, ...]
    has_pyproject: bool
    has_lock: bool


def validate_dependencies(
    bundle: ParsedBundle,
    policy: DependencyPolicyConfig,
    *,
    approved_names: frozenset[str] = frozenset(),
) -> DependencySummary:
    """Inspect pyproject and uv.lock without executing child code."""
    pyproject_file = bundle.file("pyproject.toml")
    lock_file = bundle.file("uv.lock")
    if pyproject_file is None:
        return DependencySummary(
            names=(), has_pyproject=False, has_lock=lock_file is not None
        )
    try:
        pyproject = tomllib.loads(pyproject_file.content)
    except tomllib.TOMLDecodeError as exc:
        raise DependencyPolicyError(f"pyproject.toml is invalid: {exc}") from exc
    if not isinstance(pyproject, dict):
        raise DependencyPolicyError("pyproject.toml root must be a table")

    requirements = _collect_requirements(pyproject)
    if requirements and not policy.allow_app_dependencies:
        raise DependencyPolicyError("app dependencies are disabled by policy")
    names: set[str] = set()
    for text in requirements:
        try:
            requirement = Requirement(text)
        except InvalidRequirement as exc:
            if _looks_like_path(text) and not policy.allow_path_dependencies:
                raise DependencyPolicyError(
                    f"path dependency is disabled: {text}"
                ) from exc
            raise DependencyPolicyError(
                f"invalid dependency declaration: {text}"
            ) from exc
        names.add(requirement.name.lower().replace("_", "-"))
        if requirement.url:
            _validate_url(requirement.url, policy, requirement.name)

    tool = pyproject.get("tool", {})
    if tool and not isinstance(tool, dict):
        raise DependencyPolicyError("pyproject tool must be a table")
    uv = tool.get("uv", {}) if isinstance(tool, dict) else {}
    if uv and not isinstance(uv, dict):
        raise DependencyPolicyError("tool.uv must be a table")
    if isinstance(uv, dict):
        if "workspace" in uv:
            raise DependencyPolicyError("child uv workspaces are not supported")
        if "index" in uv:
            raise DependencyPolicyError(
                "child-defined uv indexes are disabled; use operator uv configuration"
            )
        sources = uv.get("sources", {})
        if sources:
            _validate_uv_sources(sources, policy)

    if lock_file is not None:
        _validate_lock(lock_file.content, policy)
    unapproved = names - {item.lower().replace("_", "-") for item in approved_names}
    if policy.require_admin_approval_for_new_dependencies and unapproved:
        first = sorted(unapproved)[0]
        raise DependencyPolicyError(f"dependency requires admin approval: {first}")
    return DependencySummary(
        names=tuple(sorted(names)),
        has_pyproject=True,
        has_lock=lock_file is not None,
    )


def _collect_requirements(pyproject: dict[str, Any]) -> tuple[str, ...]:
    results: list[str] = []
    project = pyproject.get("project", {})
    if project and not isinstance(project, dict):
        raise DependencyPolicyError("project must be a table")
    if isinstance(project, dict):
        results.extend(
            _string_array(project.get("dependencies", []), "project.dependencies")
        )
        optional = project.get("optional-dependencies", {})
        if optional and not isinstance(optional, dict):
            raise DependencyPolicyError("project.optional-dependencies must be a table")
        if isinstance(optional, dict):
            for group, value in optional.items():
                results.extend(
                    _string_array(value, f"project.optional-dependencies.{group}")
                )

    build_system = pyproject.get("build-system", {})
    if build_system and not isinstance(build_system, dict):
        raise DependencyPolicyError("build-system must be a table")
    if isinstance(build_system, dict):
        results.extend(
            _string_array(build_system.get("requires", []), "build-system.requires")
        )

    groups = pyproject.get("dependency-groups", {})
    if groups and not isinstance(groups, dict):
        raise DependencyPolicyError("dependency-groups must be a table")
    if isinstance(groups, dict):
        for group, value in groups.items():
            if not isinstance(value, list):
                raise DependencyPolicyError(
                    f"dependency-groups.{group} must be an array"
                )
            for item in value:
                if isinstance(item, str):
                    results.append(item)
                elif isinstance(item, dict) and set(item) == {"include-group"}:
                    included = item["include-group"]
                    if not isinstance(included, str):
                        raise DependencyPolicyError("include-group must be a string")
                else:
                    raise DependencyPolicyError(
                        f"unsupported dependency-groups.{group} item"
                    )
    return tuple(results)


def _string_array(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise DependencyPolicyError(f"{name} must be an array of strings")
    return tuple(value)


def _validate_url(
    url: str,
    policy: DependencyPolicyConfig,
    name: str,
) -> None:
    lowered = url.lower()
    if lowered.startswith(_VCS_PREFIXES):
        if not policy.allow_vcs_dependencies:
            raise DependencyPolicyError(f"VCS dependency is disabled: {name}")
    elif lowered.startswith(("file:", ".", "/")) or _looks_like_path(url):
        if not policy.allow_path_dependencies:
            raise DependencyPolicyError(f"path dependency is disabled: {name}")
    elif not policy.allow_direct_url_dependencies:
        raise DependencyPolicyError(f"direct URL dependency is disabled: {name}")


def _validate_uv_sources(value: object, policy: DependencyPolicyConfig) -> None:
    if not isinstance(value, dict):
        raise DependencyPolicyError("tool.uv.sources must be a table")
    for name, source in value.items():
        sources = source if isinstance(source, list) else [source]
        for item in sources:
            if not isinstance(item, dict):
                raise DependencyPolicyError(f"uv source for {name} must be a table")
            if item.get("workspace") is True:
                raise DependencyPolicyError("workspace dependencies are not supported")
            if "path" in item and not policy.allow_path_dependencies:
                raise DependencyPolicyError(f"path dependency is disabled: {name}")
            if "git" in item and not policy.allow_vcs_dependencies:
                raise DependencyPolicyError(f"VCS dependency is disabled: {name}")
            if "url" in item and not policy.allow_direct_url_dependencies:
                raise DependencyPolicyError(
                    f"direct URL dependency is disabled: {name}"
                )
            if "index" in item:
                raise DependencyPolicyError(
                    "child-selected indexes are disabled; use operator uv configuration"
                )


def _validate_lock(content: str, policy: DependencyPolicyConfig) -> None:
    try:
        lock = tomllib.loads(content)
    except tomllib.TOMLDecodeError as exc:
        raise DependencyPolicyError(f"uv.lock is invalid: {exc}") from exc
    packages = lock.get("package", [])
    if not isinstance(packages, list):
        raise DependencyPolicyError("uv.lock package must be an array")
    for package in packages:
        if not isinstance(package, dict):
            raise DependencyPolicyError("uv.lock package entry must be a table")
        source = package.get("source", {})
        if not isinstance(source, dict):
            raise DependencyPolicyError("uv.lock source must be a table")
        if "git" in source and not policy.allow_vcs_dependencies:
            raise DependencyPolicyError("uv.lock contains a disabled VCS source")
        if any(key in source for key in ("path", "directory", "editable")) and (
            not policy.allow_path_dependencies
        ):
            raise DependencyPolicyError("uv.lock contains a disabled path source")
        if "url" in source and not policy.allow_direct_url_dependencies:
            raise DependencyPolicyError("uv.lock contains a disabled direct URL source")


def _looks_like_path(value: str) -> bool:
    candidate = value.strip()
    return bool(
        _PATH_PATTERN.search(candidate)
        or candidate.startswith(("/", "\\", "~"))
        or PurePosixPath(candidate).is_absolute()
    )
