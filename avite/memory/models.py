"""Plain data records returned by repositories."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


@dataclass(frozen=True)
class Memory:
    id: int
    content: str
    created_at: str


@dataclass(frozen=True)
class Draft:
    id: int
    channel: str
    recipient: str
    subject: str
    body: str
    created_at: str
    updated_at: str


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
