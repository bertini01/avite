import hashlib
import sqlite3

import pytest

from avite.errors import DatabaseOpenError, DatabaseVersionError
from avite.hands.employment.service import EmploymentService
from avite.memory.database import MIGRATIONS, SCHEMA_VERSION, Database
from avite.memory.repositories import MemoryRepository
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
    assert db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'employment_documents'").fetchone()[0] == 1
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


@pytest.mark.parametrize("old_version", range(1, SCHEMA_VERSION))
def test_every_supported_schema_upgrades_without_losing_existing_memory_or_workflow_data(tmp_path, old_version):
    path = tmp_path / f"v{old_version}.db"
    conn = sqlite3.connect(path)
    for version, script in MIGRATIONS[:old_version]:
        conn.executescript(script + f"\nPRAGMA user_version = {version};")

    conn.execute(
        "INSERT INTO memories (id, content, created_at) VALUES (17, 'Preserve this memory', '2026-01-01T00:00:00+00:00')"
    )
    if old_version >= 3:
        conn.execute(
            "UPDATE memories SET category = 'temporary_context', source_type = 'ai_suggested', confidence = 0.7, "
            "status = 'unconfirmed', source_ref = 'migration-test', updated_at = '2026-01-02T00:00:00+00:00', "
            "expires_at = '2000-01-01T00:00:00+00:00' WHERE id = 17"
        )
    conn.execute(
        "INSERT INTO drafts (id, channel, recipient, subject, body, created_at, updated_at) "
        "VALUES (4, 'email', 'person@example.com', 'Keep', 'Draft body', 'created', 'updated')"
    )
    conn.execute(
        "INSERT INTO approval_requests "
        "(id, action_type, payload_json, payload_hash, status, requested_by, created_at) "
        "VALUES (8, 'email.send', '{}', ?, 'pending', 'user', 'created')",
        ("a" * 64,),
    )
    conn.execute(
        "INSERT INTO audit_log (id, ts, origin, event, outcome, details_json) "
        "VALUES (12, '2026-01-01T00:00:00+00:00', 'user', 'migration.test', 'ok', '{\"kept\":true}')"
    )
    conn.commit()
    conn.close()

    db = Database(path)
    assert db.schema_version == SCHEMA_VERSION
    memory = db.execute("SELECT * FROM memories WHERE id = 17").fetchone()
    assert memory["content"] == "Preserve this memory"
    if old_version >= 3:
        assert (memory["category"], memory["source_type"], memory["status"]) == (
            "temporary_context", "ai_suggested", "unconfirmed",
        )
        assert memory["source_ref"] == "migration-test"
        assert memory["expires_at"] == "2000-01-01T00:00:00+00:00"
    assert db.execute("SELECT body FROM drafts WHERE id = 4").fetchone()[0] == "Draft body"
    assert db.execute("SELECT status, payload_hash FROM approval_requests WHERE id = 8").fetchone()[:] == (
        "pending", "a" * 64,
    )
    assert db.execute("SELECT details_json FROM audit_log WHERE id = 12").fetchone()[0] == '{"kept":true}'
    assert db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'employment_evaluations'").fetchone()[0] == 1
    db.close()


def test_failed_employment_migration_rolls_back_without_changing_v7_data(tmp_path):
    path = tmp_path / "v7-conflict.db"
    conn = sqlite3.connect(path)
    for version, script in MIGRATIONS[:7]:
        conn.executescript(script + f"\nPRAGMA user_version = {version};")
    conn.execute(
        "INSERT INTO memories (id, content, created_at) VALUES (17, 'Keep this memory', 'created')"
    )
    conn.execute("CREATE TABLE employment_profile (preexisting_marker TEXT)")
    conn.execute("PRAGMA user_version = 7")
    conn.commit()
    conn.close()

    with pytest.raises(DatabaseOpenError):
        Database(path, backup_before_migration=False)

    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
    assert conn.execute("SELECT content FROM memories WHERE id = 17").fetchone()[0] == "Keep this memory"
    assert conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'employment_profile'").fetchone()[0] == "employment_profile"
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'employment_documents'").fetchone()[0] == 0
    conn.close()


