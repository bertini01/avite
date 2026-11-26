"""Local chat-message drafts (e.g. a WhatsApp reply) bound to the approval queue.

A draft becomes a 'message.send' approval request whose payload is the exact
platform, recipient, contact and text. Editing the text supersedes the request;
approval never carries over. There is NO sending code: approval records the
decision only, until a sender is built on ApprovalService.consume_for_execution.
"""

from __future__ import annotations

from typing import Any, Mapping

from avite.core.commands import Origin
from avite.errors import NotFoundError, ValidationError
from avite.memory.database import Database
from avite.memory.models import ApprovalRequest, Contact, Draft
from avite.memory.repositories import DraftRepository
from avite.security.approvals import ApprovalService
from avite.security.validation import validate_text

MESSAGE_SEND = "message.send"
MAX_MESSAGE_LEN = 4000
PLATFORMS = {"whatsapp"}


def message_payload(draft: Draft) -> dict[str, Any]:
    return {
        "draft_id": draft.id,
        "channel": "message",
        "platform": draft.platform,
        "to": draft.recipient,
        "contact_id": draft.contact_id,
        "text": draft.body,
        "attachments": [],  # attachments are not supported yet; listed so approval covers them
    }


class MessageDraftService:
    def __init__(self, db: Database, drafts: DraftRepository, approvals: ApprovalService) -> None:
        self.db = db
        self.drafts = drafts
        self.approvals = approvals
        approvals.register_action(MESSAGE_SEND, self._current_payload)

    def create(self, contact: Contact, text: str, *, origin: Origin,
               platform: str = "whatsapp") -> tuple[Draft, ApprovalRequest]:
        if platform not in PLATFORMS:
            raise ValidationError(f"Unsupported platform '{platform}'.")
        text = validate_text(text, "Message", max_len=MAX_MESSAGE_LEN, allow_newlines=True)
        with self.db.transaction():
            draft = self.drafts.create_message(platform, contact.name, text, contact.id)
            request = self.approvals.submit(MESSAGE_SEND, message_payload(draft), origin)
        return draft, request

    def revise(self, request_id: int, field: str, value: str, *, origin: Origin) -> ApprovalRequest:
        req = self.approvals.get(request_id)
        if req.action_type != MESSAGE_SEND:
            raise ValidationError(f"Request #{request_id} is not a message draft.")
        if field != "body":
            raise ValidationError("Only the message text can be edited ('edit <id> body <text>'). "
                                  "For another recipient, create a new reply.")
        draft = self.drafts.get(self.approvals.payload_of(req).get("draft_id"))
        if draft is None:
            raise NotFoundError(f"The draft behind request #{request_id} no longer exists.")
        text = validate_text(value, "Message", max_len=MAX_MESSAGE_LEN, allow_newlines=True)
        edited = Draft(draft.id, draft.channel, draft.recipient, draft.subject, text, draft.created_at,
                       draft.updated_at, draft.platform, draft.contact_id)
        return self.approvals.supersede(
            request_id, message_payload(edited), origin=origin,
            apply_change=lambda: self.drafts.update(draft.id, recipient=draft.recipient, subject="", body=text),
        )

    def _current_payload(self, stored: Mapping[str, Any]) -> Mapping[str, Any] | None:
        draft_id = stored["draft_id"]
        if not isinstance(draft_id, int) or isinstance(draft_id, bool):
            raise TypeError("draft_id must be an integer")
        draft = self.drafts.get(draft_id)
        if draft is None:
            return None
        return message_payload(draft) if draft.channel == "message" else {"channel": draft.channel}
