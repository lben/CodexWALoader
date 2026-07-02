from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from waloader.config import load_config
from waloader.services.bundles import (
    BundleError,
    BundleLimits,
    parse_bundle,
    reconstruct_bundle,
    validate_attachments,
)
from waloader.services.dependencies import validate_dependencies


def bundle_bytes(
    files: dict[str, str],
    *,
    attachments: list[dict[str, object]] | None = None,
    entrypoint: str = "app.py",
    fence: str = "````",
    newline: str = "\n",
    metadata_extra: dict[str, object] | None = None,
) -> bytes:
    metadata: dict[str, object] = {
        "format_version": 1,
        "entrypoint": entrypoint,
        "attachments": attachments or [],
    }
    metadata.update(metadata_extra or {})
    parts = [
        f"{fence}waloader-metadata",
        json.dumps(metadata, indent=2),
        fence,
    ]
    for path, content in files.items():
        parts.extend(
            [
                f"{fence}waloader-file",
                json.dumps({"path": path}),
                content.rstrip("\n"),
                fence,
            ]
        )
    return (newline.join(parts) + newline).encode()


@pytest.fixture
def limits() -> BundleLimits:
    return BundleLimits.from_config(load_config(environ={}).uploads)


def test_parse_normalizes_crlf_and_nested_fence(limits: BundleLimits) -> None:
    payload = bundle_bytes(
        {"app.py": 'print("ok")\n````\n'},
        fence="`````",
        newline="\r\n",
    )
    bundle = parse_bundle(payload, limits)
    assert bundle.entrypoint == "app.py"
    assert bundle.files[0].content == 'print("ok")\n````\n'
    assert (
        bundle.files[0].sha256
        == hashlib.sha256(bundle.files[0].content.encode()).hexdigest()
    )
    assert bundle.upload_sha256 == hashlib.sha256(payload).hexdigest()


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (b"\xff", "UTF-8"),
        (b"prose only\n", "metadata"),
        (
            bundle_bytes({"app.py": "pass"}, metadata_extra={"unknown": True}),
            "unknown",
        ),
        (bundle_bytes({"other.py": "pass"}), "entrypoint"),
        (
            bundle_bytes({"private/app.py": "pass"}, entrypoint="private/app.py"),
            "private",
        ),
        (
            bundle_bytes(
                {"Folder/App.py": "pass", "folder/app.py": "pass"},
                entrypoint="Folder/App.py",
            ),
            "colliding",
        ),
        (
            b"````waloader-metadata trailing\n{}\n````\n",
            "malformed",
        ),
        (
            b"````waloader-metadata\n{}\n",
            "unclosed",
        ),
    ],
)
def test_bundle_rejections(
    payload: bytes,
    message: str,
    limits: BundleLimits,
) -> None:
    with pytest.raises(BundleError, match=message):
        parse_bundle(payload, limits)


def test_text_limits_are_enforced(limits: BundleLimits) -> None:
    tiny = replace(limits, text_file_bytes=4)
    with pytest.raises(BundleError, match="text file"):
        parse_bundle(bundle_bytes({"app.py": "12345"}), tiny)
    with pytest.raises(BundleError, match="markdown bundle"):
        parse_bundle(
            bundle_bytes({"app.py": "pass"}), replace(limits, markdown_bytes=2)
        )


def test_attachment_validation_and_reconstruction(
    tmp_path: Path,
    limits: BundleLimits,
) -> None:
    logo = b"\x89PNG\r\n"
    declaration = {
        "upload_name": "logo.png",
        "path": "assets/logo.png",
        "sha256": hashlib.sha256(logo).hexdigest(),
        "required": True,
    }
    parsed = parse_bundle(
        bundle_bytes({"app.py": "print('hello')"}, attachments=[declaration]),
        limits,
    )
    validated = validate_attachments(parsed, {"logo.png": logo}, limits)
    manifest = reconstruct_bundle(parsed, validated, tmp_path / "source")
    assert (tmp_path / "source/app.py").read_text() == "print('hello')\n"
    assert (tmp_path / "source/assets/logo.png").read_bytes() == logo
    assert {item["kind"] for item in manifest["files"]} == {"text", "attachment"}


def test_attachment_missing_extra_and_hash_mismatch(limits: BundleLimits) -> None:
    declaration = {
        "upload_name": "logo.png",
        "path": "assets/logo.png",
        "sha256": hashlib.sha256(b"right").hexdigest(),
        "required": True,
    }
    parsed = parse_bundle(
        bundle_bytes({"app.py": "pass"}, attachments=[declaration]),
        limits,
    )
    with pytest.raises(BundleError, match="missing"):
        validate_attachments(parsed, {}, limits)
    with pytest.raises(BundleError, match="undeclared"):
        validate_attachments(parsed, {"other.bin": b"x"}, limits)
    with pytest.raises(BundleError, match="hash mismatch"):
        validate_attachments(parsed, {"logo.png": b"wrong"}, limits)


@pytest.mark.parametrize(
    "declaration",
    [
        {
            "upload_name": "../x",
            "path": "assets/x",
            "sha256": "0" * 64,
            "required": True,
        },
        {"upload_name": "x", "path": "assets/x", "sha256": "INVALID", "required": True},
        {"upload_name": "x", "path": "assets/x", "sha256": "0" * 64, "required": "yes"},
        {"upload_name": "x", "path": "assets/x", "sha256": "0" * 64},
    ],
)
def test_invalid_attachment_declarations(
    declaration: dict[str, object],
    limits: BundleLimits,
) -> None:
    with pytest.raises(BundleError):
        parse_bundle(
            bundle_bytes({"app.py": "pass"}, attachments=[declaration]),
            limits,
        )


def test_checked_in_example_is_conformant(limits: BundleLimits) -> None:
    parsed = parse_bundle(
        Path("examples/minimal-waloader-bundle.md").read_bytes(),
        limits,
    )
    assert parsed.entrypoint == "app.py"
    summary = validate_dependencies(
        parsed,
        load_config(environ={}).dependencies_policy,
    )
    assert summary.has_pyproject
