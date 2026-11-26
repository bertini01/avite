"""Persistence for memories, drafts and approval requests.

Repositories only store and fetch. Validation and business rules live in the
services that use them.
"""

from __future__ import annotations

import sqlite3
from typing import Iterable

from avite.memory.database import Database, utc_now
from avite.memory.models import ApprovalRequest, ApprovalStatus, Draft, Memory


class MemoryRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(self, content: str) -> Memory:
        now = utc_now()
        with self.db.transaction():
            cur = self.db.execute("INSERT INTO memories (content, created_at) VALUES (?, ?)", (content, now))
        return Memory(id=int(cur.lastrowid), content=content, created_at=now)

    def find_exact(self, content: str) -> Memory | None:
        row = self.db.execute("SELECT * FROM memories WHERE content = ? ORDER BY id LIMIT 1", (content,)).fetchone()
        return _memory(row) if row else None

    def list(self, query: str | None = None, limit: int = 100) -> list[Memory]:
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            rows = self.db.execute(
                "SELECT * FROM memories WHERE content LIKE ? ESCAPE '\\' ORDER BY id LIMIT ?",
                (f"%{escaped}%", limit),
            ).fetchall()
        else:
            rows = self.db.execute("SELECT * FROM memories ORDER BY id LIMIT ?", (limit,)).fetchall()
        return [_memory(r) for r in rows]

    def delete(self, memory_id: int) -> bool:
        with self.db.transaction():
            cur = self.db.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return cur.rowcount == 1


class DraftRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create_email(self, recipient: str, subject: str, body: str) -> Draft:
        now = utc_now()
        with self.db.transaction():
            cur = self.db.execute(
                "INSERT INTO drafts (channel, recipient, subject, body, created_at, updated_at)"
                " VALUES ('email', ?, ?, ?, ?, ?)",
                (recipient, subject, body, now, now),
            )
        return Draft(int(cur.lastrowid), "email", recipient, subject, body, now, now)

    def get(self, draft_id: int) -> Draft | None:
        row = self.db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        return _draft(row) if row else None

    def update_body(self, draft_id: int, body: str) -> bool:
        """Edit a draft. Any approval request for it becomes invalid (by design)."""
        with self.db.transaction():
            cur = self.db.execute(
                "UPDATE drafts SET body = ?, updated_at = ? WHERE id = ?", (body, utc_now(), draft_id)
            )
        return cur.rowcount == 1


class ApprovalRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def insert(self, action_type: str, payload_json: str, payload_hash: str, requested_by: str) -> ApprovalRequest:
        now = utc_now()
        with self.db.transaction():
            cur = self.db.execute(
                "INSERT INTO approval_requests"
                " (action_type, payload_json, payload_hash, status, requested_by, created_at)"
                " VALUES (?, ?, ?, 'pending', ?, ?)",
                (action_type, payload_json, payload_hash, requested_by, now),
            )
        return ApprovalRequest(
            int(cur.lastrowid), action_type, payload_json, payload_hash,
            ApprovalStatus.PENDING, requested_by, now, None, None, None,
        )

    def get(self, request_id: int) -> ApprovalRequest | None:
        row = self.db.execute("SELECT * FROM approval_requests WHERE id = ?", (request_id,)).fetchone()
        return _approval(row) if row else None

    def list(self, statuses: Iterable[ApprovalStatus] | None = None, limit: int = 200) -> list[ApprovalRequest]:
        if statuses is None:
            rows = self.db.execute("SELECT * FROM approval_requests ORDER BY id LIMIT ?", (limit,)).fetchall()
        else:
            values = [s.value for s in statuses]
            marks = ",".join("?" * len(values))
            rows = self.db.execute(
                f"SELECT * FROM approval_requests WHERE status IN ({marks}) ORDER BY id LIMIT ?",
                (*values, limit),
            ).fetchall()
        return [_approval(r) for r in rows]

    def transition(
        self,
        request_id: int,
        *,
        from_status: ApprovalStatus,
        to_status: ApprovalStatus,
        actor: str,
        reason: str | None = None,
        expected_hash: str | None = None,
    ) -> bool:
        """Compare-and-set a status change. Returns False if the row was not in
        ``from_status`` (or its hash differed from ``expected_hash``)."""
        sql = (
            "UPDATE approval_requests SET status = ?, decided_at = ?, decided_by = ?, status_reason = ?"
            " WHERE id = ? AND status = ?"
        )
        params: list[object] = [to_status.value, utc_now(), actor, reason, request_id, from_status.value]
        if expected_hash is not None:
            sql += " AND payload_hash = ?"
            params.append(expected_hash)
        with self.db.transaction():
            cur = self.db.execute(sql, params)
        return cur.rowcount == 1


def _memory(row: sqlite3.Row) -> Memory:
    return Memory(id=row["id"], content=row["content"], created_at=row["created_at"])


def _draft(row: sqlite3.Row) -> Draft:
    return Draft(
        id=row["id"], channel=row["channel"], recipient=row["recipient"], subject=row["subject"],
        body=row["body"], created_at=row["created_at"], updated_at=row["updated_at"],
    )


def _approval(row: sqlite3.Row) -> ApprovalRequest:
    return ApprovalRequest(
        id=row["id"], action_type=row["action_type"], payload_json=row["payload_json"],
        payload_hash=row["payload_hash"], status=ApprovalStatus(row["status"]),
        requested_by=row["requested_by"], created_at=row["created_at"], decided_at=row["decided_at"],
        decided_by=row["decided_by"], status_reason=row["status_reason"],
    )
