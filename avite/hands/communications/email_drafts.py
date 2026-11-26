"""Local email drafts. Creating a draft queues an approval request; nothing is
ever sent in Phase 1 (no sending code exists)."""

from __future__ import annotations

from typing import Any, Mapping

from avite.core.commands import Origin
from avite.memory.database import Database
from avite.memory.models import ApprovalRequest, Draft
from avite.memory.repositories import DraftRepository
from avite.security.approvals import ApprovalService
from avite.security.validation import MAX_BODY_LEN, MAX_SUBJECT_LEN, validate_email, validate_text

EMAIL_SEND = "email.send"


def email_payload(draft: Draft) -> dict[str, Any]:
    """The exact payload a future sender would transmit, and that the user approves."""
    return {
        "draft_id": draft.id,
        "channel": "email",
        "to": draft.recipient,
        "subject": draft.subject,
        "body": draft.body,
    }


class EmailDraftService:
    def __init__(self, db: Database, drafts: DraftRepository, approvals: ApprovalService) -> None:
        self.db = db
        self.drafts = drafts
        self.approvals = approvals
        approvals.register_action(EMAIL_SEND, self._current_payload)

    def create(self, to: str, subject: str, body: str, *, origin: Origin) -> tuple[Draft, ApprovalRequest]:
        to = validate_email(to)
        # Subject is a single header line: newlines would allow header injection.
        subject = validate_text(subject, "Subject", max_len=MAX_SUBJECT_LEN)
        body = validate_text(body, "Body", max_len=MAX_BODY_LEN, allow_newlines=True)
        with self.db.transaction():  # draft and its approval request are created atomically
            draft = self.drafts.create_email(to, subject, body)
            request = self.approvals.submit(EMAIL_SEND, email_payload(draft), origin)
        return draft, request

    def _current_payload(self, stored: Mapping[str, Any]) -> Mapping[str, Any] | None:
        draft_id = stored["draft_id"]
        if not isinstance(draft_id, int) or isinstance(draft_id, bool):
            raise TypeError("draft_id must be an integer")
        draft = self.drafts.get(draft_id)
        return email_payload(draft) if draft else None
