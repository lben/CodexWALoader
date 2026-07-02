"""Deterministic portable app slug generation."""

from __future__ import annotations

import hashlib
import re
import unicodedata

RESERVED_SLUGS = frozenset(
    {
        "admin",
        "api",
        "app-link",
        "apps",
        "assets",
        "caddy",
        "health",
        "login",
        "logout",
        "private",
        "static",
        "waloader",
    }
)


class SlugError(ValueError):
    """Raised when a requested app name cannot produce an allowed slug."""


def generate_slug(name: str, *, max_length: int = 60) -> str:
    """Generate a stable ASCII URL/filesystem label."""
    stripped = name.strip()
    if not stripped:
        raise SlugError("app name is required")
    ascii_value = (
        unicodedata.normalize("NFKD", stripped)
        .encode("ascii", errors="ignore")
        .decode("ascii")
        .lower()
    )
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_value).strip("-")
    if not slug:
        slug = f"app-{hashlib.sha256(stripped.encode()).hexdigest()[:10]}"
    slug = slug[:max_length].rstrip("-")
    if not slug:
        raise SlugError("app name does not produce a usable slug")
    if slug in RESERVED_SLUGS:
        raise SlugError(f"reserved app slug: {slug}")
    return slug