def test_failed_v11_migration_rolls_back_without_changing_v10_data(tmp_path):
    path = tmp_path / "v10-conflict.db"
    conn = sqlite3.connect(path)
    for version, script in MIGRATIONS[:10]:
        conn.executescript(script + f"\nPRAGMA user_version = {version};")
    conn.execute(
        "INSERT INTO memories (id, content, created_at) VALUES (19, 'Keep v10 memory', 'created')"
    )
    conn.execute(
        "INSERT INTO employment_source_usage (source, day, request_count, last_attempt_at, retry_after_at) "
        "VALUES ('remotive', '2026-12-01', 1, 'attempted', '2026-12-02T00:00:00+00:00')"
    )
    conn.execute("CREATE TABLE employment_handoffs (preexisting_marker TEXT)")
    conn.execute("PRAGMA user_version = 10")
    conn.commit()
    conn.close()

    with pytest.raises(DatabaseOpenError):
        Database(path, backup_before_migration=False)

    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 10
        assert conn.execute("SELECT content FROM memories WHERE id = 19").fetchone()[0] == "Keep v10 memory"
        assert conn.execute(
            "SELECT request_count, retry_after_at FROM employment_source_usage WHERE source = 'remotive'"
        ).fetchone() == (1, "2026-12-02T00:00:00+00:00")
        assert conn.execute(
            "SELECT preexisting_marker FROM employment_handoffs"
        ).fetchone() is None
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'employment_handoff_history'"
        ).fetchone() is None
    finally:
        conn.close()


def test_v11_to_current_preserves_existing_opportunity_ids_and_unknown_expiry(tmp_path):
    path = tmp_path / "v11-expiry.db"
    conn = sqlite3.connect(path)
    for version, script in MIGRATIONS[:11]:
        conn.executescript(script + f"\nPRAGMA user_version = {version};")
    conn.execute(
        "INSERT INTO employment_opportunities "
        "(id, source, external_id, duplicate_key, title, company, category, work_type, location, salary, "
        "description, source_url, published_at, first_seen_at, last_seen_at) "
        "VALUES (27, 'jobicy', '4242', 'identity', 'Developer', 'Example', 'Software', 'Contract', "
        "'Rwanda', '', 'Description', 'https://jobicy.com/jobs/4242-role', 'published', 'first', 'last')"
    )
    conn.execute(
        "INSERT INTO memories (id, content, created_at) VALUES (31, 'Keep memory', 'created')"
    )
    conn.commit()
    conn.close()

    db = Database(path, backup_before_migration=False)
    try:
        assert db.schema_version == SCHEMA_VERSION
        assert db.execute(
            "SELECT id, source, external_id, expires_at, seniority "
            "FROM employment_opportunities WHERE id = 27"
        ).fetchone()[:] == (27, "jobicy", "4242", "", "")
        assert db.execute("SELECT id, content FROM memories WHERE id = 31").fetchone()[:] == (
            31, "Keep memory",
        )
    finally:
        db.close()


def test_failed_v12_migration_rolls_back_without_changing_v11_data(tmp_path):
    path = tmp_path / "v11-conflict.db"
    conn = sqlite3.connect(path)
    for version, script in MIGRATIONS[:11]:
        conn.executescript(script + f"\nPRAGMA user_version = {version};")
    conn.execute("INSERT INTO memories (id, content, created_at) VALUES (32, 'Keep v11 memory', 'created')")
    conn.execute("ALTER TABLE employment_opportunities ADD COLUMN expires_at TEXT NOT NULL DEFAULT 'kept'")
    conn.commit()
    conn.close()

    with pytest.raises(DatabaseOpenError):
        Database(path, backup_before_migration=False)

    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 11
        assert conn.execute("SELECT content FROM memories WHERE id = 32").fetchone()[0] == "Keep v11 memory"
        assert conn.execute(
            "SELECT dflt_value FROM pragma_table_info('employment_opportunities') WHERE name = 'expires_at'"
        ).fetchone()[0] == "'kept'"
    finally:
        conn.close()


