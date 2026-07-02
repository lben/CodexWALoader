from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from waloader.config import load_config
from waloader.db import AppRepository, Database, UserRepository
from waloader.domain import Role
from waloader.paths import ensure_owned_directories
from waloader.platform import current_platform
from waloader.services.authorization import Principal
from waloader.services.preparation import CandidatePreparationService


@pytest.mark.integration
def test_real_bundle_reconstruct_install_and_tests(tmp_path: Path) -> None:
    uv_binary = os.environ.get("WALOADER_INTEGRATION_UV")
    if not uv_binary:
        pytest.skip("set WALOADER_INTEGRATION_UV to run real uv candidate test")
    cache_dir = os.environ.get(
        "WALOADER_INTEGRATION_UV_CACHE",
        str(tmp_path / "uv-cache"),
    )
    config = load_config(
        environ={
            "WALOADER_DATA_DIR": str(tmp_path / "state"),
            "WALOADER_UV_BINARY": uv_binary,
            "WALOADER_PYTHON_BINARY": sys.executable,
            "WALOADER_UV_CACHE_DIR": cache_dir,
        }
    )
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
        name="Sample",
        slug="sample",
    )
    files = {
        "app.py": "print('sample')",
        "pyproject.toml": (
            '[project]\nname="sample-child"\nversion="0.1.0"\ndependencies=[]'
        ),
        "tests/test_sample.py": (
            "def test_sdk_available():\n"
            "    import waloader_sdk\n"
            "    assert waloader_sdk.SDK_VERSION == '0.1'"
        ),
    }
    blocks = [
        "````waloader-metadata",
        json.dumps({"format_version": 1, "entrypoint": "app.py"}),
        "````",
    ]
    for path, content in files.items():
        blocks.extend(
            [
                "````waloader-file",
                json.dumps({"path": path}),
                content,
                "````",
            ]
        )
    bundle = ("\n".join(blocks) + "\n").encode()

    prepared = CandidatePreparationService(
        database,
        config,
        current_platform(),
    ).prepare(
        principal=Principal(owner.id, Role.APP_OWNER),
        app_id=app.id,
        bundle_payload=bundle,
        sdk_project_dir=Path("sdk").resolve(),
    )

    assert prepared.environment.tests_run
    assert prepared.environment.lock_generated
    assert not (prepared.version.source_dir / "uv.lock").exists()
    assert (prepared.environment.working_source_dir / "uv.lock").exists()
    completed = subprocess.run(
        [str(prepared.environment.python), "-c", "import waloader_sdk"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    with database.connect() as connection:
        status = connection.execute(
            "SELECT status FROM app_versions WHERE id = ?",
            (prepared.version.id,),
        ).fetchone()["status"]
    assert status == "ready"
