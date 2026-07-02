"""Deterministic WALoader Markdown bundle format version 1."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from waloader.config import UploadsConfig
from waloader.paths import (
    PathSafetyError,
    normalize_relative_path,
    portable_collision_key,
    safe_join,
)

_OPENING = re.compile(r"^(`{4,})(waloader-metadata|waloader-file)$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_MIB = 1024 * 1024


class BundleError(ValueError):
    """Raised when a bundle violates the version-1 contract."""


@dataclass(frozen=True, slots=True)
class BundleLimits:
    markdown_bytes: int
    text_files: int
    text_file_bytes: int
    text_total_bytes: int
    attachments: int
    attachment_bytes: int
    attachment_total_bytes: int

    @classmethod
    def from_config(cls, config: UploadsConfig) -> BundleLimits:
        return cls(
            markdown_bytes=config.max_markdown_bundle_mb * _MIB,
            text_files=config.max_bundle_text_files,
            text_file_bytes=config.max_bundle_text_file_mb * _MIB,
            text_total_bytes=config.max_bundle_text_total_mb * _MIB,
            attachments=config.max_bundle_attachments,
            attachment_bytes=config.max_bundle_attachment_mb * _MIB,
            attachment_total_bytes=config.max_bundle_attachment_total_mb * _MIB,
        )


@dataclass(frozen=True, slots=True)
class AttachmentDeclaration:
    upload_name: str
    path: str
    sha256: str
    required: bool


@dataclass(frozen=True, slots=True)
class BundleFile:
    path: str
    content: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class ValidatedAttachment:
    declaration: AttachmentDeclaration
    content: bytes
    size_bytes: int


@dataclass(frozen=True, slots=True)
class ParsedBundle:
    format_version: int
    entrypoint: str
    files: tuple[BundleFile, ...]
    attachment_declarations: tuple[AttachmentDeclaration, ...]
    upload_sha256: str
    original: bytes

    def file(self, path: str) -> BundleFile | None:
        normalized = normalize_relative_path(path)
        return next((item for item in self.files if item.path == normalized), None)


def parse_bundle(payload: bytes, limits: BundleLimits) -> ParsedBundle:
    """Parse UTF-8 bundle bytes without touching the filesystem."""
    if len(payload) > limits.markdown_bytes:
        raise BundleError("markdown bundle exceeds configured byte limit")
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BundleError("markdown bundle must be valid UTF-8") from exc
    normalized_text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized_text.splitlines(keepends=True)

    metadata_payload: str | None = None
    raw_files: list[tuple[str, str]] = []
    index = 0
    while index < len(lines):
        line = lines[index].removesuffix("\n")
        opening = _OPENING.fullmatch(line)
        if opening is None:
            if "waloader-metadata" in line or "waloader-file" in line:
                raise BundleError(f"malformed WALoader fence on line {index + 1}")
            index += 1
            continue
        fence, kind = opening.groups()
        closing_index = _find_closing(lines, index + 1, fence)
        body = "".join(lines[index + 1 : closing_index])
        if kind == "waloader-metadata":
            if metadata_payload is not None:
                raise BundleError("bundle must contain exactly one metadata block")
            if raw_files:
                raise BundleError("metadata block must appear before file blocks")
            metadata_payload = body
        else:
            if metadata_payload is None:
                raise BundleError("metadata block must appear before file blocks")
            header, separator, content = body.partition("\n")
            if not separator:
                raise BundleError("file block must contain a JSON header line")
            raw_files.append((header, content))
            if len(raw_files) > limits.text_files:
                raise BundleError("bundle exceeds configured text-file count")
        index = closing_index + 1

    if metadata_payload is None:
        raise BundleError("bundle must contain exactly one metadata block")
    metadata = _json_object(metadata_payload, "metadata")
    if set(metadata) - {"format_version", "entrypoint", "attachments"}:
        raise BundleError("metadata contains unknown version-1 fields")
    if set(metadata) < {"format_version", "entrypoint"}:
        raise BundleError("metadata requires format_version and entrypoint")
    if metadata["format_version"] != 1:
        raise BundleError("unsupported bundle format_version")
    entrypoint_value = metadata["entrypoint"]
    if not isinstance(entrypoint_value, str):
        raise BundleError("entrypoint must be a string")
    entrypoint = _safe_path(entrypoint_value)

    declarations = _parse_attachment_declarations(
        metadata.get("attachments", []),
        limits,
    )
    files = _parse_files(raw_files, limits)
    if not any(item.path == entrypoint for item in files):
        raise BundleError("entrypoint does not identify a reconstructed file")
    if Path(entrypoint).suffix.casefold() != ".py":
        raise BundleError("entrypoint must identify a Python file")

    file_keys = {portable_collision_key(item.path) for item in files}
    for declaration in declarations:
        if portable_collision_key(declaration.path) in file_keys:
            raise BundleError("attachment path collides with a text file")

    return ParsedBundle(
        format_version=1,
        entrypoint=entrypoint,
        files=files,
        attachment_declarations=declarations,
        upload_sha256=hashlib.sha256(payload).hexdigest(),
        original=payload,
    )


def validate_attachments(
    bundle: ParsedBundle,
    uploads: dict[str, bytes],
    limits: BundleLimits,
) -> tuple[ValidatedAttachment, ...]:
    """Match separate uploads to declarations by name, size, and SHA-256."""
    declarations = {item.upload_name: item for item in bundle.attachment_declarations}
    undeclared = set(uploads) - set(declarations)
    if undeclared:
        raise BundleError(f"undeclared attachment upload: {sorted(undeclared)[0]}")
    missing = {
        item.upload_name
        for item in bundle.attachment_declarations
        if item.required and item.upload_name not in uploads
    }
    if missing:
        raise BundleError(f"required attachment is missing: {sorted(missing)[0]}")

    results: list[ValidatedAttachment] = []
    total = 0
    for declaration in bundle.attachment_declarations:
        content = uploads.get(declaration.upload_name)
        if content is None:
            continue
        if len(content) > limits.attachment_bytes:
            raise BundleError(
                f"attachment exceeds configured byte limit: {declaration.upload_name}"
            )
        actual_hash = hashlib.sha256(content).hexdigest()
        if actual_hash != declaration.sha256:
            raise BundleError(f"attachment hash mismatch: {declaration.upload_name}")
        total += len(content)
        if total > limits.attachment_total_bytes:
            raise BundleError("attachments exceed configured aggregate byte limit")
        results.append(
            ValidatedAttachment(
                declaration=declaration,
                content=content,
                size_bytes=len(content),
            )
        )
    return tuple(results)


def reconstruct_bundle(
    bundle: ParsedBundle,
    attachments: tuple[ValidatedAttachment, ...],
    destination: Path,
) -> dict[str, Any]:
    """Reconstruct regular files under a new staging destination."""
    destination.mkdir(parents=True, exist_ok=False)
    file_manifest: list[dict[str, object]] = []
    for file_item in bundle.files:
        target = safe_join(destination, file_item.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        _reject_symlink_components(destination, target)
        with target.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(file_item.content)
        file_manifest.append(
            {
                "path": file_item.path,
                "sha256": file_item.sha256,
                "size_bytes": file_item.size_bytes,
                "kind": "text",
            }
        )
    for attachment in attachments:
        target = safe_join(destination, attachment.declaration.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        _reject_symlink_components(destination, target)
        with target.open("xb") as stream:
            stream.write(attachment.content)
        file_manifest.append(
            {
                "path": attachment.declaration.path,
                "upload_name": attachment.declaration.upload_name,
                "sha256": attachment.declaration.sha256,
                "size_bytes": attachment.size_bytes,
                "kind": "attachment",
            }
        )
    return {
        "format_version": bundle.format_version,
        "entrypoint": bundle.entrypoint,
        "upload_sha256": bundle.upload_sha256,
        "files": sorted(file_manifest, key=lambda value: str(value["path"])),
    }


def _find_closing(lines: list[str], start: int, fence: str) -> int:
    for index in range(start, len(lines)):
        if lines[index].removesuffix("\n") == fence:
            return index
    raise BundleError(f"unclosed WALoader block beginning before line {start + 1}")


def _json_object(payload: str, name: str) -> dict[str, Any]:
    try:
        result = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise BundleError(f"{name} is not strict JSON: {exc.msg}") from exc
    if not isinstance(result, dict):
        raise BundleError(f"{name} must be a JSON object")
    return result


def _safe_path(value: str) -> str:
    try:
        return normalize_relative_path(value)
    except PathSafetyError as exc:
        raise BundleError(str(exc)) from exc


def _parse_attachment_declarations(
    value: object,
    limits: BundleLimits,
) -> tuple[AttachmentDeclaration, ...]:
    if not isinstance(value, list):
        raise BundleError("attachments must be a JSON array")
    if len(value) > limits.attachments:
        raise BundleError("bundle exceeds configured attachment count")
    results: list[AttachmentDeclaration] = []
    names: set[str] = set()
    paths: set[str] = set()
    for raw in value:
        if not isinstance(raw, dict) or set(raw) != {
            "upload_name",
            "path",
            "sha256",
            "required",
        }:
            raise BundleError("attachment declaration fields do not match version 1")
        upload_name = raw["upload_name"]
        digest = raw["sha256"]
        required = raw["required"]
        if (
            not isinstance(upload_name, str)
            or not upload_name
            or "/" in upload_name
            or "\\" in upload_name
            or upload_name != Path(upload_name).name
            or _CONTROL.search(upload_name)
        ):
            raise BundleError("attachment upload_name must be a safe basename")
        if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
            raise BundleError("attachment sha256 must be lowercase hexadecimal")
        if not isinstance(required, bool):
            raise BundleError("attachment required must be boolean")
        path_value = raw["path"]
        if not isinstance(path_value, str):
            raise BundleError("attachment path must be a string")
        path = _safe_path(path_value)
        name_key = upload_name.casefold()
        path_key = portable_collision_key(path)
        if name_key in names or path_key in paths:
            raise BundleError("duplicate attachment upload name or path")
        names.add(name_key)
        paths.add(path_key)
        results.append(
            AttachmentDeclaration(
                upload_name=upload_name,
                path=path,
                sha256=digest,
                required=required,
            )
        )
    return tuple(results)


def _parse_files(
    raw_files: list[tuple[str, str]],
    limits: BundleLimits,
) -> tuple[BundleFile, ...]:
    results: list[BundleFile] = []
    collision_keys: set[str] = set()
    total = 0
    for header_payload, content in raw_files:
        header = _json_object(header_payload, "file header")
        if set(header) != {"path"} or not isinstance(header["path"], str):
            raise BundleError("file header must contain exactly one string path")
        path = _safe_path(header["path"])
        key = portable_collision_key(path)
        if key in collision_keys:
            raise BundleError("duplicate or portable-colliding file path")
        collision_keys.add(key)
        normalized_content = content if content.endswith("\n") else f"{content}\n"
        encoded = normalized_content.encode("utf-8")
        if len(encoded) > limits.text_file_bytes:
            raise BundleError(f"text file exceeds configured byte limit: {path}")
        total += len(encoded)
        if total > limits.text_total_bytes:
            raise BundleError("text files exceed configured aggregate byte limit")
        results.append(
            BundleFile(
                path=path,
                content=normalized_content,
                sha256=hashlib.sha256(encoded).hexdigest(),
                size_bytes=len(encoded),
            )
        )
    return tuple(results)


def _reject_symlink_components(root: Path, target: Path) -> None:
    current = target.parent
    while current != root:
        if current.is_symlink():
            raise BundleError(f"reconstruction parent is a symlink: {current}")
        current = current.parent
