"""Verified directory backups and staged, rollback-safe restore."""

from __future__ import annotations

import hashlib
import json
import platform
import re
import shutil
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from waloader import __version__
from waloader.config import AppConfig
from waloader.db import Database
from waloader.paths import PathSafetyError, normalize_relative_path

BACKUP_FORMAT_VERSION = 1
_STATE_DIRECTORIES = ("apps", "attachments", "uploads", "deleted-apps")


class BackupError(RuntimeError):
    """Raised when backup or restore validation cannot be satisfied."""


@dataclass(frozen=True, slots=True)
class BackupInfo:
    name: str
    path: Path
    created_at: str
    state_generation: int
    size_bytes: int
    valid: bool
    error: str = ""


@dataclass(frozen=True, slots=True)
class RestorePlan:
    backup: BackupInfo
    target_data_dir: Path
    safety_backup_required: bool
    external_prerequisites: tuple[str, ...]
    replaced_items: tuple[str, ...]


class BackupService:
    def __init__(self, database: Database, config: AppConfig) -> None:
        self.database = database
        self.config = config

    def create(self, *, name: str | None = None) -> BackupInfo:
        """Create and verify a complete backup before atomic publication."""
        now = datetime.now(UTC)
        backup_name = ""
        destination: Path | None = None
        staging = self.config.paths.backups_dir / f".incomplete-{uuid.uuid4().hex}"
        staging.mkdir(parents=True, exist_ok=False)
        try:
            with self.database.maintenance():
                generation = self._generation()
                backup_name = _backup_name(name, now, generation)
                destination = self.config.paths.backups_dir / backup_name
                if destination.exists():
                    raise BackupError(f"backup already exists: {backup_name}")
                state = staging / "state"
                state.mkdir()
                self._backup_database(state / "waloader.db")
                _write_json(state / "config.json", self._portable_config())
                self._copy_state(state)
                files = _file_manifest(staging)
                external = self._external_prerequisites()
                manifest: dict[str, object] = {
                    "backup_format_version": BACKUP_FORMAT_VERSION,
                    "backup_name": backup_name,
                    "created_at": _time(now),
                    "state_generation": generation,
                    "waloader_version": __version__,
                    "schema_migrations": list(
                        self._schema_migrations(state / "waloader.db")
                    ),
                    "platform": platform.platform(),
                    "python_version": platform.python_version(),
                    "included": [
                        "sqlite",
                        "nonsecret_config",
                        "app_versions_sources_manifests",
                        "datasets",
                        "user_attachments",
                        "deleted_app_archives",
                    ],
                    "excluded": [
                        "logs",
                        "runtime_virtual_environments",
                        "uv_cache",
                        "temporary_files",
                        "private_file_contents",
                    ],
                    "external_prerequisites": list(external),
                    "files": files,
                    "size_bytes": sum(
                        _integer(value["size_bytes"], "file size")
                        for value in files.values()
                    ),
                }
                manifest["manifest_sha256"] = _manifest_hash(manifest)
                _write_json(staging / "manifest.json", manifest)
                self.verify_path(staging, expected_name=backup_name)
                staging.replace(destination)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        assert destination is not None
        info = self.verify(backup_name)
        with self.database.transaction(immediate=True) as connection:
            connection.execute(
                """
                INSERT INTO backups(
                    backup_name, state_generation, status, manifest_sha256,
                    relative_path, size_bytes, verified_at
                ) VALUES (?, ?, 'valid', ?, ?, ?, ?)
                ON CONFLICT(backup_name) DO UPDATE SET
                    status = 'valid',
                    manifest_sha256 = excluded.manifest_sha256,
                    size_bytes = excluded.size_bytes,
                    verified_at = excluded.verified_at
                """,
                (
                    info.name,
                    info.state_generation,
                    _read_manifest(destination)["manifest_sha256"],
                    f"backups/{info.name}",
                    info.size_bytes,
                    _time(datetime.now(UTC)),
                ),
            )
        return info

    def create_if_changed(self) -> BackupInfo | None:
        valid = [item for item in self.list() if item.valid]
        current_generation = self._generation()
        if valid and valid[0].state_generation == current_generation:
            return None
        return self.create()

    def list(self) -> tuple[BackupInfo, ...]:
        result: list[BackupInfo] = []
        for path in self.config.paths.backups_dir.iterdir():
            if not path.is_dir() or path.name.startswith("."):
                continue
            try:
                result.append(self.verify(path.name))
            except BackupError as exc:
                result.append(BackupInfo(path.name, path, "", -1, 0, False, str(exc)))
        return tuple(
            sorted(result, key=lambda item: (item.created_at, item.name), reverse=True)
        )

    def verify(self, name: str) -> BackupInfo:
        path = self.config.paths.backups_dir / _safe_backup_component(name)
        return self.verify_path(path, expected_name=name)

    def verify_path(
        self,
        path: Path,
        *,
        expected_name: str | None = None,
    ) -> BackupInfo:
        if not path.is_dir() or path.is_symlink():
            raise BackupError("backup directory is missing or unsafe")
        manifest = _read_manifest(path)
        if manifest.get("backup_format_version") != BACKUP_FORMAT_VERSION:
            raise BackupError("unsupported backup format")
        name = str(manifest.get("backup_name", ""))
        if expected_name is not None and name != expected_name:
            raise BackupError("backup name does not match its manifest")
        claimed = str(manifest.get("manifest_sha256", ""))
        if claimed != _manifest_hash(manifest):
            raise BackupError("backup manifest checksum is invalid")
        raw_files = manifest.get("files")
        if not isinstance(raw_files, dict):
            raise BackupError("backup file manifest is invalid")
        declared: set[str] = set()
        total = 0
        for item in path.rglob("*"):
            if item.is_symlink():
                raise BackupError("backup contains a symlink")
            if not item.is_file() and not item.is_dir():
                raise BackupError("backup contains a special filesystem entry")
        for relative, metadata in raw_files.items():
            if not isinstance(relative, str) or not isinstance(metadata, dict):
                raise BackupError("backup file entry is invalid")
            _validate_backup_relative(relative)
            file_path = path.joinpath(*PurePosixPath(relative).parts)
            if not file_path.is_file() or file_path.is_symlink():
                raise BackupError(f"backup file is missing or unsafe: {relative}")
            size = file_path.stat().st_size
            digest = _sha256(file_path)
            declared_size = _integer(metadata.get("size_bytes"), "file size")
            declared_hash = metadata.get("sha256")
            if (
                not isinstance(declared_hash, str)
                or not re.fullmatch(r"[0-9a-f]{64}", declared_hash)
                or size != declared_size
                or digest != declared_hash
            ):
                raise BackupError(f"backup file checksum failed: {relative}")
            declared.add(relative)
            total += size
        actual = {
            item.relative_to(path).as_posix()
            for item in path.rglob("*")
            if item.is_file() and item != path / "manifest.json"
        }
        if actual != declared:
            raise BackupError("backup contains undeclared or missing files")
        database_path = path / "state" / "waloader.db"
        if _integrity(database_path) != "ok":
            raise BackupError("backup database integrity check failed")
        if _integer(manifest.get("size_bytes"), "aggregate size") != total:
            raise BackupError("backup aggregate size is invalid")
        return BackupInfo(
            name=name,
            path=path,
            created_at=str(manifest.get("created_at", "")),
            state_generation=_integer(
                manifest.get("state_generation"),
                "state generation",
            ),
            size_bytes=total,
            valid=True,
        )

    def apply_retention(self, *, now: datetime | None = None) -> tuple[str, ...]:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        valid = [item for item in self.list() if item.valid]
        if not valid:
            return ()
        newest = valid[0].name
        deleted: list[str] = []
        for item in valid[1:]:
            created = _parse_time(item.created_at)
            if (
                item.name != newest
                and created is not None
                and (current - created).days >= self.config.retention.backup_days
            ):
                shutil.rmtree(item.path)
                deleted.append(item.name)
        if deleted:
            with self.database.transaction(immediate=True) as connection:
                connection.executemany(
                    "DELETE FROM backups WHERE backup_name = ?",
                    ((name,) for name in deleted),
                )
        return tuple(deleted)

    def _generation(self) -> int:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT value FROM state_meta WHERE key = 'generation'"
            ).fetchone()
        if row is None:
            raise BackupError("state generation is missing")
        return int(row[0])

    def _backup_database(self, destination: Path) -> None:
        with self.database.connect() as source:
            target = sqlite3.connect(destination)
            try:
                source.backup(target)
                result = target.execute("PRAGMA integrity_check").fetchone()
                if result is None or result[0] != "ok":
                    raise BackupError("SQLite backup integrity check failed")
                target.commit()
                target.execute("PRAGMA journal_mode = DELETE")
            finally:
                target.close()

    def _copy_state(self, state: Path) -> None:
        for name in _STATE_DIRECTORIES:
            source = self.config.paths.data_dir / name
            destination = state / name
            if source.exists():
                _copy_tree(
                    source,
                    destination,
                    exclude_runtime=name in {"apps", "deleted-apps"},
                )
            else:
                destination.mkdir(parents=True)

    def _portable_config(self) -> dict[str, object]:
        value = self.config.safe_dict()
        value["paths"] = {"data_dir": "."}
        uv = value.get("uv")
        if isinstance(uv, dict):
            uv["cache_dir"] = "<derived-data-dir>/uv-cache"
        return value

    def _external_prerequisites(self) -> tuple[str, ...]:
        values = (
            self.config.uv.config_file,
            self.config.uv.ssl_cert_file,
            self.config.uv.ssl_cert_dir,
        )
        return tuple(value for value in values if value)

    @staticmethod
    def _schema_migrations(database_path: Path) -> tuple[str, ...]:
        uri = f"{database_path.resolve(strict=False).as_uri()}?mode=ro&immutable=1"
        connection = sqlite3.connect(uri, uri=True)
        try:
            return tuple(
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM schema_migrations ORDER BY name"
                )
            )
        finally:
            connection.close()


