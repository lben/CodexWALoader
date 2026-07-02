from __future__ import annotations

import json
from pathlib import Path

import pytest

from waloader.services.auth_gate import AuthGateError, create_gate_launch


def test_gate_launch_always_wraps_child_entrypoint(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    entrypoint = source / "app.py"
    entrypoint.write_text("raise RuntimeError('must not run before gate')\n")
    result = create_gate_launch(
        runtime_dir=tmp_path / "runtime",
        python_binary="child-python",
        app_id=7,
        app_slug="positions",
        version=3,
        source_dir=source,
        entrypoint=entrypoint,
        database_path=tmp_path / "waloader.db",
        authentication_required=True,
        host="127.0.0.1",
        port=8610,
        base_url_path="/apps/positions/",
        parent_environment={"EXISTING": "preserved"},
    )
    assert result.command[:4] == (
        "child-python",
        "-m",
        "streamlit",
        "run",
    )
    assert str(result.wrapper_path) in result.command
    assert str(entrypoint) not in result.command
    assert result.wrapper_path.read_text() == (
        "from waloader_sdk.auth import run_gated_app\n\nrun_gated_app()\n"
    )
    context = json.loads(result.context_path.read_text())
    assert context["entrypoint"] == str(entrypoint)
    assert context["authentication_required"] is True
    assert context["login_attempts"] == 5
    assert context["login_window_minutes"] == 15
    assert result.environment["EXISTING"] == "preserved"
    assert result.environment["WALOADER_CONTEXT_FILE"] == str(result.context_path)
    assert result.command[-2:] == ("--server.baseUrlPath", "apps/positions")


def test_gate_rejects_entrypoint_escape(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    outside = tmp_path / "outside.py"
    with pytest.raises(AuthGateError, match="outside"):
        create_gate_launch(
            runtime_dir=tmp_path / "runtime",
            python_binary="python",
            app_id=1,
            app_slug="app",
            version=1,
            source_dir=source,
            entrypoint=outside,
            database_path=tmp_path / "waloader.db",
            authentication_required=False,
            host="127.0.0.1",
            port=8601,
        )
