"""Validated SQLite snapshots and safe database restoration."""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from avite.errors import AviteError, BackupError

if TYPE_CHECKING:
    from avite.memory.database import Database

_BACKUP_NAME = re.compile(
    r"^avite-(?P<kind>manual|daily|pre-migration|pre-restore)-"
    r"(?P<timestamp>\d{8}T\d{6}Z)-(?P<token>[a-f0-9]{8})\.db$"
)


@dataclass(frozen=True)
class BackupInfo:
    id: str
    kind: str
    created_at: str
    size_bytes: int
    schema_version: int


def _validate_connection(connection: sqlite3.Connection) -> int:
    from avite.memory.database import SCHEMA_VERSION

    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if not 1 <= version <= SCHEMA_VERSION:
            raise BackupError(
                f"Unsupported database backup schema v{version}; Avite supports v1 through v{SCHEMA_VERSION}."
            )
        result = [row[0] for row in connection.execute("PRAGMA integrity_check")]
        if result != ["ok"]:
            raise BackupError("Database backup failed its SQLite integrity check.")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise BackupError("Database backup contains invalid foreign-key references.")
        return version
    except sqlite3.Error as exc:
        raise BackupError(f"Database backup is not a readable SQLite database: {exc}") from exc


def _open_readonly(path: Path) -> sqlite3.Connection:
    connection = None
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection
    except sqlite3.Error as exc:
        if connection is not None:
            connection.close()
        raise BackupError(f"Could not open database backup '{path.name}': {exc}") from exc


def _new_backup_path(directory: Path, kind: str) -> tuple[Path, str]:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    while True:
        name = f"avite-{kind}-{timestamp}-{uuid.uuid4().hex[:8]}.db"
        path = directory / name
        if not path.exists():
            return path, timestamp


def _snapshot_connection(
    source: sqlite3.Connection, directory: Path, kind: str,
) -> BackupInfo:
    if kind not in {"manual", "daily", "pre-migration", "pre-restore"}:
        raise ValueError(f"Unsupported backup type: {kind}")
    temporary: Path | None = None
    destination: sqlite3.Connection | None = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(prefix=".avite-backup-", suffix=".tmp", dir=directory)
        os.close(fd)
        temporary = Path(temporary_name)
        destination = sqlite3.connect(temporary, timeout=5.0, isolation_level=None)
        source.backup(destination, pages=128, sleep=0.05)
        destination.commit()
        version = _validate_connection(destination)
        destination.close()
        destination = None
        path, timestamp = _new_backup_path(directory, kind)
        os.rename(temporary, path)
        temporary = None
        return BackupInfo(path.name, kind, timestamp, path.stat().st_size, version)
    except (OSError, sqlite3.Error) as exc:
        raise BackupError(f"Could not create a verified {kind} database backup: {exc}") from exc
    finally:
        if destination is not None:
            destination.close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _backup_path(directory: Path, backup_id: str) -> Path:
    if not _BACKUP_NAME.fullmatch(backup_id):
        raise BackupError("Invalid backup ID. Use an ID shown by 'backups'.")
    path = directory / backup_id
    if path.is_symlink() or not path.is_file():
        raise BackupError(f"Database backup '{backup_id}' does not exist as a regular file.")
    return path


def _prepare_candidate(backup_path: Path, work_dir: Path) -> Path:
    from avite.memory.database import Database

    candidate: Path | None = None
    destination: sqlite3.Connection | None = None
    source: sqlite3.Connection | None = None
    try:
        work_dir.mkdir(parents=True, exist_ok=True)
        source = _open_readonly(backup_path)
        _validate_connection(source)
        fd, candidate_name = tempfile.mkstemp(prefix=".avite-restore-", suffix=".db", dir=work_dir)
        os.close(fd)
        candidate = Path(candidate_name)
        destination = sqlite3.connect(candidate, timeout=5.0, isolation_level=None)
        source.backup(destination, pages=128, sleep=0.05)
        destination.commit()
        destination.close()
        destination = None
        source.close()
        source = None
        migrated = Database(candidate, backup_before_migration=False)
        migrated.close()
        check = _open_readonly(candidate)
        try:
            _validate_connection(check)
        finally:
            check.close()
        return candidate
    except BackupError:
        if candidate is not None:
            candidate.unlink(missing_ok=True)
        raise
    except AviteError as exc:
        if candidate is not None:
            candidate.unlink(missing_ok=True)
        raise BackupError(f"Could not migrate the selected database backup safely: {exc}") from exc
    except (OSError, sqlite3.Error) as exc:
        if candidate is not None:
            candidate.unlink(missing_ok=True)
        raise BackupError(f"Could not validate or prepare the selected database backup: {exc}") from exc
    finally:
        if destination is not None:
            destination.close()
        if source is not None:
            source.close()