def test_v12_to_current_preserves_opportunity_ids_and_defaults_unknown_seniority(tmp_path):
    path = tmp_path / "v12-seniority.db"
    conn = sqlite3.connect(path)
    for version, script in MIGRATIONS[:12]:
        conn.executescript(script + f"\nPRAGMA user_version = {version};")
    conn.execute(
        "INSERT INTO employment_opportunities "
        "(id, source, external_id, duplicate_key, title, company, category, work_type, location, salary, "
        "description, source_url, published_at, first_seen_at, last_seen_at) "
        "VALUES (29, 'jobicy', '4244', 'identity', 'Developer', 'Example', 'Software', 'Contract', "
        "'Rwanda', '', 'Description', 'https://jobicy.com/jobs/4244-role', 'published', 'first', 'last')"
    )
    conn.execute(
        "INSERT INTO memories (id, content, created_at) VALUES (33, 'Keep v12 memory', 'created')"
    )
    conn.commit()
    conn.close()

    db = Database(path, backup_before_migration=False)
    try:
        assert db.schema_version == SCHEMA_VERSION
        assert db.execute(
            "SELECT id, source, external_id, seniority FROM employment_opportunities WHERE id = 29"
        ).fetchone()[:] == (29, "jobicy", "4244", "")
        assert db.execute("SELECT id, content FROM memories WHERE id = 33").fetchone()[:] == (
            33, "Keep v12 memory",
        )
    finally:
        db.close()


def test_failed_v13_migration_rolls_back_without_changing_v12_data(tmp_path):
    path = tmp_path / "v12-conflict.db"
    conn = sqlite3.connect(path)
    for version, script in MIGRATIONS[:12]:
        conn.executescript(script + f"\nPRAGMA user_version = {version};")
    conn.execute("INSERT INTO memories (id, content, created_at) VALUES (34, 'Keep v12 memory', 'created')")
    conn.execute("ALTER TABLE employment_opportunities ADD COLUMN seniority TEXT NOT NULL DEFAULT 'kept'")
    conn.commit()
    conn.close()

    with pytest.raises(DatabaseOpenError):
        Database(path, backup_before_migration=False)

    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
        assert conn.execute("SELECT content FROM memories WHERE id = 34").fetchone()[0] == "Keep v12 memory"
        assert conn.execute(
            "SELECT dflt_value FROM pragma_table_info('employment_opportunities') WHERE name = 'seniority'"
        ).fetchone()[0] == "'kept'"
    finally:
        conn.close()


