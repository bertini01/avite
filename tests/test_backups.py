import sqlite3

import pytest

from avite.core.commands import Origin
from avite.errors import DatabaseOpenError
from avite.interface import cli
from avite.memory.backups import BackupService
from avite.memory.database import MIGRATIONS, SCHEMA_VERSION, Database


def _create_old_database(path, target_version=6):
    connection = sqlite3.connect(path)
    for version, script in MIGRATIONS:
        if version > target_version:
            break
        connection.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {version};\nCOMMIT;")
    if target_version >= 3:
        connection.execute(
            "INSERT INTO memories (id, content, created_at, updated_at) VALUES "
            "(19, 'Keep my memory', 'created', 'updated')"
        )
    else:
        connection.execute(
            "INSERT INTO memories (id, content, created_at) VALUES (19, 'Keep my memory', 'created')"
        )
    if target_version >= 3:
        connection.execute(
            "INSERT INTO drafts (id, channel, platform, recipient, subject, body, created_at, updated_at) "
            "VALUES (23, 'email', 'email', 'person@example.com', 'Keep', 'Draft', 'created', 'updated')"
        )
    connection.execute(
        "INSERT INTO approval_requests "
        "(id, action_type, payload_json, payload_hash, status, requested_by, created_at) "
        "VALUES (29, 'email.send', '{}', ?, 'pending', 'user', 'created')",
        ("a" * 64,),
    )
    connection.execute(
        "INSERT INTO audit_log (id, ts, origin, event, outcome, details_json) "
        "VALUES (31, 'created', 'user', 'keep', 'ok', '{}')"
    )
    connection.commit()
    connection.close()


def test_daily_and_manual_backup_commands_and_restore_are_end_to_end(app, desktop):
    daily_count = sum(info.kind == "daily" for info in app.backups.list())
    assert app.backups.ensure_daily_backup() is None
    assert sum(info.kind == "daily" for info in app.backups.list()) == daily_count
    first = app.memory.remember("I prefer short emails").memory
    result = app.assistant.handle("backup")
    assert result.ok and result.data.kind == "manual"
    backup_id = result.data.id

    app.memory.remember("This should be kept in the pre-restore copy")
    desktop.confirm_answers = [False]
    cancelled = app.assistant.handle(f"restore {backup_id}")
    assert not cancelled.ok and "Nothing was changed" in cancelled.message
    assert len(app.memory.recall()) == 2

    desktop.confirm_answers = [True]
    restored = app.assistant.handle(f"restore {backup_id}")
    assert restored.ok and restored.should_exit
    assert [memory.content for memory in app.memory.recall()] == [first.content]

    backups = app.backups.list()
    pre_restore = next(backup for backup in backups if backup.kind == "pre-restore")
    connection = sqlite3.connect(app.settings.backups_dir / pre_restore.id)
    try:
        assert connection.execute("SELECT content FROM memories WHERE content LIKE 'This should%'").fetchone()[0] \
            == "This should be kept in the pre-restore copy"
    finally:
        connection.close()

    listed = app.assistant.handle("backups")
    assert listed.ok and backup_id in listed.message
    assert any(info.kind == "daily" for info in listed.data)


def test_model_cannot_create_or_restore_backups(app):
    backup = app.backups.create()
    for command in ("backup", f"restore {backup.id}"):
        result = app.dispatcher.handle(command, Origin.MODEL)
        assert not result.ok
    assert not any(info.kind == "pre-restore" for info in app.backups.list())


def test_corrupt_backup_is_rejected_without_changing_live_database(app):
    memory = app.memory.remember("Preserve live data").memory
    backup = app.backups.create()
    (app.settings.backups_dir / backup.id).write_bytes(b"not a sqlite database")

    result = app.assistant.handle(f"restore {backup.id}")

    assert not result.ok
    assert app.memory.get(memory.id) == memory
    assert not any(info.kind == "pre-restore" for info in app.backups.list())


def test_current_schema_migration_creates_a_verified_pre_migration_snapshot(tmp_path):
    path = tmp_path / "data" / "avite.db"
    path.parent.mkdir()
    _create_old_database(path)

    database = Database(path)
    try:
        assert database.schema_version == SCHEMA_VERSION
        service = BackupService(database, path.parent / "backups")
        pre_migration = [info for info in service.list() if info.kind == "pre-migration"]
        versions = sorted(info.schema_version for info in pre_migration)
        assert versions == list(range(6, SCHEMA_VERSION))
        backup = next(info for info in pre_migration if info.schema_version == 6)
        connection = sqlite3.connect(path.parent / "backups" / backup.id)
        try:
            assert connection.execute("SELECT id, content FROM memories WHERE id = 19").fetchone() \
                == (19, "Keep my memory")
            assert connection.execute("SELECT id, body FROM drafts WHERE id = 23").fetchone() == (23, "Draft")
            assert connection.execute("SELECT id, status FROM approval_requests WHERE id = 29").fetchone() \
                == (29, "pending")
            assert connection.execute("SELECT id, event FROM audit_log WHERE id = 31").fetchone() == (31, "keep")
        finally:
            connection.close()
    finally:
        database.close()


