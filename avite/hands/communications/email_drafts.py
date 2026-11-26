"""Local email drafts. Creating a draft queues an approval request; nothing is
ever sent in Phase 1 (no sending code exists)."""

from __future__ import annotations

from typing import Any, Mapping

from avite.core.commands import Origin
from avite.errors import NotFoundError, ValidationError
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

    def revise(self, request_id: int, field: str, value: str, *, origin: Origin) -> ApprovalRequest:
        """Edit one field of the draft behind ``request_id``.

        The old request is superseded and a new pending request is returned:
        an approval never carries over to changed content.
        """
        req = self.approvals.get(request_id)
        if req.action_type != EMAIL_SEND:
            raise ValidationError(f"Request #{request_id} is not an email draft.")
        draft = self.drafts.get(self.approvals.payload_of(req).get("draft_id"))
        if draft is None:
            raise NotFoundError(f"The draft behind request #{request_id} no longer exists.")
        fields = {"to": draft.recipient, "subject": draft.subject, "body": draft.body}
        if field == "to":
            fields["to"] = validate_email(value)
        elif field == "subject":
            fields["subject"] = validate_text(value, "Subject", max_len=MAX_SUBJECT_LEN)
        elif field == "body":
            fields["body"] = validate_text(value, "Body", max_len=MAX_BODY_LEN, allow_newlines=True)
        else:
            raise ValidationError("You can edit 'to', 'subject' or 'body'.")

        edited = Draft(draft.id, draft.channel, fields["to"], fields["subject"], fields["body"],
                       draft.created_at, draft.updated_at)
        return self.approvals.supersede(
            request_id, email_payload(edited), origin=origin,
            apply_change=lambda: self.drafts.update(
                draft.id, recipient=fields["to"], subject=fields["subject"], body=fields["body"]
            ),
        )

    def _current_payload(self, stored: Mapping[str, Any]) -> Mapping[str, Any] | None:
        draft_id = stored["draft_id"]
        if not isinstance(draft_id, int) or isinstance(draft_id, bool):
            raise TypeError("draft_id must be an integer")
        draft = self.drafts.get(draft_id)
        return email_payload(draft) if draft else None
