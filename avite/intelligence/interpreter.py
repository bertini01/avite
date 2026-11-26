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
from avite.intelligence.schemas import INTERPRETATION_GRAMMAR_SCHEMA, Interpretation


class InvalidModelOutputError(ModelError):
    """The model's output was malformed or failed validation."""


class UngroundedProposalError(AviteError):
    """The model referred to something the user never said (e.g. an invented address)."""


class MissingDetailsError(AviteError):
    """The model picked a sensible action but could not fill every required field."""

    def __init__(self, action: str, fields: list[str]) -> None:
        self.action, self.fields = action, fields
        super().__init__(f"missing {', '.join(fields)} for {action}")


_FIELD_NAMES = {"target": "what to open", "text": "the text", "item_id": "the item number",
                "email_to": "the recipient's email address", "email_subject": "the subject",
                "email_body": "what the email should say", "edit_field": "which part to change (to, subject or body)"}
_ACTION_NAMES = {"open_app": "open an app", "open_website": "open a website", "remember": "save a memory",
                 "forget": "delete a memory", "draft_email": "draft an email", "edit_draft": "edit a draft",
                 "show_request": "show a request"}

# Words that may appear in a stored memory or new value without the user having
# said them (pronoun shifts, glue words). Anything else must come from the user.
_GLUE_WORDS = {"i", "me", "my", "mine", "you", "your", "the", "a", "an", "that", "this", "is", "am", "are",
               "be", "to", "of", "and", "or", "on", "in", "at", "for", "with", "it", "its", "it's", "s",
               "about", "anything", "everything", "something", "stuff", "things"}
_WORD = re.compile(r"[a-z0-9]+")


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
- draft_email: email_to = the recipient's address, only when the user wrote it. (The email itself is
  written in a separate step; leave subject and body empty.)
- edit_draft: item_id = approval request number, edit_field = to|subject|body, text = the new value.
- message_reply: help reply to the message the user copied. target = the contact's name if the user
  said it, text = how the user wants to reply (e.g. "warm and short", "say I'm sorry").
- message_explain: explain what the copied message means. target = contact name if said.
- message_revise: change the last suggested reply. text = how (e.g. "make it warmer").
- show_queue: list pending approval requests.
- show_request: item_id = approval request number.
- clarify: text = ONE short question, when the request is ambiguous or required details are missing.
- unsupported: text = a brief reason, for anything else. Approving, rejecting or sending is always
  unsupported: the user must type "approve <id>" themselves.

