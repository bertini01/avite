import sqlite3

import pytest

from avite.errors import DatabaseVersionError
from avite.memory.database import SCHEMA_VERSION, Database
from avite.security.audit import AuditLog


def test_migration_creates_schema(tmp_path):
    db = Database(tmp_path / "a.db")
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"memories", "drafts", "approval_requests", "audit_log"} <= tables
    assert db.schema_version == SCHEMA_VERSION
    db.close()


def test_reopen_is_idempotent(tmp_path):
    path = tmp_path / "a.db"
    Database(path).close()
    db = Database(path)
    assert db.schema_version == SCHEMA_VERSION
    db.close()


def test_refuses_newer_schema(tmp_path):
    path = tmp_path / "a.db"
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(DatabaseVersionError):
        Database(path)


def test_transaction_rolls_back_on_error(tmp_path):
    db = Database(tmp_path / "a.db")
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.execute("INSERT INTO memories (content, created_at) VALUES ('x', 'now')")
            with db.transaction():  # nested: must not commit on its own
                db.execute("INSERT INTO memories (content, created_at) VALUES ('y', 'now')")
            raise RuntimeError("boom")
    assert db.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0
    db.close()


def test_audit_log_is_append_only(tmp_path):
    db = Database(tmp_path / "a.db")
    AuditLog(db).record("test.event", origin="user", outcome="ok", details={"k": "v"})
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE audit_log SET outcome = 'tampered'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM audit_log")
    assert AuditLog(db).recent()[0].outcome == "ok"
    db.close()


def test_invalid_approval_status_rejected_by_schema(tmp_path):
    db = Database(tmp_path / "a.db")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO approval_requests (action_type, payload_json, payload_hash, status, requested_by, created_at)"
            " VALUES ('email.send', '{}', ?, 'sent', 'user', 'now')",
            ("0" * 64,),
        )
    db.close()