def test_v8_to_current_preserves_employment_records_and_defaults_status_to_unknown(tmp_path):
    path = tmp_path / "v8-employment.db"
    workspace = tmp_path / "employment"
    documents_dir = workspace / "profile" / "documents"
    documents_dir.mkdir(parents=True)
    document_content = b"Preserve imported document bytes"
    document_hash = hashlib.sha256(document_content).hexdigest()
    (documents_dir / "stored.txt").write_bytes(document_content)
    conn = sqlite3.connect(path)
    for version, script in MIGRATIONS[:8]:
        conn.executescript(script + f"\nPRAGMA user_version = {version};")
    conn.execute(
        "INSERT INTO employment_profile (id, data_json, updated_at) VALUES (1, ?, 'profile-time')",
        ('{"entries":[{"id":7,"text":"Python"}]}',),
    )
    conn.execute(
        "INSERT INTO employment_preferences (id, data_json, document_choice, updated_at) "
        "VALUES (1, '{}', 'without_documents', 'preferences-time')"
    )
    conn.execute(
        "INSERT INTO employment_documents "
        "(id, stored_name, file_name, category, file_type, source_mtime, content_sha256, active, added_at) "
        "VALUES (13, 'stored.txt', 'candidate.txt', 'cv', '.txt', 'mtime', ?, 1, 'added')",
        (document_hash,),
    )
    conn.execute(
        "INSERT INTO employment_opportunities "
        "(id, source, external_id, duplicate_key, title, company, category, work_type, location, salary, "
        "description, source_url, published_at, first_seen_at, last_seen_at) "
        "VALUES (17, 'remotive', '18', 'duplicate', 'Developer', 'Example', 'Software Development', "
        "'part_time', 'Rwanda', '$10/hour', 'Flexible hours', 'https://remotive.com/remote-jobs/18', "
        "'published', 'first-seen', 'last-seen')"
    )
    conn.execute(
        "INSERT INTO employment_evaluations "
        "(id, opportunity_id, evaluated_at, profile_fingerprint, document_fingerprint, score, eligibility, "
        "evaluation_json) VALUES (19, 17, 'evaluated', ?, ?, 40, 'unclear', '{}')",
        ("b" * 64, "c" * 64),
    )
    conn.execute(
        "INSERT INTO employment_source_usage (source, day, request_count, last_attempt_at) "
        "VALUES ('remotive', '2026-12-01', 2, 'attempted')"
    )
    conn.commit()
    conn.close()

    db = Database(path)
    try:
        assert db.schema_version == SCHEMA_VERSION
        assert db.execute("SELECT data_json FROM employment_profile WHERE id = 1").fetchone()[0] \
            == '{"entries":[{"id":7,"text":"Python"}]}'
        assert db.execute("SELECT document_choice FROM employment_preferences WHERE id = 1").fetchone()[0] \
            == "without_documents"
        assert db.execute("SELECT id, content_sha256 FROM employment_documents WHERE id = 13").fetchone()[:] \
            == (13, document_hash)
        assert db.execute("SELECT id, application_status FROM employment_opportunities WHERE id = 17").fetchone()[:] \
            == (17, "not_started")
        assert db.execute(
            "SELECT score, eligibility FROM employment_evaluations WHERE id = 19"
        ).fetchone()[:] == (40, "unclear")
        assert db.execute(
            "SELECT availability_status, availability_verified_at FROM employment_opportunities WHERE id = 17"
        ).fetchone()[:] == ("unknown", None)
        assert db.execute(
            "SELECT request_count, last_attempt_at, retry_after_at FROM employment_source_usage "
            "WHERE source = 'remotive'"
        ).fetchone()[:] == (2, "attempted", None)
        employment = EmploymentService(db, workspace, MemoryRepository(db), ())
        stored_document = db.execute(
            "SELECT content, content_sha256 FROM employment_document_contents WHERE document_id = 13"
        ).fetchone()
        assert bytes(stored_document["content"]) == document_content
        assert stored_document["content_sha256"] == document_hash
        assert employment.list_documents()[0]["integrity_ok"]
    finally:
        db.close()


def test_v9_to_current_preserves_source_usage_and_adds_nullable_backoff(tmp_path):
    path = tmp_path / "v9-source.db"
    conn = sqlite3.connect(path)
    for version, script in MIGRATIONS[:9]:
        conn.executescript(script + f"\nPRAGMA user_version = {version};")
    conn.execute(
        "INSERT INTO employment_source_usage (source, day, request_count, last_attempt_at) "
        "VALUES ('jobicy', '2026-12-01', 1, 'last-attempt')"
    )
    conn.execute("PRAGMA user_version = 9")
    conn.commit()
    conn.close()

    db = Database(path)
    try:
        assert db.schema_version == SCHEMA_VERSION
        assert db.execute(
            "SELECT source, day, request_count, last_attempt_at, retry_after_at FROM employment_source_usage"
        ).fetchone()[:] == ("jobicy", "2026-12-01", 1, "last-attempt", None)
    finally:
        db.close()
