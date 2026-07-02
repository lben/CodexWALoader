from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from waloader.config import load_config
from waloader.db import Database, UserRepository
from waloader.domain import Role
from waloader.services.authorization import AuthorizationError, Principal
from waloader.services.bundles import BundleLimits, parse_bundle
from waloader.services.dependencies import (
    DependencyPolicyError,
    validate_dependencies,
)
from waloader.services.dependency_approvals import DependencyApprovalService


def _bundle(pyproject: str, lock: str | None = None) -> bytes:
    metadata = {"format_version": 1, "entrypoint": "app.py"}
    parts = [
        "````waloader-metadata",
        json.dumps(metadata),
        "````",
        "````waloader-file",
        '{"path":"app.py"}',
        "pass",
        "````",
        "````waloader-file",
        '{"path":"pyproject.toml"}',
        pyproject,
        "````",
    ]
    if lock is not None:
        parts.extend(
            [
                "````waloader-file",
                '{"path":"uv.lock"}',
                lock,
                "````",
            ]
        )
    return ("\n".join(parts) + "\n").encode()


def test_normal_dependencies_are_summarized() -> None:
    config = load_config(environ={})
    bundle = parse_bundle(
        _bundle(
            """
[project]
name = "sample"
version = "0.1.0"
dependencies = ["pandas>=2", "Plotly"]
[build-system]
requires = ["setuptools>=75"]
"""
        ),
        BundleLimits.from_config(config.uploads),
    )
    summary = validate_dependencies(bundle, config.dependencies_policy)
    assert summary.names == ("pandas", "plotly", "setuptools")
    assert summary.has_pyproject
    assert not summary.has_lock


@pytest.mark.parametrize(
    ("dependency", "message"),
    [
        ("demo @ https://example.test/demo.whl", "direct URL"),
        ("demo @ git+https://example.test/demo.git", "VCS"),
        ("demo @ ../demo", "path"),
    ],
)
def test_disallowed_requirement_sources(dependency: str, message: str) -> None:
    config = load_config(environ={})
    parsed = parse_bundle(
        _bundle(
            f"""
[project]
name = "sample"
version = "0.1.0"
dependencies = [{dependency!r}]
"""
        ),
        BundleLimits.from_config(config.uploads),
    )
    with pytest.raises(DependencyPolicyError, match=message):
        validate_dependencies(parsed, config.dependencies_policy)


def test_child_uv_index_and_workspace_are_rejected() -> None:
    config = load_config(environ={})
    for pyproject in (
        """
[project]
name = "sample"
version = "0.1.0"
[[tool.uv.index]]
name = "unapproved"
url = "https://example.test/simple"
""",
        """
[project]
name = "sample"
version = "0.1.0"
[tool.uv.workspace]
members = ["../other"]
""",
    ):
        parsed = parse_bundle(
            _bundle(pyproject),
            BundleLimits.from_config(config.uploads),
        )
        with pytest.raises(DependencyPolicyError):
            validate_dependencies(parsed, config.dependencies_policy)


def test_disallowed_lock_source_is_rejected() -> None:
    config = load_config(environ={})
    parsed = parse_bundle(
        _bundle(
            '[project]\nname="sample"\nversion="0.1.0"\n',
            'version = 1\n[[package]]\nname="demo"\nversion="1"\n'
            'source = { git = "https://example.test/demo" }\n',
        ),
        BundleLimits.from_config(config.uploads),
    )
    with pytest.raises(DependencyPolicyError, match="VCS"):
        validate_dependencies(parsed, config.dependencies_policy)


def test_dependencies_can_be_disabled_entirely() -> None:
    config = load_config(environ={})
    parsed = parse_bundle(
        _bundle('[project]\nname="sample"\nversion="0.1"\ndependencies=["pandas"]\n'),
        BundleLimits.from_config(config.uploads),
    )
    policy = replace(config.dependencies_policy, allow_app_dependencies=False)
    with pytest.raises(DependencyPolicyError, match="disabled by policy"):
        validate_dependencies(parsed, policy)


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ('demo = { path = "../demo" }', "path"),
        ('demo = { git = "https://example.test/demo" }', "VCS"),
        ('demo = { url = "https://example.test/demo.whl" }', "direct URL"),
        ('demo = { index = "other" }', "indexes"),
        ("demo = { workspace = true }", "workspace"),
    ],
)
def test_uv_source_policy_matrix(source: str, message: str) -> None:
    config = load_config(environ={})
    parsed = parse_bundle(
        _bundle(
            f"""
[project]
name = "sample"
version = "0.1"
[tool.uv.sources]
{source}
"""
        ),
        BundleLimits.from_config(config.uploads),
    )
    with pytest.raises(DependencyPolicyError, match=message):
        validate_dependencies(parsed, config.dependencies_policy)


@pytest.mark.parametrize(
    "pyproject",
    [
        "[project]\ndependencies = 'not-an-array'\n",
        "[project]\nname='sample'\nversion='0.1'\n[dependency-groups]\ndev='bad'\n",
        "[project]\nname='sample'\nversion='0.1'\n[tool]\nuv='bad'\n",
    ],
)
def test_malformed_dependency_tables_are_rejected(pyproject: str) -> None:
    config = load_config(environ={})
    parsed = parse_bundle(
        _bundle(pyproject),
        BundleLimits.from_config(config.uploads),
    )
    with pytest.raises(DependencyPolicyError):
        validate_dependencies(parsed, config.dependencies_policy)


@pytest.mark.parametrize("source_key", ["path", "url"])
def test_lock_path_and_url_sources_are_rejected(source_key: str) -> None:
    config = load_config(environ={})
    lock = (
        'version = 1\n[[package]]\nname="demo"\nversion="1"\n'
        f'source = {{ {source_key} = "value" }}\n'
    )
    parsed = parse_bundle(
        _bundle('[project]\nname="sample"\nversion="0.1"\n', lock),
        BundleLimits.from_config(config.uploads),
    )
    with pytest.raises(DependencyPolicyError, match="disabled"):
        validate_dependencies(parsed, config.dependencies_policy)


def test_admin_approval_policy_and_service(tmp_path: Path) -> None:
    config = load_config(environ={})
    parsed = parse_bundle(
        _bundle('[project]\nname="sample"\nversion="0.1"\ndependencies=["pandas"]\n'),
        BundleLimits.from_config(config.uploads),
    )
    policy = replace(
        config.dependencies_policy,
        require_admin_approval_for_new_dependencies=True,
    )
    with pytest.raises(DependencyPolicyError, match="admin approval"):
        validate_dependencies(parsed, policy)

    database = Database(tmp_path / "waloader.db")
    database.migrate()
    users = UserRepository(database)
    admin = users.create(
        username="admin",
        email="admin@example.test",
        role=Role.ADMIN,
        password_hash="hash",
    )
    owner = users.create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    approvals = DependencyApprovalService(database)
    with pytest.raises(AuthorizationError):
        approvals.approve(Principal(owner.id, Role.APP_OWNER), "pandas")
    assert approvals.approve(Principal(admin.id, Role.ADMIN), "Pandas") == "pandas"
    assert approvals.approved_names() == frozenset({"pandas"})
    summary = validate_dependencies(
        parsed,
        policy,
        approved_names=approvals.approved_names(),
    )
    assert summary.names == ("pandas",)
