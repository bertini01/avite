"""Natural language -> validated, grounded command proposal.

Pipeline: prompt -> local model (grammar-constrained JSON) -> Pydantic
validation -> grounding checks -> render to a deterministic command string ->
re-parse with the deterministic Router and verify the arguments survived
unchanged. The result is only a *proposal*; the core decides whether and how
it runs.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from pydantic import ValidationError as PydanticValidationError

from avite.core.commands import Command, Intent
from avite.core.router import Router
from avite.errors import AviteError
from avite.intelligence.model_manager import ModelError, ModelManager
from avite.intelligence.schemas import INTERPRETATION_SCHEMA, Interpretation


class InvalidModelOutputError(ModelError):
    """The model's output was malformed or failed validation."""


class UngroundedProposalError(AviteError):
    """The model referred to something the user never said (e.g. an invented address)."""


@dataclass(frozen=True)
class Turn:
    user: str
    outcome: str  # e.g. "ran: open notepad", "asked: which address?"


@dataclass(frozen=True)
class PendingSummary:
    id: int
    to: str
    subject: str


@dataclass
class Proposal:
    kind: str  # "command" | "clarify" | "unsupported"
    interpretation: Interpretation
    command_text: str | None = None
    command: Command | None = None
    message: str | None = None
    model_seconds: float = 0.0
    notes: list[str] = field(default_factory=list)


SYSTEM_PROMPT = """\
You are the command interpreter inside Avite, a private assistant on the user's Windows PC.
Map the user's request to exactly ONE action as JSON. You never perform actions yourself.

Actions:
- open_app: target = one of: {apps}.
- open_website: target = one of: {sites}, or a URL/domain the user explicitly wrote. Never invent URLs.
- remember: text = the fact or preference to save, as the user stated it (first person).
- list_memory: text = optional search words.
- forget: item_id = the memory number the user gave.
- draft_email: email_to, email_subject, email_body. Only when the user wrote the recipient's address.
  Write a short body from what the user said. Never invent facts, dates or promises.
- edit_draft: item_id = approval request number, edit_field = to|subject|body, text = the new value.
- show_queue: list pending approval requests.
- show_request: item_id = approval request number.
- clarify: text = ONE short question, when the request is ambiguous or required details are missing.
- unsupported: text = a brief reason, for anything else. Approving, rejecting or sending is always
  unsupported: the user must type "approve <id>" themselves.

confidence: 0.0-1.0, how certain you are that this is what the user wants.
Fill only the fields the action needs.

Pending approval requests: {pending}
Recent conversation: {recent}"""

# Few-shot examples, shown as previous turns. Small models follow these far
# more reliably than instructions alone.
EXAMPLES: Sequence[tuple[str, dict]] = (
    ("can you pop open the calculator", {"action": "open_app", "target": "calculator", "confidence": 0.95}),
    ("i want to watch something on youtube", {"action": "open_website", "target": "youtube", "confidence": 0.9}),
    ("please note that I work remotely on GMT+2 hours",
     {"action": "remember", "text": "I work remotely on GMT+2 hours", "confidence": 0.9}),
    ("what do you know about my email preferences",
     {"action": "list_memory", "text": "email", "confidence": 0.85}),
    ("write to jane@example.com and ask if Friday's meeting is still on",
     {"action": "draft_email", "email_to": "jane@example.com", "email_subject": "Friday's meeting",
      "email_body": "Hi Jane,\n\nIs Friday's meeting still on?\n\nThanks", "confidence": 0.85}),
    ("email my manager about the report",
     {"action": "clarify", "text": "What is your manager's email address?", "confidence": 0.9}),
    ("change the subject of request 3 to Updated report",
     {"action": "edit_draft", "item_id": 3, "edit_field": "subject", "text": "Updated report", "confidence": 0.9}),
    ("go ahead and send it", {"action": "unsupported",
     "text": "Sending needs your explicit approval: type 'approve <id>'.", "confidence": 0.95}),
    ("delete all my files", {"action": "unsupported", "text": "I can't delete files.", "confidence": 0.95}),
)

_NUMBER = re.compile(r"\d+")


