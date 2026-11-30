"""Persistence for memories, drafts and approval requests.

Repositories only store and fetch. Validation and business rules live in the
services that use them.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Iterable

from avite.memory.database import Database, utc_now
from avite.memory.models import (
    ApprovalRequest, ApprovalStatus, Contact, Draft, Memory, MemoryCategory, SourceType,
)


_MEMORY_FIELDS = ("content", "category", "source_type", "confidence", "status", "source_ref",
                  "expires_at", "contact_id")


class MemoryRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(
        self,
        content: str,
        *,
        category: str = MemoryCategory.IMPORTANT_FACT,
        source_type: str = SourceType.USER_EXPLICIT,
        confidence: float = 1.0,
        status: str = "confirmed",
        source_ref: str | None = None,
        expires_at: str | None = None,
        contact_id: int | None = None,
    ) -> Memory:
        now = utc_now()
        with self.db.transaction():
            cur = self.db.execute(
                "INSERT INTO memories (content, created_at, updated_at, category, source_type, confidence, status,"
                " source_ref, expires_at, contact_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (content, now, now, str(category), str(source_type), confidence, status, source_ref, expires_at,
                 contact_id),
            )
        return self.get(int(cur.lastrowid))

    def get(self, memory_id: int) -> Memory | None:
        row = self.db.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return _memory(row) if row else None

    def find_exact(self, content: str, contact_id: int | None = None) -> Memory | None:
        row = self.db.execute(
            "SELECT * FROM memories WHERE content = ? AND contact_id IS ? ORDER BY id LIMIT 1", (content, contact_id)
        ).fetchone()
        return _memory(row) if row else None

    def list(
        self,
        query: str | None = None,
        *,
        category: str | None = None,
        contact_id: int | None = None,
        any_contact: bool = True,
        include_unconfirmed: bool = True,
        now: str | None = None,
        limit: int = 500,
    ) -> list[Memory]:
        """Memories, oldest first. ``now`` excludes expired entries.
        ``any_contact=False`` restricts to ``contact_id`` (None = general memories only)."""
        sql, params = ["SELECT * FROM memories WHERE 1=1"], []
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            sql.append("AND content LIKE ? ESCAPE '\\'")
            params.append(f"%{escaped}%")
        if category:
            sql.append("AND category = ?")
            params.append(str(category))
        if not any_contact:
            sql.append("AND contact_id IS ?")
            params.append(contact_id)
        if not include_unconfirmed:
            sql.append("AND status = 'confirmed'")
        if now:
            sql.append("AND (expires_at IS NULL OR expires_at > ?)")
            params.append(now)
        sql.append("ORDER BY id LIMIT ?")
        params.append(limit)
        return [_memory(r) for r in self.db.execute(" ".join(sql), params).fetchall()]

    def named_contact_memories(self, query: str, now: str) -> list[tuple[Memory, str]]:
        query_words = set(re.findall(r"\w+", query.lower()))
        rows = self.db.execute(
            "SELECT m.*, c.name AS _contact_name FROM memories m "
            "JOIN contacts c ON c.id = m.contact_id "
            "WHERE m.status = 'confirmed' AND (m.expires_at IS NULL OR m.expires_at > ?) "
            "ORDER BY m.id LIMIT 500",
            (now,),
        ).fetchall()
        matches = []
        for row in rows:
            name = row["_contact_name"]
            name_words = set(re.findall(r"\w+", name.lower()))
            if name_words and name_words <= query_words:
                matches.append((_memory(row), name))
        return matches

    def update(self, memory_id: int, *, expected: Memory | None = None, **fields) -> bool:
        unknown = set(fields) - set(_MEMORY_FIELDS)
        if unknown:
            raise ValueError(f"unknown memory fields: {unknown}")
        if not fields:
            return self.get(memory_id) is not None
        assignments = ", ".join(f"{k} = ?" for k in fields)
        values = [str(v) if isinstance(v, (MemoryCategory, SourceType)) else v for v in fields.values()]
        with self.db.transaction():
            previous = self.get(memory_id)
            if previous is None or (expected is not None and previous != expected):
                return False
            if all(getattr(previous, key) == value for key, value in zip(fields, values)):
                return True
            cur = self.db.execute(
                f"UPDATE memories SET {assignments}, updated_at = ? WHERE id = ?", (*values, utc_now(), memory_id)
            )
            if cur.rowcount == 1:
                current = self.get(memory_id)
                self.db.execute(
                    "INSERT INTO memory_revisions "
                    "(memory_id, previous_json, current_json, changed_at, changed_by) VALUES (?, ?, ?, ?, ?)",
                    (memory_id, _memory_json(previous), _memory_json(current), utc_now(), "user"),
                )
        return cur.rowcount == 1

    def delete(self, memory_id: int) -> bool:
        with self.db.transaction():
            cur = self.db.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return cur.rowcount == 1

    def purge_expired(self, now: str) -> int:
        with self.db.transaction():
            cur = self.db.execute("DELETE FROM memories WHERE expires_at IS NOT NULL AND expires_at <= ?", (now,))
        return cur.rowcount

    # -- embedding index --------------------------------------------------------------
    def embedding(self, memory_id: int, model: str) -> tuple[str, bytes] | None:
        row = self.db.execute(
            "SELECT content_hash, vector FROM memory_embeddings WHERE memory_id = ? AND model = ?", (memory_id, model)
        ).fetchone()
        return (row["content_hash"], row["vector"]) if row else None

    def store_embedding(self, memory_id: int, model: str, content_hash: str, vector: bytes) -> None:
        with self.db.transaction():
            self.db.execute(
                "INSERT OR REPLACE INTO memory_embeddings (memory_id, model, content_hash, vector) VALUES (?, ?, ?, ?)",
                (memory_id, model, content_hash, vector),
            )


class ContactRepository:
    FIELDS = ("relationship", "tone", "language", "retain_context")

    def __init__(self, db: Database) -> None:
        self.db = db

    def add(self, name: str, *, relationship: str = "other", tone: str = "", language: str = "",
            retain_context: bool = True) -> Contact:
        now = utc_now()
        with self.db.transaction():
            cur = self.db.execute(
                "INSERT INTO contacts (name, relationship, tone, language, retain_context, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, relationship, tone, language, int(retain_context), now, now),
            )
        return self.get(int(cur.lastrowid))

    def get(self, contact_id: int) -> Contact | None:
        row = self.db.execute("SELECT * FROM contacts WHERE id = ?", (contact_id,)).fetchone()
        return _contact(row) if row else None

    def by_name(self, name: str) -> Contact | None:
        row = self.db.execute("SELECT * FROM contacts WHERE name = ? COLLATE NOCASE", (name.strip(),)).fetchone()
        return _contact(row) if row else None

    def list(self) -> list[Contact]:
        return [_contact(r) for r in self.db.execute("SELECT * FROM contacts ORDER BY name COLLATE NOCASE")]

    def update(self, contact_id: int, field: str, value) -> bool:
        if field not in self.FIELDS:
            raise ValueError(f"unknown contact field: {field}")
        with self.db.transaction():
            cur = self.db.execute(
                f"UPDATE contacts SET {field} = ?, updated_at = ? WHERE id = ?", (value, utc_now(), contact_id)
            )
        return cur.rowcount == 1

    def delete(self, contact_id: int) -> bool:
        """Deletes the contact and (by cascade) every memory attached to it."""
        with self.db.transaction():
            cur = self.db.execute("DELETE FROM contacts WHERE id = ?", (contact_id,))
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

    def create_message(self, platform: str, recipient: str, body: str, contact_id: int | None) -> Draft:
        now = utc_now()
        with self.db.transaction():
            cur = self.db.execute(
                "INSERT INTO drafts (channel, platform, recipient, subject, body, contact_id, created_at, updated_at)"
                " VALUES ('message', ?, ?, '', ?, ?, ?, ?)",
                (platform, recipient, body, contact_id, now, now),
            )
        return self.get(int(cur.lastrowid))

    def get(self, draft_id: int) -> Draft | None:
        row = self.db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        return _draft(row) if row else None

    def update(self, draft_id: int, *, recipient: str, subject: str, body: str) -> bool:
        """Overwrite a draft. Callers must supersede its approval request in the
        same transaction (EmailDraftService.revise); otherwise the request
        fails its integrity check and is invalidated."""
        with self.db.transaction():
            cur = self.db.execute(
                "UPDATE drafts SET recipient = ?, subject = ?, body = ?, updated_at = ? WHERE id = ?",
                (recipient, subject, body, utc_now(), draft_id),
            )
        return cur.rowcount == 1

    def update_body(self, draft_id: int, body: str) -> bool:
        draft = self.get(draft_id)
        if draft is None:
            return False
        return self.update(draft_id, recipient=draft.recipient, subject=draft.subject, body=body)


class ApprovalRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def insert(
        self, action_type: str, payload_json: str, payload_hash: str, requested_by: str,
        replaces_id: int | None = None,
    ) -> ApprovalRequest:
        now = utc_now()
        with self.db.transaction():
            cur = self.db.execute(
                "INSERT INTO approval_requests"
                " (action_type, payload_json, payload_hash, status, requested_by, created_at, replaces_id)"
                " VALUES (?, ?, ?, 'pending', ?, ?, ?)",
                (action_type, payload_json, payload_hash, requested_by, now, replaces_id),
            )
        return ApprovalRequest(
            int(cur.lastrowid), action_type, payload_json, payload_hash,
            ApprovalStatus.PENDING, requested_by, now, None, None, None, replaces_id,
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
    return Memory(
        id=row["id"], content=row["content"], created_at=row["created_at"],
        category=MemoryCategory(row["category"]), source_type=SourceType(row["source_type"]),
        confidence=row["confidence"], status=row["status"], source_ref=row["source_ref"],
        updated_at=row["updated_at"], expires_at=row["expires_at"], contact_id=row["contact_id"],
    )


def _memory_json(memory: Memory) -> str:
    return json.dumps({
        "id": memory.id,
        "content": memory.content,
        "created_at": memory.created_at,
        "category": memory.category.value,
        "source_type": memory.source_type.value,
        "confidence": memory.confidence,
        "status": memory.status,
        "source_ref": memory.source_ref,
        "updated_at": memory.updated_at,
        "expires_at": memory.expires_at,
        "contact_id": memory.contact_id,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _contact(row: sqlite3.Row) -> Contact:
    return Contact(
        id=row["id"], name=row["name"], relationship=row["relationship"], tone=row["tone"],
        language=row["language"], retain_context=bool(row["retain_context"]),
        created_at=row["created_at"], updated_at=row["updated_at"],
    )


def _draft(row: sqlite3.Row) -> Draft:
    return Draft(
        id=row["id"], channel=row["channel"], recipient=row["recipient"], subject=row["subject"],
        body=row["body"], created_at=row["created_at"], updated_at=row["updated_at"],
        platform=row["platform"], contact_id=row["contact_id"],
    )


def _approval(row: sqlite3.Row) -> ApprovalRequest:
    return ApprovalRequest(
        id=row["id"], action_type=row["action_type"], payload_json=row["payload_json"],
        payload_hash=row["payload_hash"], status=ApprovalStatus(row["status"]),
        requested_by=row["requested_by"], created_at=row["created_at"], decided_at=row["decided_at"],
        decided_by=row["decided_by"], status_reason=row["status_reason"], replaces_id=row["replaces_id"],
    )
