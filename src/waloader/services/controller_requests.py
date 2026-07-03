"""Transactional UI/CLI requests executed only by the runtime controller."""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path

from waloader.config import AppConfig
from waloader.db import Database
from waloader.runtime import RuntimeCommandError, RuntimeCommandService
from waloader.services.authorization import AuthorizationService, Principal
from waloader.services.deployments import DeploymentResult


class ControllerRequestService:
    """Queue authorized runtime mutations and wait for controller results."""

    def __init__(self, database: Database, config: AppConfig) -> None:
        self.database = database
        self.config = config
        self.authorization = AuthorizationService(database)
        self.commands = RuntimeCommandService(database)

    def stop(self, principal: Principal, app_id: int) -> None:
        self.authorization.require_app_owner(principal, app_id)
        self._execute("app.stop", principal, app_id)

    def resume(self, principal: Principal, app_id: int) -> str:
        self.authorization.require_app_owner(principal, app_id)
        result = self._execute("app.resume", principal, app_id)
        return _text_result(result, "url")

    def restart(self, principal: Principal, app_id: int) -> str:
        self.authorization.require_app_owner(principal, app_id)
        result = self._execute("app.restart", principal, app_id)
        return _text_result(result, "url")

    def reconcile(self, principal: Principal) -> dict[str, object]:
        self.authorization.require_admin(principal)
        return self._execute("reconcile", principal, None)

    def deploy(
        self,
        *,
        principal: Principal,
        app_id: int,
        bundle_payload: bytes,
        sdk_project_dir: Path,
        attachment_uploads: dict[str, bytes] | None = None,
        kind: str = "create",
    ) -> DeploymentResult:
        """Stage bounded uploads, then let the controller prepare and deploy them."""
        del sdk_project_dir
        self.authorization.require_app_owner(principal, app_id)
        attachments = attachment_uploads or {}
        self._validate_upload_sizes(bundle_payload, attachments)
        request_key = uuid.uuid4().hex
        staging = self.config.paths.tmp_dir / "runtime-commands" / request_key
        staging.mkdir(mode=0o700, parents=True, exist_ok=False)
        enqueued = False
        try:
            bundle_path = staging / "bundle"
            _write_owned_upload(bundle_path, bundle_payload)
            attachment_paths: dict[str, str] = {}
            attachment_dir = staging / "attachments"
            for index, (name, content) in enumerate(sorted(attachments.items())):
                attachment_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                path = attachment_dir / f"{index:06d}"
                _write_owned_upload(path, content)
                attachment_paths[name] = self._relative(path)
            command_id = self.commands.enqueue(
                idempotency_key=f"app-deploy-{request_key}",
                command="app.deploy",
                app_id=app_id,
                requested_by=principal.user_id,
                payload={
                    "bundle_relative_path": self._relative(bundle_path),
                    "attachment_relative_paths": attachment_paths,
                    "kind": kind,
                    "staging_relative_path": self._relative(staging),
                },
                require_live_controller=True,
            )
            enqueued = True
            result = self.commands.wait(
                command_id,
                timeout_seconds=self.config.runtime.command_timeout_seconds,
                poll_seconds=self.config.runtime.command_poll_seconds,
            )
        finally:
            if not enqueued:
                shutil.rmtree(staging, ignore_errors=True)
        return DeploymentResult(
            deployment_id=_int_result(result, "deployment_id"),
            app_id=_int_result(result, "app_id"),
            version_id=_int_result(result, "version_id"),
            version_number=_int_result(result, "version_number"),
            port=_int_result(result, "port"),
            url=_text_result(result, "url"),
            rolled_back=_bool_result(result, "rolled_back"),
        )

    def soft_delete(
        self,
        *,
        principal: Principal,
        app_id: int,
        confirmed: bool,
    ) -> None:
        self.authorization.require_app_owner(principal, app_id)
        self._execute(
            "app.soft_delete",
            principal,
            app_id,
            payload={"confirmed": confirmed},
        )

    def restore(
        self,
        *,
        principal: Principal,
        app_id: int,
        confirmed: bool,
    ) -> None:
        self.authorization.require_app_owner(principal, app_id)
        self._execute(
            "app.restore",
            principal,
            app_id,
            payload={"confirmed": confirmed},
        )

    def hard_delete(
        self,
        *,
        principal: Principal,
        app_id: int,
        confirmed: bool,
    ) -> bool:
        self.authorization.require_admin(principal)
        result = self._execute(
            "app.hard_delete",
            principal,
            None,
            payload={"app_id": app_id, "confirmed": confirmed},
        )
        return _bool_result(result, "deleted")

    def run_maintenance(self, principal: Principal) -> dict[str, object]:
        self.authorization.require_admin(principal)
        return self._execute(
            "maintenance.run",
            principal,
            None,
            payload={"force": True},
        )

    def _execute(
        self,
        command: str,
        principal: Principal,
        app_id: int | None,
        *,
        payload: dict[str, object] | None = None,
    ) -> dict[str, object]:
        command_id = self.commands.enqueue(
            idempotency_key=f"{command}-{uuid.uuid4().hex}",
            command=command,
            app_id=app_id,
            requested_by=principal.user_id,
            payload=payload,
            require_live_controller=True,
        )
        return self.commands.wait(
            command_id,
            timeout_seconds=self.config.runtime.command_timeout_seconds,
            poll_seconds=self.config.runtime.command_poll_seconds,
        )

    def _relative(self, path: Path) -> str:
        root = self.config.paths.data_dir.resolve()
        resolved = path.resolve()
        try:
            return resolved.relative_to(root).as_posix()
        except ValueError as exc:
            raise RuntimeCommandError(
                "runtime command staging escaped the WALoader data directory"
            ) from exc

    def _validate_upload_sizes(
        self,
        bundle_payload: bytes,
        attachments: dict[str, bytes],
    ) -> None:
        mebibyte = 1024 * 1024
        if len(bundle_payload) > self.config.uploads.max_markdown_bundle_mb * mebibyte:
            raise RuntimeCommandError("Markdown bundle exceeds the configured limit")
        if len(attachments) > self.config.uploads.max_bundle_attachments:
            raise RuntimeCommandError("too many project attachments")
        total = 0
        for name, content in attachments.items():
            if not isinstance(name, str) or not name:
                raise RuntimeCommandError("project attachment name is invalid")
            if len(content) > self.config.uploads.max_bundle_attachment_mb * mebibyte:
                raise RuntimeCommandError(
                    f"project attachment exceeds the configured limit: {name}"
                )
            total += len(content)
        if total > self.config.uploads.max_bundle_attachment_total_mb * mebibyte:
            raise RuntimeCommandError(
                "project attachments exceed the configured total limit"
            )


def _text_result(result: dict[str, object], key: str) -> str:
    value = result.get(key)
    if not isinstance(value, str):
        raise RuntimeCommandError(f"runtime command result is missing {key}")
    return value


def _int_result(result: dict[str, object], key: str) -> int:
    value = result.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise RuntimeCommandError(f"runtime command result is missing {key}")
    return value


def _bool_result(result: dict[str, object], key: str) -> bool:
    value = result.get(key)
    if not isinstance(value, bool):
        raise RuntimeCommandError(f"runtime command result is missing {key}")
    return value


def _write_owned_upload(path: Path, content: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(content)