def test_migration_refuses_to_run_if_pre_migration_backup_cannot_be_created(tmp_path):
    path = tmp_path / "data" / "avite.db"
    path.parent.mkdir()
    _create_old_database(path)
    (path.parent / "backups").write_text("not a directory")

    with pytest.raises(DatabaseOpenError, match="No migration was run"):
        Database(path)

    connection = sqlite3.connect(path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
        assert connection.execute("SELECT content FROM memories WHERE id = 19").fetchone()[0] == "Keep my memory"
    finally:
        connection.close()


def test_startup_restore_recovers_corrupt_database_and_preserves_it(settings, app, monkeypatch, capsys):
    memory = app.memory.remember("Recoverable memory").memory
    backup = app.backups.create()
    app.close()
    original_bytes = b"corrupt database that must be preserved"
    settings.db_path.write_bytes(original_bytes)
    sidecar = settings.db_path.with_name(settings.db_path.name + "-wal")
    sidecar.write_bytes(b"preserve wal bytes too")
    monkeypatch.setattr(cli, "make_confirm", lambda: lambda _prompt: True)

    code = cli.main(["--data-dir", str(settings.data_dir), "--restore-backup", backup.id])

    assert code == 0
    assert "Start Avite normally" in capsys.readouterr().out
    preserved = list(settings.backups_dir.glob("avite-preserved-*.db"))
    assert any(path.read_bytes() == original_bytes for path in preserved)
    assert any(path.read_bytes() == b"preserve wal bytes too"
               for path in settings.backups_dir.glob("avite-preserved-*-wal"))
    restored = Database(settings.db_path, backup_before_migration=False)
    try:
        assert restored.execute("SELECT content FROM memories WHERE id = ?", (memory.id,)).fetchone()[0] \
            == memory.content
        assert restored.execute(
            "SELECT details_json FROM audit_log WHERE event = 'database.restore'"
        ).fetchone() is not None
    finally:
        restored.close()


def test_startup_restore_cancel_and_invalid_id_leave_existing_files_untouched(settings, app, monkeypatch, capsys):
    app.memory.remember("Do not replace this")
    app.close()
    before = settings.db_path.read_bytes()
    monkeypatch.setattr(cli, "make_confirm", lambda: lambda _prompt: False)

    assert cli.main(["--data-dir", str(settings.data_dir), "--restore-backup", "invalid"]) == 1
    assert settings.db_path.read_bytes() == before
    assert "Cancelled" in capsys.readouterr().out

    monkeypatch.setattr(cli, "make_confirm", lambda: lambda _prompt: True)
    assert cli.main(["--data-dir", str(settings.data_dir), "--restore-backup", "invalid"]) == 2
    assert settings.db_path.read_bytes() == before
    assert "Invalid backup ID" in capsys.readouterr().err


def test_older_backup_is_migrated_before_atomic_startup_restore(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    path = data_dir / "avite.db"
    _create_old_database(path)
    database = Database(path)
    service = BackupService(database, data_dir / "backups")
    old_backup = min(
        (info for info in service.list() if info.kind == "pre-migration"),
        key=lambda info: info.schema_version,
    )
    database.close()

    restored = BackupService.restore_database_file(path, data_dir / "backups", old_backup.id)

    assert restored.schema_version == 6
    check = Database(path, backup_before_migration=False)
    try:
        assert check.schema_version == SCHEMA_VERSION
        assert check.execute("SELECT content FROM memories WHERE id = 19").fetchone()[0] == "Keep my memory"
    finally:
        check.close()


def test_snapshot_is_created_before_every_migration_version(tmp_path):
    path = tmp_path / "data" / "avite.db"
    path.parent.mkdir()
    _create_old_database(path, target_version=1)

    database = Database(path)
    try:
        versions = sorted(info.schema_version for info in BackupService(database, path.parent / "backups").list()
                          if info.kind == "pre-migration")
        assert versions == list(range(1, SCHEMA_VERSION))
    finally:
        database.close()