class RestoreService:
    def __init__(
        self,
        database: Database,
        config: AppConfig,
        *,
        after_switch: Callable[[str], None] | None = None,
    ) -> None:
        self.database = database
        self.config = config
        self.backups = BackupService(database, config)
        self.after_switch = after_switch

    def plan(self, name: str) -> RestorePlan:
        info = self.backups.verify(name)
        manifest = _read_manifest(info.path)
        prerequisites = manifest.get("external_prerequisites")
        if not isinstance(prerequisites, list) or not all(
            isinstance(value, str) for value in prerequisites
        ):
            raise BackupError("backup external prerequisites are invalid")
        migrations = manifest.get("schema_migrations")
        if not isinstance(migrations, list) or not all(
            isinstance(value, str) for value in migrations
        ):
            raise BackupError("backup schema migration list is invalid")
        unsupported = set(migrations) - set(Database.available_migrations())
        if unsupported:
            raise BackupError("backup database schema is newer than this WALoader")
        free = shutil.disk_usage(self.config.paths.data_dir.parent).free
        if free < info.size_bytes * 2:
            raise BackupError("insufficient free space for staged restore")
        return RestorePlan(
            backup=info,
            target_data_dir=self.config.paths.data_dir,
            safety_backup_required=True,
            external_prerequisites=tuple(prerequisites),
            replaced_items=("waloader.db", *_STATE_DIRECTORIES),
        )

    def verify(self, name: str) -> BackupInfo:
        return self.backups.verify(name)

    def apply(self, name: str, *, confirmed: bool) -> RestorePlan:
        if not confirmed:
            raise BackupError("restore apply requires explicit confirmation")
        plan = self.plan(name)
        self._require_stopped()
        self.backups.create(name=f"pre-restore-{uuid.uuid4().hex[:12]}")
        stage = self.config.paths.tmp_dir / f"restore-{uuid.uuid4().hex}"
        rollback = self.config.paths.tmp_dir / f"restore-rollback-{uuid.uuid4().hex}"
        stage.mkdir(parents=True)
        rollback.mkdir(parents=True)
        switched: list[str] = []
        try:
            source_state = plan.backup.path / "state"
            shutil.copy2(source_state / "waloader.db", stage / "waloader.db")
            for item in _STATE_DIRECTORIES:
                _copy_tree(source_state / item, stage / item)
            self._prepare_database(stage / "waloader.db")
            with self.database.maintenance():
                self._require_stopped()
                for item in ("waloader.db", *_STATE_DIRECTORIES):
                    target = self.config.paths.data_dir / item
                    old = rollback / item
                    replacement = stage / item
                    if target.exists():
                        old.parent.mkdir(parents=True, exist_ok=True)
                        target.replace(old)
                    try:
                        replacement.replace(target)
                    except BaseException:
                        if old.exists():
                            old.replace(target)
                        raise
                    switched.append(item)
                    if self.after_switch is not None:
                        self.after_switch(item)
                for suffix in ("-wal", "-shm"):
                    Path(f"{self.config.paths.database_path}{suffix}").unlink(
                        missing_ok=True
                    )
                if _integrity(self.config.paths.database_path) != "ok":
                    raise BackupError("restored database integrity check failed")
        except BaseException:
            self._rollback_switch(switched, rollback, stage)
            raise
        finally:
            shutil.rmtree(stage, ignore_errors=True)
            shutil.rmtree(rollback, ignore_errors=True)
        return plan

    def _require_stopped(self) -> None:
        with self.database.connect() as connection:
            lease = connection.execute(
                "SELECT expires_at FROM controller_leases WHERE name = 'controller'"
            ).fetchone()
            active_pids = int(
                connection.execute(
                    "SELECT COUNT(*) FROM runtime_processes WHERE pid IS NOT NULL"
                ).fetchone()[0]
            )
        if lease is not None:
            expires = _parse_time(str(lease["expires_at"]))
            if expires is not None and expires > datetime.now(UTC):
                raise BackupError("controller must be stopped before restore")
        if active_pids:
            raise BackupError("all child apps must be stopped before restore")

    def _prepare_database(self, path: Path) -> None:
        Database(path).migrate()
        connection = sqlite3.connect(path)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute(
                """
                UPDATE runtime_processes
                SET pid = NULL, create_time = NULL, executable = '',
                    command_fingerprint = '', observed_state = 'stopped',
                    failure_reason = ''
                """
            )
            connection.execute(
                """
                UPDATE apps SET observed_state = 'stopped'
                WHERE deleted_at IS NULL
                """
            )
            connection.execute("DELETE FROM controller_leases")
            connection.commit()
            result = connection.execute("PRAGMA integrity_check").fetchone()
            if result is None or result[0] != "ok":
                raise BackupError("staged restore database is corrupt")
        finally:
            connection.close()
        compacted = path.with_suffix(".prepared")
        source = sqlite3.connect(path)
        target = sqlite3.connect(compacted)
        try:
            source.backup(target)
            target.commit()
        finally:
            target.close()
            source.close()
        if _integrity(compacted) != "ok":
            compacted.unlink(missing_ok=True)
            raise BackupError("compacted restore database is corrupt")
        compacted.replace(path)
        for suffix in ("-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)

    def _rollback_switch(
        self,
        switched: list[str],
        rollback: Path,
        stage: Path,
    ) -> None:
        for item in reversed(switched):
            target = self.config.paths.data_dir / item
            failed = stage / f"failed-{item}"
            if target.exists():
                failed.parent.mkdir(parents=True, exist_ok=True)
                target.replace(failed)
            old = rollback / item
            if old.exists():
                old.replace(target)


def _copy_tree(
    source: Path, destination: Path, *, exclude_runtime: bool = False
) -> None:
    if source.is_symlink():
        raise BackupError(f"state directory is a symlink: {source}")
    destination.mkdir(parents=True, exist_ok=True)
    for item in source.rglob("*"):
        relative = item.relative_to(source)
        if (
            exclude_runtime
            and len(relative.parts) >= 2
            and relative.parts[1] == "runtime"
        ):
            continue
        target = destination / relative
        if item.is_symlink():
            raise BackupError(f"state contains a symlink: {item}")
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def _file_manifest(root: Path) -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise BackupError(f"backup staging contains a symlink: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        result[relative] = {
            "size_bytes": path.stat().st_size,
            "sha256": _sha256(path),
        }
    return result


def _read_manifest(path: Path) -> dict[str, object]:
    try:
        value = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError(f"backup manifest cannot be read: {exc}") from exc
    if not isinstance(value, dict):
        raise BackupError("backup manifest root is invalid")
    return value


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _manifest_hash(manifest: dict[str, object]) -> str:
    value = {key: item for key, item in manifest.items() if key != "manifest_sha256"}
    canonical = json.dumps(value, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(canonical).hexdigest()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_backup_relative(value: str) -> None:
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or not path.parts
        or path.parts[0] != "state"
        or any(part in {"", ".", ".."} for part in path.parts)
        or "\\" in value
    ):
        raise BackupError(f"unsafe backup path: {value}")
    try:
        normalize_relative_path(value)
    except PathSafetyError as exc:
        raise BackupError(f"unsafe backup path: {value}") from exc


def _safe_backup_component(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value) is None:
        raise BackupError("backup name is unsafe")
    return value


def _backup_name(name: str | None, now: datetime, generation: int) -> str:
    if name is not None:
        return _safe_backup_component(name)
    return f"{now.strftime('%Y%m%dT%H%M%SZ')}-g{generation:08d}"


def _integrity(path: Path) -> str:
    try:
        uri = f"{path.resolve(strict=False).as_uri()}?mode=ro&immutable=1"
        connection = sqlite3.connect(uri, uri=True)
        try:
            row = connection.execute("PRAGMA integrity_check").fetchone()
            return str(row[0]) if row is not None else "missing"
        finally:
            connection.close()
    except sqlite3.Error as exc:
        return f"error: {exc}"


def _time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _integer(value: object, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise BackupError(f"backup {name} is invalid")
    return value
