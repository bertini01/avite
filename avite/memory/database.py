"""SQLite connection, transactions and schema migrations."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from avite.errors import DatabaseVersionError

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

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._depth = 0
        self.migrate()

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
            try:
                self.conn.executescript(f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version = {version};\nCOMMIT;")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise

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