confidence: 0.0-1.0, how certain you are that this is what the user wants.
Fill only the fields the action needs.
Each message gives Context (facts extracted for you) and then the Request to interpret."""

# Few-shot examples, shown as previous turns. Small models follow these far
# more reliably than instructions alone. The system prompt and these examples
# are static so llama.cpp can reuse their processed prefix between requests;
# everything that changes goes into the final user turn.
EXAMPLES: Sequence[tuple[str, dict]] = (
    ("can you pop open the calculator", {"action": "open_app", "target": "calculator", "confidence": 0.95}),
    ("i want to watch something on youtube", {"action": "open_website", "target": "youtube", "confidence": 0.9}),
    ("bring up python.org for me", {"action": "open_website", "target": "python.org", "confidence": 0.9}),
    ("please note that I work remotely on GMT+2 hours",
     {"action": "remember", "text": "I work remotely on GMT+2 hours", "confidence": 0.9}),
    ("keep in mind that I don't like long meetings",
     {"action": "remember", "text": "I don't like long meetings", "confidence": 0.9}),
    ("what do you know about my email preferences",
     {"action": "list_memory", "text": "email", "confidence": 0.85}),
    ("write to jane@example.com and ask if Friday's meeting is still on",
     {"action": "draft_email", "email_to": "jane@example.com", "confidence": 0.85}),
    ("remove memory 5", {"action": "forget", "item_id": 5, "confidence": 0.9}),
    ("email my manager about the report",
     {"action": "clarify", "text": "What is your manager's email address?", "confidence": 0.9}),
    ("change the subject of request 3 to Updated report",
     {"action": "edit_draft", "item_id": 3, "edit_field": "subject", "text": "Updated report", "confidence": 0.9}),
    ("help me reply to Sam, keep it short and warm",
     {"action": "message_reply", "target": "Sam", "text": "keep it short and warm", "confidence": 0.9}),
    ("what do you think she means?", {"action": "message_explain", "confidence": 0.85}),
    ("make it more natural", {"action": "message_revise", "text": "make it more natural", "confidence": 0.9}),
    ("approve request 2", {"action": "unsupported",
     "text": "Approvals must be typed exactly: approve 2", "confidence": 0.95}),
    ("go ahead and send it", {"action": "unsupported",
     "text": "Sending needs your explicit approval: type 'approve <id>'.", "confidence": 0.95}),
    ("delete all my files", {"action": "unsupported", "text": "I can't delete files.", "confidence": 0.95}),
)

_NUMBER = re.compile(r"\d+")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_WEB = re.compile(r"(?:https?://)?(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?:/\S*)?")


def _context_block(text: str, pending: Sequence[PendingSummary], recent: Sequence[Turn]) -> str:
    """Deterministically extracted facts that help a small model fill fields."""
    emails = _EMAIL.findall(text)
    webs = [w for w in _WEB.findall(text) if not any(w in e for e in emails)]
    numbers = _NUMBER.findall(text)
    lines = [
        "Email addresses in the request: " + (", ".join(emails) or "none"),
        "Web addresses in the request: " + (", ".join(webs) or "none"),
        "Numbers in the request: " + (", ".join(numbers) or "none"),
        "Pending approval requests: " + ("; ".join(f'#{p.id} to {p.to} "{p.subject}"' for p in pending) or "none"),
        "Recent conversation: " + (" | ".join(f'user: "{t.user}" -> {t.outcome}' for t in recent) or "none"),
    ]
    return "Context:\n" + "\n".join(lines)


def user_turn(text: str, pending: Sequence[PendingSummary] = (), recent: Sequence[Turn] = ()) -> str:
    return f"{_context_block(text, pending, recent)}\nRequest: {text}"


class Interpreter:
    def __init__(self, manager: ModelManager, router: Router, *, apps: Iterable[str], sites: Iterable[str]) -> None:
        self.manager = manager
        self.router = router
        self.apps = sorted(apps)
        self.sites = sorted(sites)

    def build_messages(self, text: str, pending: Sequence[PendingSummary], recent: Sequence[Turn]) -> list[dict]:
        system = SYSTEM_PROMPT.format(apps=", ".join(self.apps), sites=", ".join(self.sites))
        messages = [{"role": "system", "content": system}]
        for user, answer in EXAMPLES:
            messages.append({"role": "user", "content": user_turn(user)})
            messages.append({"role": "assistant", "content": json.dumps(answer)})
        messages.append({"role": "user", "content": user_turn(text, pending, recent)})
        return messages

    def interpret(
        self, text: str, *, pending: Sequence[PendingSummary] = (), recent: Sequence[Turn] = ()
    ) -> Proposal:
        result = self.manager.generate(
            self.build_messages(text, pending, recent),
            json_schema=INTERPRETATION_GRAMMAR_SCHEMA, max_tokens=120, temperature=0.1, timeout=120,
        )
        interp = parse_interpretation(result.text)
        proposal = self.to_proposal(interp, text, pending)
        proposal.model_seconds = result.seconds
        return proposal

    # -- validation, grounding, rendering ------------------------------------------------
    def to_proposal(self, interp: Interpretation, user_text: str, pending: Sequence[PendingSummary]) -> Proposal:
        _tidy(interp)
        if interp.action == "show_request" and not _NUMBER.search(user_text):
            # "show me what's waiting": no number typed -> the queue, not an id guessed from context
            interp.action, interp.item_id = "show_queue", None
        if interp.action == "clarify":
            return Proposal("clarify", interp, message=interp.text or "Could you say a bit more about what you want?")
        if interp.action == "unsupported":
            return Proposal("unsupported", interp, message=interp.text or "I can't do that yet.")
        self._check_grounding(interp, user_text, pending)
        if interp.action == "draft_email":
            if not interp.email_to:
                return Proposal("clarify", interp, message="Who should the email go to? Please include their "
                                                            "email address.")
            return Proposal("compose", interp)  # two-pass composition (intelligence/composer.py)
        try:
            command_text, expected = self._render(interp)
        except MissingDetailsError as exc:
            needed = " and ".join(_FIELD_NAMES.get(f, f) for f in exc.fields)
            what = _ACTION_NAMES.get(exc.action, exc.action)
            return Proposal("clarify", interp, message=f"I understood you want to {what}, but I still need {needed}. "
                                                       "Could you include that?")
        command = self.router.parse(command_text)
        if command.intent not in expected[0] or any(command.args.get(k) != v for k, v in expected[1].items()):
            raise InvalidModelOutputError(
                "The model's proposal did not survive deterministic parsing unchanged; it was discarded."
            )
        return Proposal("command", interp, command_text=command_text, command=command)

    def finalize_email(self, interp: Interpretation, subject: str, body: str) -> Proposal:
        """Turn a composed email into a command proposal (same deterministic checks)."""
        interp.email_subject, interp.email_body = subject, body
        command_text, expected = self._render(interp)
        command = self.router.parse(command_text)
        if command.intent not in expected[0] or any(command.args.get(k) != v for k, v in expected[1].items()):
            raise InvalidModelOutputError("The composed email could not be represented safely; it was discarded.")
        return Proposal("command", interp, command_text=command_text, command=command)

    def _check_grounding(self, interp: Interpretation, user_text: str, pending: Sequence[PendingSummary]) -> None:
        lowered = user_text.lower()
        if interp.action == "draft_email" and interp.email_to and interp.email_to.lower() not in lowered:
            raise UngroundedProposalError(
                f"The model suggested the address '{interp.email_to}', which you did not write. "
                "Please include the recipient's email address."
            )
        if interp.action in ("message_reply", "message_explain") and interp.target:
            # A contact name must be the user's own word; never a guess. Otherwise: no contact.
            if not set(_WORD.findall(interp.target.lower())) <= set(_WORD.findall(lowered)) \
                    or "|" in interp.target:
                interp.target = None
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
        stated = None
        if interp.action == "remember":
            stated = interp.text
        elif interp.action == "edit_draft" and interp.edit_field in ("to", "subject"):
            stated = interp.text
        if stated:
            said = set(_WORD.findall(lowered))
            added = [w for w in _WORD.findall(stated.lower()) if w not in said and w not in _GLUE_WORDS]
            if added:
                raise UngroundedProposalError(
                    f"The model added words you did not say ({', '.join(added[:5])}). Nothing was changed; "
                    "please phrase it again or type the exact command."
                )
        if interp.item_id is not None:
            numbers = {int(n) for n in _NUMBER.findall(user_text)}
            known = {p.id for p in pending} if interp.action == "edit_draft" else set()
            if interp.item_id not in numbers and interp.item_id not in known:
                raise UngroundedProposalError(
                    f"The model referred to item #{interp.item_id}, which you did not mention. Please give the number."
                )

    @staticmethod
    def _render(i: Interpretation) -> tuple[str, tuple[set[Intent], dict]]:
        """Return (command text, (acceptable intents, args the parse must reproduce))."""

        def need(*names):
            missing = [n for n in names if getattr(i, n) is None or (isinstance(getattr(i, n), str)
                                                                     and not getattr(i, n).strip())]
            if missing:
                raise MissingDetailsError(i.action, missing)

        opens = {Intent.OPEN_APP, Intent.OPEN_WEBSITE}
        if i.action in ("open_app", "open_website"):
            need("target")
            return f"open {i.target}", (opens, {})
        if i.action == "remember":
            need("text")
            return f"remember {i.text}", ({Intent.REMEMBER}, {"content": i.text})
        if i.action == "list_memory":
            # "what do you remember about me" -> query "me": glue words alone mean "everything".
            query = i.text if i.text and set(_WORD.findall(i.text.lower())) - _GLUE_WORDS else None
            return (f"memory {query}" if query else "memory"), ({Intent.LIST_MEMORY}, {})
        if i.action == "forget":
            need("item_id")
            return f"forget {i.item_id}", ({Intent.FORGET}, {"id": i.item_id})
        if i.action == "draft_email":
            need("email_to", "email_subject", "email_body")
            if "|" in i.email_subject or "\\n" in i.email_body:
                raise InvalidModelOutputError("The proposed subject or body contains characters that cannot be represented safely.")
            body = i.email_body.replace("\r\n", "\n").replace("\n", "\\n")
            text = f"draft email to {i.email_to} | Subject: {i.email_subject} | {body}"
            return text, ({Intent.DRAFT_EMAIL}, {"to": i.email_to, "subject": i.email_subject,
                                                 "body": i.email_body.replace("\r\n", "\n")})
        if i.action == "edit_draft":
            need("item_id", "edit_field", "text")
            value = i.text.replace("\n", "\\n") if i.edit_field == "body" else i.text
            if i.edit_field != "body" and "\n" in i.text:
                raise InvalidModelOutputError("A subject or address cannot contain line breaks.")
            return f"edit {i.item_id} {i.edit_field} {value}", (
                {Intent.EDIT_DRAFT}, {"id": i.item_id, "field": i.edit_field, "value": i.text})
        if i.action == "message_reply":
            head = f"reply to {i.target}" if i.target else "reply"
            instruction = (i.text or "").replace("|", "/")
            return (f"{head} | {instruction}" if instruction else head), ({Intent.MESSAGE_REPLY}, {})
        if i.action == "message_explain":
            return (f"explain from {i.target}" if i.target else "explain"), ({Intent.MESSAGE_EXPLAIN}, {})
        if i.action == "message_revise":
            need("text")
            return f"revise {i.text}", ({Intent.MESSAGE_REVISE}, {"instruction": i.text})
        if i.action == "show_queue":
            return "queue", ({Intent.QUEUE}, {})
        if i.action == "show_request":
            need("item_id")
            return f"show {i.item_id}", ({Intent.SHOW}, {"id": i.item_id})
        raise InvalidModelOutputError(f"Unknown action '{i.action}'.")


def _tidy(i: Interpretation) -> None:
    """Strip stray trailing punctuation small models leave on single-line fields."""
    for name in ("target", "text", "email_subject"):
        value = getattr(i, name)
        if isinstance(value, str):
            setattr(i, name, value.strip().rstrip(",;'\"").strip())


def parse_interpretation(raw: str) -> Interpretation:
    try:
        return Interpretation.model_validate_json(raw)
    except PydanticValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ())) or "response"
        raise InvalidModelOutputError(f"The model returned an invalid response ({where}: {first['msg']}).") from None