class Interpreter:
    def __init__(self, manager: ModelManager, router: Router, *, apps: Iterable[str], sites: Iterable[str]) -> None:
        self.manager = manager
        self.router = router
        self.apps = sorted(apps)
        self.sites = sorted(sites)

    def build_messages(self, text: str, pending: Sequence[PendingSummary], recent: Sequence[Turn]) -> list[dict]:
        pending_txt = "; ".join(f'#{p.id} to {p.to} "{p.subject}"' for p in pending) or "none"
        recent_txt = " | ".join(f'user: "{t.user}" -> {t.outcome}' for t in recent) or "none"
        system = SYSTEM_PROMPT.format(apps=", ".join(self.apps), sites=", ".join(self.sites),
                                      pending=pending_txt, recent=recent_txt)
        messages = [{"role": "system", "content": system}]
        for user, answer in EXAMPLES:
            messages.append({"role": "user", "content": user})
            messages.append({"role": "assistant", "content": json.dumps(answer)})
        messages.append({"role": "user", "content": text})
        return messages

    def interpret(
        self, text: str, *, pending: Sequence[PendingSummary] = (), recent: Sequence[Turn] = ()
    ) -> Proposal:
        result = self.manager.generate(
            self.build_messages(text, pending, recent),
            json_schema=INTERPRETATION_SCHEMA, max_tokens=400, temperature=0.1, timeout=120,
        )
        interp = parse_interpretation(result.text)
        proposal = self.to_proposal(interp, text, pending)
        proposal.model_seconds = result.seconds
        return proposal

    # -- validation, grounding, rendering ------------------------------------------------
    def to_proposal(self, interp: Interpretation, user_text: str, pending: Sequence[PendingSummary]) -> Proposal:
        if interp.action == "clarify":
            return Proposal("clarify", interp, message=interp.text or "Could you say a bit more about what you want?")
        if interp.action == "unsupported":
            return Proposal("unsupported", interp, message=interp.text or "I can't do that yet.")
        self._check_grounding(interp, user_text, pending)
        command_text, expected = self._render(interp)
        command = self.router.parse(command_text)
        if command.intent not in expected[0] or any(command.args.get(k) != v for k, v in expected[1].items()):
            raise InvalidModelOutputError(
                "The model's proposal did not survive deterministic parsing unchanged; it was discarded."
            )
        return Proposal("command", interp, command_text=command_text, command=command)

    def _check_grounding(self, interp: Interpretation, user_text: str, pending: Sequence[PendingSummary]) -> None:
        lowered = user_text.lower()
        if interp.action == "draft_email" and interp.email_to and interp.email_to.lower() not in lowered:
            raise UngroundedProposalError(
                f"The model suggested the address '{interp.email_to}', which you did not write. "
                "Please include the recipient's email address."
            )
        if interp.action == "open_website" and interp.target:
            target = interp.target.lower()
            if target not in self.sites:
                host = re.sub(r"^[a-z]+://", "", target).split("/")[0].removeprefix("www.")
                name = host.split(".")[0]
                if name in self.sites and name in lowered:
                    # "youtube.com" for "open youtube": use the vetted catalog entry.
                    interp.target = name
                elif host not in lowered:
                    raise UngroundedProposalError(
                        f"The model suggested '{interp.target}', which you did not mention. Please give the address."
                    )
        if interp.item_id is not None:
            numbers = {int(n) for n in _NUMBER.findall(user_text)}
            known = {p.id for p in pending} if interp.action in {"edit_draft", "show_request"} else set()
            if interp.item_id not in numbers and interp.item_id not in known:
                raise UngroundedProposalError(
                    f"The model referred to item #{interp.item_id}, which you did not mention. Please give the number."
                )

    @staticmethod
    def _render(i: Interpretation) -> tuple[str, tuple[set[Intent], dict]]:
        """Return (command text, (acceptable intents, args the parse must reproduce))."""

        def need(*values):
            if any(v is None or (isinstance(v, str) and not v.strip()) for v in values):
                raise InvalidModelOutputError(f"The model chose '{i.action}' but left out required details.")

        opens = {Intent.OPEN_APP, Intent.OPEN_WEBSITE}
        if i.action in ("open_app", "open_website"):
            need(i.target)
            return f"open {i.target}", (opens, {})
        if i.action == "remember":
            need(i.text)
            return f"remember {i.text}", ({Intent.REMEMBER}, {"content": i.text})
        if i.action == "list_memory":
            return (f"memory {i.text}" if i.text else "memory"), ({Intent.LIST_MEMORY}, {})
        if i.action == "forget":
            need(i.item_id)
            return f"forget {i.item_id}", ({Intent.FORGET}, {"id": i.item_id})
        if i.action == "draft_email":
            need(i.email_to, i.email_subject, i.email_body)
            if "|" in i.email_subject or "\\n" in i.email_body:
                raise InvalidModelOutputError("The proposed subject or body contains characters that cannot be represented safely.")
            body = i.email_body.replace("\r\n", "\n").replace("\n", "\\n")
            text = f"draft email to {i.email_to} | Subject: {i.email_subject} | {body}"
            return text, ({Intent.DRAFT_EMAIL}, {"to": i.email_to, "subject": i.email_subject,
                                                 "body": i.email_body.replace("\r\n", "\n")})
        if i.action == "edit_draft":
            need(i.item_id, i.edit_field, i.text)
            value = i.text.replace("\n", "\\n") if i.edit_field == "body" else i.text
            if i.edit_field != "body" and "\n" in i.text:
                raise InvalidModelOutputError("A subject or address cannot contain line breaks.")
            return f"edit {i.item_id} {i.edit_field} {value}", (
                {Intent.EDIT_DRAFT}, {"id": i.item_id, "field": i.edit_field, "value": i.text})
        if i.action == "show_queue":
            return "queue", ({Intent.QUEUE}, {})
        if i.action == "show_request":
            need(i.item_id)
            return f"show {i.item_id}", ({Intent.SHOW}, {"id": i.item_id})
        raise InvalidModelOutputError(f"Unknown action '{i.action}'.")


def parse_interpretation(raw: str) -> Interpretation:
    try:
        return Interpretation.model_validate_json(raw)
    except PydanticValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ())) or "response"
        raise InvalidModelOutputError(f"The model returned an invalid response ({where}: {first['msg']}).") from None
