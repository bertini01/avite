"""SQLite connection, transactions and schema migrations."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from avite.errors import BackupError, DatabaseOpenError, DatabaseVersionError
from avite.memory.backups import _snapshot_connection

# Ordered (version, script) pairs. Never edit a released migration; append a
# new one. Each script runs inside one transaction together with its
# user_version bump.
MIGRATIONS: Sequence[tuple[int, str]] = (
    (
        1,
        """
        CREATE TABLE memories (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            content     TEXT NOT NULL CHECK (length(content) BETWEEN 1 AND 2000),
            created_at  TEXT NOT NULL
        );

        CREATE TABLE drafts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            channel     TEXT NOT NULL CHECK (channel IN ('email')),
            recipient   TEXT NOT NULL,
            subject     TEXT NOT NULL,
            body        TEXT NOT NULL,
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        );

        -- AUTOINCREMENT guarantees ids are never reused, so "approve 5" can
        -- never silently refer to a different request than the one reviewed.
        CREATE TABLE approval_requests (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            action_type   TEXT NOT NULL,
            payload_json  TEXT NOT NULL,
            payload_hash  TEXT NOT NULL CHECK (length(payload_hash) = 64),
            status        TEXT NOT NULL CHECK (status IN
                            ('pending', 'approved', 'rejected', 'invalidated', 'executed')),
            requested_by  TEXT NOT NULL,
            created_at    TEXT NOT NULL,
            decided_at    TEXT,
            decided_by    TEXT,
            status_reason TEXT
        );
        CREATE INDEX idx_approval_requests_status ON approval_requests (status);

        CREATE TABLE audit_log (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            ts            TEXT NOT NULL,
            origin        TEXT NOT NULL,
            event         TEXT NOT NULL,
            outcome       TEXT NOT NULL,
            details_json  TEXT NOT NULL
        );

        -- The audit log is append-only at the storage level.
        CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
        BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
        CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
        BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
        """,
    ),
    (
        2,
        # Adds 'superseded' and 'expired' statuses and the replaces_id link.
        # SQLite cannot alter a CHECK constraint, so the table is rebuilt. The
        # AUTOINCREMENT counter is carried over so ids are never reused.
        """
        CREATE TEMP TABLE _approval_seq AS
            SELECT seq FROM sqlite_sequence WHERE name = 'approval_requests';

        CREATE TABLE approval_requests_v2 (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            action_type   TEXT NOT NULL,
            payload_json  TEXT NOT NULL,
            payload_hash  TEXT NOT NULL CHECK (length(payload_hash) = 64),
            status        TEXT NOT NULL CHECK (status IN
                            ('pending', 'approved', 'rejected', 'invalidated',
                             'superseded', 'expired', 'executed')),
            requested_by  TEXT NOT NULL,
            created_at    TEXT NOT NULL,
            decided_at    TEXT,
            decided_by    TEXT,
            status_reason TEXT,
            replaces_id   INTEGER REFERENCES approval_requests_v2 (id)
        );
        INSERT INTO approval_requests_v2
            (id, action_type, payload_json, payload_hash, status, requested_by,
             created_at, decided_at, decided_by, status_reason)
            SELECT id, action_type, payload_json, payload_hash, status, requested_by,
                   created_at, decided_at, decided_by, status_reason
            FROM approval_requests;
        DROP TABLE approval_requests;
        ALTER TABLE approval_requests_v2 RENAME TO approval_requests;
        CREATE INDEX idx_approval_requests_status ON approval_requests (status);

        INSERT INTO sqlite_sequence (name, seq)
            SELECT 'approval_requests', seq FROM _approval_seq
            WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = 'approval_requests');
        UPDATE sqlite_sequence
            SET seq = MAX(seq, COALESCE((SELECT seq FROM _approval_seq), 0))
            WHERE name = 'approval_requests';
        DROP TABLE _approval_seq;
        """,
    ),
    (
        3,
        # Milestone 2/3: contacts, categorised memories with provenance, message
        # drafts, and an embedding index for semantic memory search.
        """
        CREATE TABLE contacts (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            name           TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(name) BETWEEN 1 AND 80),
            relationship   TEXT NOT NULL DEFAULT 'other' CHECK (relationship IN
                             ('partner', 'family', 'friend', 'colleague', 'recruiter', 'university', 'other')),
            tone           TEXT NOT NULL DEFAULT '' CHECK (length(tone) <= 200),
            language       TEXT NOT NULL DEFAULT '' CHECK (length(language) <= 40),
            retain_context INTEGER NOT NULL DEFAULT 1 CHECK (retain_context IN (0, 1)),
            created_at     TEXT NOT NULL,
            updated_at     TEXT NOT NULL
        );

        ALTER TABLE memories ADD COLUMN category TEXT NOT NULL DEFAULT 'important_fact'
            CHECK (category IN ('personal_preference', 'communication_preference', 'contact',
                                'active_project', 'goal', 'important_fact', 'temporary_context'));
        ALTER TABLE memories ADD COLUMN source_type TEXT NOT NULL DEFAULT 'user_explicit'
            CHECK (source_type IN ('user_explicit', 'user_content', 'ai_suggested', 'ai_inferred'));
        ALTER TABLE memories ADD COLUMN confidence REAL NOT NULL DEFAULT 1.0
            CHECK (confidence BETWEEN 0.0 AND 1.0);
        ALTER TABLE memories ADD COLUMN status TEXT NOT NULL DEFAULT 'confirmed'
            CHECK (status IN ('confirmed', 'unconfirmed'));
        ALTER TABLE memories ADD COLUMN source_ref TEXT;
        ALTER TABLE memories ADD COLUMN updated_at TEXT;
        ALTER TABLE memories ADD COLUMN expires_at TEXT;
        ALTER TABLE memories ADD COLUMN contact_id INTEGER REFERENCES contacts (id) ON DELETE CASCADE;
        CREATE INDEX idx_memories_category ON memories (category);
        CREATE INDEX idx_memories_contact ON memories (contact_id);

        CREATE TABLE memory_embeddings (
            memory_id    INTEGER NOT NULL REFERENCES memories (id) ON DELETE CASCADE,
            model        TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            vector       BLOB NOT NULL,
            PRIMARY KEY (memory_id, model)
        );

        CREATE TEMP TABLE _draft_seq AS SELECT seq FROM sqlite_sequence WHERE name = 'drafts';
        CREATE TABLE drafts_v3 (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            channel     TEXT NOT NULL CHECK (channel IN ('email', 'message')),
            platform    TEXT NOT NULL DEFAULT 'email' CHECK (platform IN ('email', 'whatsapp')),
            recipient   TEXT NOT NULL,
            subject     TEXT NOT NULL,
            body        TEXT NOT NULL,
            contact_id  INTEGER REFERENCES contacts (id) ON DELETE SET NULL,
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        );
        INSERT INTO drafts_v3 (id, channel, platform, recipient, subject, body, created_at, updated_at)
            SELECT id, channel, 'email', recipient, subject, body, created_at, updated_at FROM drafts;
        DROP TABLE drafts;
        ALTER TABLE drafts_v3 RENAME TO drafts;
        INSERT INTO sqlite_sequence (name, seq)
            SELECT 'drafts', seq FROM _draft_seq
            WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = 'drafts');
        UPDATE sqlite_sequence SET seq = MAX(seq, COALESCE((SELECT seq FROM _draft_seq), 0))
            WHERE name = 'drafts';
        DROP TABLE _draft_seq;
        """,
    ),
    (
        4,
        # Research R1: sources the user added by URL and their extracted text. Research
        # data is separate from personal memory and never becomes a memory automatically.
        """
        CREATE TABLE research_sources (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            url            TEXT NOT NULL UNIQUE,  -- canonical form of the URL the user added (identity)
            final_url      TEXT,                  -- canonical URL after redirects
            title          TEXT,
            status         TEXT NOT NULL CHECK (status IN
                             ('ok', 'invalid_url', 'blocked_address', 'robots_disallowed', 'robots_unavailable', 'auth_required',
                              'http_error', 'unreachable', 'timeout', 'too_large', 'unsupported_type',
                              'too_many_redirects')),
            extraction     TEXT NOT NULL DEFAULT 'not_attempted'
                             CHECK (extraction IN ('ok', 'empty', 'not_attempted')),
            http_status    INTEGER,
            content_type   TEXT,
            bytes          INTEGER NOT NULL DEFAULT 0 CHECK (bytes >= 0),
            content_sha256 TEXT CHECK (content_sha256 IS NULL OR length(content_sha256) = 64),
            detail         TEXT,
            added_by       TEXT NOT NULL,
            created_at     TEXT NOT NULL,
            retrieved_at   TEXT NOT NULL
        );
        CREATE INDEX idx_research_sources_final_url ON research_sources (final_url);

        CREATE TABLE research_documents (
            source_id  INTEGER PRIMARY KEY REFERENCES research_sources (id) ON DELETE CASCADE,
            text       TEXT NOT NULL CHECK (length(text) <= 500000),
            chars      INTEGER NOT NULL CHECK (chars >= 0),
            author     TEXT,
            published  TEXT,
            language   TEXT,
            extractor  TEXT NOT NULL
        );
        """,
    ),
    (
        5,
        # Research R2: how an added source was discovered. Provider metadata (authors, the
        # provider's date and what kind of date it is) is kept separate from Avite's own
        # retrieval time in research_sources.retrieved_at.
        """
        CREATE TABLE research_discovery (
            source_id     INTEGER NOT NULL REFERENCES research_sources (id) ON DELETE CASCADE,
            provider      TEXT NOT NULL CHECK (provider IN
                            ('wikipedia', 'arxiv', 'openalex', 'crossref', 'hackernews', 'stackexchange', 'github')),
            identifier    TEXT,
            title         TEXT NOT NULL,
            authors       TEXT NOT NULL DEFAULT '[]',  -- JSON list, exactly as the provider gave them
            published     TEXT,
            date_kind     TEXT CHECK (date_kind IS NULL OR date_kind IN ('published', 'created', 'last edited')),
            abstract      TEXT,
            query         TEXT NOT NULL,
            discovered_at TEXT NOT NULL,
            PRIMARY KEY (source_id, provider)
        );
        """,
    ),
    (
        6,
        # Research R3 + PO policy: a persistent daily usage ledger for metered discovery
        # providers, research claims, and the evidence ledger (exact, offset-verified quotes).
        """
        CREATE TABLE research_api_usage (
            provider   TEXT NOT NULL,
            day        TEXT NOT NULL,                 -- UTC date (providers reset at midnight UTC)
            requests   INTEGER NOT NULL DEFAULT 0 CHECK (requests >= 0),
            exhausted  INTEGER NOT NULL DEFAULT 0 CHECK (exhausted IN (0, 1)),
            PRIMARY KEY (provider, day)
        );

        CREATE TABLE research_claims (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            text       TEXT NOT NULL CHECK (length(text) BETWEEN 3 AND 500),
            origin     TEXT NOT NULL CHECK (origin IN ('user', 'model')),
            created_at TEXT NOT NULL
        );

        CREATE TABLE research_evidence (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            claim_id       INTEGER NOT NULL REFERENCES research_claims (id) ON DELETE CASCADE,
            source_id      INTEGER NOT NULL REFERENCES research_sources (id) ON DELETE CASCADE,
            quote          TEXT NOT NULL CHECK (length(quote) BETWEEN 1 AND 2000),
            start_offset   INTEGER NOT NULL CHECK (start_offset >= 0),
            end_offset     INTEGER NOT NULL,
            quote_sha256   TEXT NOT NULL CHECK (length(quote_sha256) = 64),
            doc_sha256     TEXT NOT NULL CHECK (length(doc_sha256) = 64),  -- document the offsets refer to
            classification TEXT NOT NULL CHECK (classification IN
                             ('supports', 'contradicts', 'context', 'insufficient', 'unrelated')),
            classified_by  TEXT NOT NULL CHECK (classified_by IN ('model', 'user', 'rule')),
            status         TEXT NOT NULL CHECK (status IN ('provisional', 'confirmed', 'rejected')),
            method         TEXT NOT NULL,
            rationale      TEXT,
            relevance      REAL,
            created_at     TEXT NOT NULL,
            updated_at     TEXT NOT NULL,
            CHECK (end_offset > start_offset),
            UNIQUE (claim_id, source_id, start_offset, end_offset)
        );
        CREATE INDEX idx_research_evidence_claim ON research_evidence (claim_id);
        """,
    ),
    (
        7,
        # Memory revisions preserve both sides of each update. Snapshots are
        # intentionally independent of the live row so deleting a memory does
        # not erase its history.
        """
        CREATE TABLE memory_revisions (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id     INTEGER NOT NULL,
            previous_json TEXT NOT NULL,
            current_json  TEXT NOT NULL,
            changed_at    TEXT NOT NULL,
            changed_by    TEXT NOT NULL
        );
        CREATE INDEX idx_memory_revisions_memory ON memory_revisions (memory_id, id);
        CREATE TRIGGER memory_revisions_no_update BEFORE UPDATE ON memory_revisions
        BEGIN SELECT RAISE(ABORT, 'memory revisions are append-only'); END;
        CREATE TRIGGER memory_revisions_no_delete BEFORE DELETE ON memory_revisions
        BEGIN SELECT RAISE(ABORT, 'memory revisions are append-only'); END;
        """,
    ),
    (
        8,
        # Employment records are local and additive. Imported document bytes
        # remain in the employment workspace; the existing SQLite backups
        # preserve profiles, inventory metadata, opportunities and evaluations.
        """
        CREATE TABLE employment_profile (
            id         INTEGER PRIMARY KEY CHECK (id = 1),
            data_json  TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE employment_profile_revisions (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            previous_json TEXT NOT NULL,
            current_json  TEXT NOT NULL,
            changed_at    TEXT NOT NULL,
            changed_by    TEXT NOT NULL
        );
        CREATE TRIGGER employment_profile_revisions_no_update BEFORE UPDATE ON employment_profile_revisions
        BEGIN SELECT RAISE(ABORT, 'employment profile revisions are append-only'); END;
        CREATE TRIGGER employment_profile_revisions_no_delete BEFORE DELETE ON employment_profile_revisions
        BEGIN SELECT RAISE(ABORT, 'employment profile revisions are append-only'); END;

        CREATE TABLE employment_preferences (
            id                         INTEGER PRIMARY KEY CHECK (id = 1),
            data_json                  TEXT NOT NULL,
            document_choice            TEXT CHECK (document_choice IS NULL OR
                                         document_choice IN ('use_documents', 'without_documents')),
            document_choice_fingerprint TEXT,
            updated_at                 TEXT NOT NULL
        );

        CREATE TABLE employment_documents (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            stored_name    TEXT NOT NULL UNIQUE,
            file_name      TEXT NOT NULL,
            category       TEXT NOT NULL CHECK (category IN
                               ('cv', 'academic_certificate', 'professional_certificate', 'project', 'other')),
            file_type      TEXT NOT NULL,
            source_mtime   TEXT NOT NULL,
            content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64),
            active         INTEGER NOT NULL CHECK (active IN (0, 1)),
            added_at       TEXT NOT NULL,
            last_used_at   TEXT
        );
        CREATE INDEX idx_employment_documents_active ON employment_documents (active, category);

        CREATE TABLE employment_opportunities (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            source             TEXT NOT NULL,
            external_id        TEXT NOT NULL,
            duplicate_key      TEXT NOT NULL,
            duplicate_of       INTEGER REFERENCES employment_opportunities (id),
            title              TEXT NOT NULL,
            company            TEXT NOT NULL,
            category           TEXT NOT NULL,
            work_type          TEXT NOT NULL,
            location           TEXT NOT NULL,
            salary             TEXT NOT NULL,
            description        TEXT NOT NULL,
            source_url         TEXT NOT NULL,
            application_url    TEXT,
            published_at       TEXT NOT NULL,
            disposition        TEXT NOT NULL DEFAULT 'new' CHECK (disposition IN
                                   ('new', 'saved', 'interesting', 'dismissed')),
            application_status TEXT NOT NULL DEFAULT 'not_started' CHECK (application_status IN
                                   ('not_started', 'preparing', 'submitted', 'interviewing',
                                    'rejected', 'offer', 'withdrawn')),
            notes              TEXT NOT NULL DEFAULT '',
            deadline           TEXT,
            first_seen_at      TEXT NOT NULL,
            last_seen_at       TEXT NOT NULL,
            UNIQUE (source, external_id)
        );
        CREATE INDEX idx_employment_opportunities_disposition ON employment_opportunities (disposition);
        CREATE INDEX idx_employment_opportunities_duplicate ON employment_opportunities (duplicate_key);

        CREATE TABLE employment_evaluations (
            id                    INTEGER PRIMARY KEY AUTOINCREMENT,
            opportunity_id        INTEGER NOT NULL REFERENCES employment_opportunities (id) ON DELETE CASCADE,
            evaluated_at          TEXT NOT NULL,
            profile_fingerprint   TEXT NOT NULL,
            document_fingerprint  TEXT NOT NULL,
            score                 INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
            eligibility           TEXT NOT NULL CHECK (eligibility IN ('eligible', 'ineligible', 'unclear')),
            evaluation_json       TEXT NOT NULL
        );
        CREATE INDEX idx_employment_evaluations_opportunity ON employment_evaluations (opportunity_id, id);

        CREATE TABLE employment_source_usage (
            source          TEXT NOT NULL,
            day             TEXT NOT NULL,
            request_count   INTEGER NOT NULL DEFAULT 0 CHECK (request_count BETWEEN 0 AND 4),
            last_attempt_at TEXT NOT NULL,
            PRIMARY KEY (source, day)
        );
        """,
    ),
    (
        9,
        # Document bytes are included in normal SQLite snapshots; status is
        # changed only from explicit source evidence, never feed absence.
        """
        CREATE TABLE employment_document_contents (
            document_id  INTEGER PRIMARY KEY REFERENCES employment_documents (id) ON DELETE CASCADE,
            content      BLOB NOT NULL,
            content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64)
        );

        ALTER TABLE employment_opportunities ADD COLUMN availability_status TEXT NOT NULL DEFAULT 'unknown'
            CHECK (availability_status IN ('active', 'closed', 'unknown'));
        ALTER TABLE employment_opportunities ADD COLUMN availability_verified_at TEXT;
        """,
    ),
    (
        10,
        # Preserve provider-requested backoff across restarts without deleting
        # source usage or previously discovered opportunities.
        """
        ALTER TABLE employment_source_usage ADD COLUMN retry_after_at TEXT;
        """,
    ),
    (
        11,
        # A local handoff is a reviewed checklist, never an application submitter.
        """
        CREATE TABLE employment_handoffs (
            id                    INTEGER PRIMARY KEY AUTOINCREMENT,
            opportunity_id        INTEGER NOT NULL UNIQUE
                                      REFERENCES employment_opportunities (id) ON DELETE CASCADE,
            destination_url       TEXT NOT NULL,
            requirements_json     TEXT NOT NULL,
            missing_information_json TEXT NOT NULL,
            checklist_json        TEXT NOT NULL,
            confirmed_facts_json  TEXT NOT NULL,
            available_documents_json TEXT NOT NULL,
            selected_documents_json TEXT NOT NULL,
            state                 TEXT NOT NULL CHECK (state IN
                                      ('prepared', 'destination_opened', 'submitted',
                                       'submission_uncertain', 'failed', 'interviewing',
                                       'rejected', 'withdrawn')),
            profile_fingerprint   TEXT NOT NULL,
            document_fingerprint  TEXT NOT NULL,
            opportunity_fingerprint TEXT NOT NULL,
            revision              INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
            created_at            TEXT NOT NULL,
            updated_at            TEXT NOT NULL
        );
        CREATE TABLE employment_handoff_history (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            handoff_id    INTEGER NOT NULL REFERENCES employment_handoffs (id) ON DELETE CASCADE,
            revision      INTEGER NOT NULL CHECK (revision > 0),
            snapshot_json TEXT NOT NULL,
            created_at    TEXT NOT NULL,
            UNIQUE (handoff_id, revision)
        );
        CREATE TRIGGER employment_handoff_history_no_update
            BEFORE UPDATE ON employment_handoff_history
            BEGIN SELECT RAISE(ABORT, 'employment handoff history is append-only'); END;
        CREATE TRIGGER employment_handoff_history_no_delete
            BEFORE DELETE ON employment_handoff_history
            BEGIN SELECT RAISE(ABORT, 'employment handoff history is append-only'); END;
        """,
    ),
    (
        12,
        # Preserve provider expiry evidence without changing existing opportunity IDs or outcomes.
        """
        ALTER TABLE employment_opportunities ADD COLUMN expires_at TEXT NOT NULL DEFAULT '';
        """,
    ),
    (
        13,
        # Preserve provider-supplied seniority without changing existing opportunity IDs or evaluations.
        """
        ALTER TABLE employment_opportunities ADD COLUMN seniority TEXT NOT NULL DEFAULT '';
        """,
    ),
    (
        14,
        # Productivity integration state and cross-service workflow recovery.
        # Credentials are intentionally not stored in SQLite.
        """
        CREATE TABLE integration_accounts (
            provider       TEXT PRIMARY KEY CHECK (provider IN ('google_calendar', 'toggl', 'notion')),
            account_id     TEXT NOT NULL DEFAULT '',
            status         TEXT NOT NULL CHECK (status IN ('connected', 'disconnected', 'error')),
            scopes_json    TEXT NOT NULL DEFAULT '[]',
            metadata_json  TEXT NOT NULL DEFAULT '{}',
            updated_at     TEXT NOT NULL
        );

        CREATE TABLE productivity_workflows (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            kind          TEXT NOT NULL,
            state         TEXT NOT NULL CHECK (state IN
                            ('planned', 'awaiting_approval', 'running', 'completed',
                             'partially_completed', 'failed', 'cancelled')),
            payload_json  TEXT NOT NULL,
            created_at    TEXT NOT NULL,
            updated_at    TEXT NOT NULL
        );

        CREATE TABLE productivity_workflow_steps (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            workflow_id    INTEGER NOT NULL REFERENCES productivity_workflows (id) ON DELETE CASCADE,
            sequence       INTEGER NOT NULL CHECK (sequence > 0),
            provider       TEXT NOT NULL,
            operation      TEXT NOT NULL,
            state          TEXT NOT NULL CHECK (state IN
                            ('pending', 'running', 'completed', 'failed', 'cancelled')),
            payload_json   TEXT NOT NULL,
            result_json    TEXT,
            attempts       INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            updated_at     TEXT NOT NULL,
            UNIQUE (workflow_id, sequence)
        );
        CREATE INDEX idx_productivity_workflow_steps_workflow
            ON productivity_workflow_steps (workflow_id, sequence);
        """,
    ),
)

SCHEMA_VERSION = MIGRATIONS[-1][0]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """A single SQLite connection with explicit, nestable transactions.

    The connection runs in autocommit mode; ``transaction()`` issues BEGIN /
    COMMIT / ROLLBACK itself so several repository calls can be made atomic.
    Only the outermost ``transaction()`` commits.
    """

    def __init__(self, path: Path | str, *, backup_before_migration: bool = True) -> None:
        self.path = str(path)
        self._depth = 0
        self._backup_before_migration = backup_before_migration
        self.conn = None
        try:
            self.conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.migrate()  # each migration is one transaction: a failure leaves the previous version intact
        except sqlite3.Error as exc:
            if self.conn is not None:
                self.conn.close()
            if "locked" in str(exc).lower():
                advice = "Another program, probably another Avite window, is using it: close it and try again."
            else:
                advice = (f"It may be damaged. Choose a backup filename under "
                          f"'{Path(self.path).parent / 'backups'}' and run "
                          f"`app.py --data-dir \"{Path(self.path).parent}\" --restore-backup <ID>`, "
                          "or start Avite with a different data folder. The original file is not replaced.")
            raise DatabaseOpenError(f"The database {self.path} could not be opened ({exc}). Avite has not deleted "
                                    f"or replaced it. {advice}") from exc
        except BaseException:  # e.g. DatabaseVersionError: never leave the file open
            if self.conn is not None:
                self.conn.close()
            raise

    @property
    def schema_version(self) -> int:
        return int(self.conn.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> None:
        current = self.schema_version
        if current > SCHEMA_VERSION:
            raise DatabaseVersionError(
                f"Database schema v{current} is newer than this Avite build supports "
                f"(v{SCHEMA_VERSION}). Upgrade Avite or use a different data directory."
            )
        for version, script in MIGRATIONS:
            if version <= current:
                continue
            if current > 0 and self._backup_before_migration:
                try:
                    _snapshot_connection(self.conn, Path(self.path).parent / "backups", "pre-migration")
                except BackupError as exc:
                    raise DatabaseOpenError(
                        f"Could not preserve the current database before migration v{current} to v{version}. "
                        f"No migration was run: {exc}"
                    ) from exc
            try:
                self.conn.executescript(f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version = {version};\nCOMMIT;")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise
            current = version

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        outermost = self._depth == 0
        if outermost:
            self.conn.execute("BEGIN IMMEDIATE")
        self._depth += 1
        try:
            yield self.conn
        except BaseException:
            self._depth -= 1
            if outermost:
                self.conn.execute("ROLLBACK")
            raise
        else:
            self._depth -= 1
            if outermost:
                self.conn.execute("COMMIT")

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def close(self) -> None:
        self.conn.close()
