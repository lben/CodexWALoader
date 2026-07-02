from __future__ import annotations

import hashlib
import json
from pathlib import Path

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.services.authorization import Principal
from waloader.services.versions import AppVersionService


def _bundle(logo: bytes) -> bytes:
    metadata = {
        "format_version": 1,
        "entrypoint": "app.py",
        "attachments": [
            {
                "upload_name": "logo.png",
                "path": "assets/logo.png",
                "sha256": hashlib.sha256(logo).hexdigest(),
                "required": True,
            }
        ],
    }
    return (
        "````waloader-metadata\n"
        f"{json.dumps(metadata)}\n"
        "````\n"
        "````waloader-file\n"
        '{"path":"app.py"}\n'
        "print('candidate')\n"
        "````\n"
    ).encode()


def test_versions_are_numbered_and_immutable_on_disk(tmp_path: Path) -> None:
    config = load_config(environ={"WALOADER_DATA_DIR": str(tmp_path / "state")})
    ensure_owned_directories(config.paths)
    database = Database(config.paths.database_path)
    database.migrate()
    owner = UserRepository(database).create(
        username="owner",
        email="owner@example.test",
        role=Role.APP_OWNER,
        password_hash="hash",
    )
    app = AppRepository(database).create(
        owner_id=owner.id,
        name="Positions",
        slug="positions",
    )
    service = AppVersionService(database, config)
    logo = b"logo"
    principal = Principal(owner.id, Role.APP_OWNER)
    first = service.create_candidate(
        principal=principal,
        app_id=app.id,
        bundle_payload=_bundle(logo),
        attachment_uploads={"logo.png": logo},
    )
    second = service.create_candidate(
        principal=principal,
        app_id=app.id,
        bundle_payload=_bundle(logo),
        attachment_uploads={"logo.png": logo},
    )
    assert first.version_number == 1
    assert second.version_number == 2
    assert first.version_dir.name == "000001"
    assert first.entrypoint.read_text() == "print('candidate')\n"
    assert (first.source_dir / "assets/logo.png").read_bytes() == logo
    assert (first.version_dir / "uploaded_bundle.md").read_bytes() == _bundle(logo)
    on_disk_manifest = json.loads((first.version_dir / "manifest.json").read_text())
    assert on_disk_manifest == first.manifest
    assert len(on_disk_manifest["manifest_sha256"]) == 64
    assert first.environment_dir == (
        config.paths.apps_dir / app.slug / "runtime" / "versions" / "000001" / ".venv"
    )
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT version_number, status FROM app_versions ORDER BY version_number"
        ).fetchall()
    assert [(row["version_number"], row["status"]) for row in rows] == [
        (1, "prepared"),
        (2, "prepared"),
    ]