class BackupService:
    def __init__(self, database: Database, directory: Path) -> None:
        self.database = database
        self.directory = directory

    def create(self, kind: str = "manual") -> BackupInfo:
        return _snapshot_connection(self.database.conn, self.directory, kind)

    def ensure_daily_backup(self) -> BackupInfo | None:
        today = datetime.now(timezone.utc).strftime("%Y%m%d")
        for path in self.directory.glob("avite-daily-*.db"):
            match = _BACKUP_NAME.fullmatch(path.name)
            if match and match.group("timestamp").startswith(today):
                try:
                    _read_schema_version(path)
                    return None
                except BackupError:
                    continue
        return self.create("daily")

    def list(self) -> list[BackupInfo]:
        backups = []
        for path in self.directory.glob("avite-*.db"):
            match = _BACKUP_NAME.fullmatch(path.name)
            if not match or path.is_symlink() or not path.is_file():
                continue
            timestamp = match.group("timestamp")
            try:
                size = path.stat().st_size
            except OSError:
                continue
            try:
                version = _read_schema_header(path)
            except BackupError:
                version = 0
            backups.append(BackupInfo(path.name, match.group("kind"), timestamp, size, version))
        return sorted(backups, key=lambda backup: backup.created_at, reverse=True)

    def get(self, backup_id: str) -> BackupInfo:
        path = _backup_path(self.directory, backup_id)
        version = _read_schema_version(path)
        match = _BACKUP_NAME.fullmatch(path.name)
        return BackupInfo(path.name, match.group("kind"), match.group("timestamp"), path.stat().st_size, version)

    def restore(self, backup_id: str) -> BackupInfo:
        if self.database._depth:
            raise BackupError("Cannot restore while a database transaction is active.")
        info = self.get(backup_id)
        backup_path = _backup_path(self.directory, backup_id)
        candidate = _prepare_candidate(backup_path, Path(self.database.path).parent)
        try:
            self.create("pre-restore")
            source = sqlite3.connect(candidate, timeout=5.0)
            try:
                source.backup(self.database.conn, pages=128, sleep=0.05)
            finally:
                source.close()
            _validate_connection(self.database.conn)
            return info
        except sqlite3.Error as exc:
            raise BackupError(f"Could not restore database backup '{backup_id}': {exc}") from exc
        finally:
            candidate.unlink(missing_ok=True)

    @classmethod
    def restore_database_file(cls, database_path: Path, directory: Path, backup_id: str) -> BackupInfo:
        backup_path = _backup_path(directory, backup_id)
        source_info = cls._inspect(backup_path)
        candidate = _prepare_candidate(backup_path, database_path.parent)
        preserved: list[tuple[Path, Path]] = []
        token = uuid.uuid4().hex[:8]
        try:
            for original in (database_path, Path(f"{database_path}-wal"), Path(f"{database_path}-shm")):
                if original.is_symlink() or (original.exists() and not original.is_file()):
                    raise BackupError(f"Refusing to replace non-regular database path '{original.name}'.")
                if not original.exists():
                    continue
                saved = directory / f"avite-preserved-{token}{original.name[len(database_path.name):] or '.db'}"
                if saved.exists():
                    raise BackupError("Could not reserve a unique name to preserve the existing database.")
                os.rename(original, saved)
                preserved.append((original, saved))
            os.rename(candidate, database_path)
            candidate = None
            return source_info
        except (OSError, sqlite3.Error, BackupError) as exc:
            rollback_errors = []
            if not database_path.exists():
                for original, saved in reversed(preserved):
                    if saved.exists():
                        try:
                            os.rename(saved, original)
                        except OSError as rollback_error:
                            rollback_errors.append(f"{saved.name}: {rollback_error}")
            if rollback_errors:
                raise BackupError(
                    f"Restore failed ({exc}); preserved files could not all be moved back: "
                    + "; ".join(rollback_errors)
                ) from exc
            if isinstance(exc, BackupError):
                raise
            raise BackupError(f"Could not safely restore database backup '{backup_id}': {exc}") from exc
        finally:
            if candidate is not None:
                candidate.unlink(missing_ok=True)

    @staticmethod
    def _inspect(path: Path) -> BackupInfo:
        match = _BACKUP_NAME.fullmatch(path.name)
        version = _read_schema_version(path)
        return BackupInfo(path.name, match.group("kind"), match.group("timestamp"), path.stat().st_size, version)


def _read_schema_version(path: Path) -> int:
    connection = _open_readonly(path)
    try:
        return _validate_connection(connection)
    finally:
        connection.close()


def _read_schema_header(path: Path) -> int:
    from avite.memory.database import SCHEMA_VERSION

    connection = _open_readonly(path)
    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        return version if 1 <= version <= SCHEMA_VERSION else 0
    except sqlite3.Error:
        return 0
    finally:
        connection.close()
