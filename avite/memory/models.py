"""Plain data records returned by repositories."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class MemoryCategory(StrEnum):
    PERSONAL_PREFERENCE = "personal_preference"
    COMMUNICATION_PREFERENCE = "communication_preference"
    CONTACT = "contact"
    ACTIVE_PROJECT = "active_project"
    GOAL = "goal"
    IMPORTANT_FACT = "important_fact"
    TEMPORARY_CONTEXT = "temporary_context"


class SourceType(StrEnum):
    USER_EXPLICIT = "user_explicit"  # the user said it, as a fact to keep
    USER_CONTENT = "user_content"  # extracted from content the user provided (e.g. a pasted message)
    AI_SUGGESTED = "ai_suggested"  # the AI proposed it; unconfirmed until the user confirms
    AI_INFERRED = "ai_inferred"  # the AI concluded it; never treated as fact without confirmation


@dataclass(frozen=True)
class Memory:
    id: int
    content: str
    created_at: str
    category: MemoryCategory = MemoryCategory.IMPORTANT_FACT
    source_type: SourceType = SourceType.USER_EXPLICIT
    confidence: float = 1.0
    status: str = "confirmed"  # confirmed | unconfirmed
    source_ref: str | None = None
    updated_at: str | None = None
    expires_at: str | None = None
    contact_id: int | None = None

    @property
    def confirmed(self) -> bool:
        return self.status == "confirmed"


@dataclass(frozen=True)
class Contact:
    id: int
    name: str
    relationship: str
    tone: str
    language: str
    retain_context: bool
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class Draft:
    id: int
    channel: str
    recipient: str
    subject: str
    body: str
    created_at: str
    updated_at: str
    platform: str = "email"
    contact_id: int | None = None


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    INVALIDATED = "invalidated"  # integrity check failed (tampering or unexpected change)
    SUPERSEDED = "superseded"  # replaced by a new request after the user edited the draft
    EXPIRED = "expired"  # approved too long ago to be executed
    EXECUTED = "executed"


@dataclass(frozen=True)
class ApprovalRequest:
    id: int
    action_type: str
    payload_json: str  # canonical JSON, exactly what was hashed
    payload_hash: str
    status: ApprovalStatus
    requested_by: str
    created_at: str
    decided_at: str | None
    decided_by: str | None
    status_reason: str | None
    replaces_id: int | None = None  # the request this one superseded, if any


@dataclass(frozen=True)
class AuditEntry:
    id: int
    ts: str
    origin: str
    event: str
    outcome: str
    details: dict[str, Any]
