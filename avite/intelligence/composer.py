"""Two-pass email composition.

Pass 1 (structured, grammar-constrained): plan the email from the user's words:
recipient, purpose, facts, tone, subject, and anything important that is missing.
Deterministic checks between passes keep only what the user actually said.

Pass 2 (free text): write the body from the checked plan and the user's confirmed
communication preferences. The body is validated (no placeholders, no numbers,
dates or addresses the user never gave) and retried once before giving up.

The result is only text. It reaches the approval queue through the normal
router/policy path, as a draft prepared by the model; nothing is sent.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from avite.intelligence.model_manager import ModelError, ModelManager
from avite.intelligence.schemas import grammar_schema
from avite.security.validation import MAX_BODY_LEN, MAX_SUBJECT_LEN

Tone = Literal["formal", "professional", "friendly", "warm", "casual"]


class EmailPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    recipient_email: str | None = Field(default=None, max_length=254)
    recipient_name: str | None = Field(default=None, max_length=80)
    purpose: str = Field(max_length=300)
    key_facts: list[str] = Field(default_factory=list, max_length=8)
    tone: Tone = "professional"
    subject: str = Field(max_length=MAX_SUBJECT_LEN)
    missing: list[str] = Field(default_factory=list, max_length=3)


PLAN_SCHEMA = grammar_schema(EmailPlan.model_json_schema())

PLAN_PROMPT = """\
You plan emails for the user. Read the request and return JSON:
- recipient_email: the address the user wrote.
- recipient_name: the recipient's name only if the user said it, else null.
- purpose: one sentence, what the email must achieve.
- key_facts: short facts the email must contain, using ONLY what the user said. Never add dates,
  times, amounts, names or promises the user did not state.
- tone: formal | professional | friendly | warm | casual (from the request and the user's preferences).
- subject: a short, specific subject line.
- missing: at most one question, ONLY if the email cannot be written sensibly without it
  (e.g. the user says "the date we agreed" but gives no date). Usually empty."""

PLAN_EXAMPLE_USER = ("Request: email jane@example.com and tell her I can't make Friday's meeting, "
                     "ask if Monday works\nUser preferences: Prefers concise emails")
PLAN_EXAMPLE = {
    "recipient_email": "jane@example.com", "recipient_name": "Jane",
    "purpose": "Decline Friday's meeting and propose Monday instead",
    "key_facts": ["cannot attend Friday's meeting", "asks whether Monday works"],
    "tone": "professional", "subject": "Friday's meeting", "missing": [],
}

WRITE_PROMPT = """\
Write the body of an email for the user, in the user's voice. Output ONLY the body text:
no subject line, no explanations. Use only the facts given; never invent dates, times, amounts,
names, events or promises. Do not use placeholders such as [Name] or [Date]. Greet the recipient
by name only if a name is given. End with a short sign-off; add the user's name only if it is
given in the preferences."""

_PLACEHOLDER = re.compile(r"\[[^\]\n]{1,40}\]|<[A-Za-z ]{2,30}>|\{[A-Za-z ]{2,30}\}")
# Name placeholders small models insist on ("Dear [Recipient's Name]", "[Your Name]").
# Removing them invents nothing; any other placeholder is genuinely missing information.
_NAME_PLACEHOLDER = re.compile(r"[\[<{][^\]>}\n]{0,25}\bname\b[^\]>}\n]{0,10}[\]>}]", re.I)
_GREETING = re.compile(r"^(dear|hi|hello|hey|good (morning|afternoon|evening))\b", re.I)
_NUMBER = re.compile(r"\d+")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_WORD = re.compile(r"[a-z0-9]+")
_GLUE = {"i", "me", "my", "you", "your", "the", "a", "an", "to", "of", "and", "or", "on", "in", "at", "for",
         "with", "is", "are", "be", "that", "this", "it", "can", "will", "would", "if", "about", "ask", "asks",
         "tell", "her", "him", "them", "his", "she", "he", "they", "we", "our", "us", "not", "t", "s"}


# Words that carry no facts (email boilerplate and glue); everything else is "content".
_BOILERPLATE = _GLUE | {
    "hope", "email", "finds", "well", "writing", "write", "would", "like", "just", "wanted", "want", "please",
    "thank", "thanks", "regards", "best", "kind", "dear", "hello", "greatly", "appreciate", "know", "have",
    "been", "this", "that", "with", "your", "from", "will", "could", "should", "there", "their", "which",
    "what", "when", "also", "very", "much", "time", "help", "assistance", "update", "updates", "reach",
    "inform", "informing", "touch", "message", "regarding", "looking", "forward", "hear", "soon", "sincerely",
    "kindly", "provide", "possible", "understanding", "again", "here", "able", "make", "sure", "need", "glad",
}
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _content_words(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if len(w) >= 4 and w not in _BOILERPLATE]


def _covers(word: str, pool: set[str]) -> bool:
    return word in pool or word[:5] in {p[:5] for p in pool}


def _greeting_fix(body: str, request: str, recipient_name: str | None) -> str:
    """A greeting may only name someone the user named ("Dear John" from john@... is a guess)."""
    lines = body.split("\n")
    if not lines or not _GREETING.match(lines[0].strip()):
        return body
    said = set(_WORD.findall(_EMAIL.sub(" ", request).lower()))
    greeting_words = set(_WORD.findall(lines[0].lower())) - {"dear", "hi", "hello", "hey", "good", "morning",
                                                             "afternoon", "evening", "mr", "mrs", "ms", "dr"}
    if greeting_words and not greeting_words <= said:
        lines[0] = f"Hello {recipient_name}," if recipient_name else "Hello,"
    return "\n".join(lines)


def _coverage_problem(body: str, plan: "EmailPlan") -> str | None:
    wanted = _content_words(" ".join(plan.key_facts) or plan.purpose)
    if not wanted:
        return None
    present = set(_content_words(body))
    missing = [w for w in dict.fromkeys(wanted) if not _covers(w, present)]
    if len(missing) > len(set(wanted)) / 2:
        return f"it does not say what you asked (missing: {', '.join(missing[:4])})"
    return None


def _novel_sentences(body: str, sources: str) -> list[str]:
    pool = set(_content_words(sources))
    flagged = []
    for sentence in _SENTENCE.split(body.replace("\n", " ")):
        novel = [w for w in _content_words(sentence) if not _covers(w, pool)]
        if len(set(novel)) >= 3:
            flagged.append(sentence.strip())
    return flagged


class ComposeError(ModelError):
    """The model could not produce an acceptable email."""


@dataclass
class ComposeResult:
    kind: str  # "draft" | "clarify"
    plan: EmailPlan | None = None
    subject: str | None = None
    body: str | None = None
    question: str | None = None
    notes: list[str] = field(default_factory=list)  # facts dropped by grounding, retries, ...
    seconds: float = 0.0


class EmailComposer:
    def __init__(self, manager: ModelManager) -> None:
        self.manager = manager

    def compose(self, request: str, recipient: str, preferences: Sequence[str] = ()) -> ComposeResult:
        prefs = "; ".join(preferences) or "none"
        notes: list[str] = []
        seconds = 0.0

        # -- pass 1: plan ------------------------------------------------------------
        result = self.manager.generate(
            [{"role": "system", "content": PLAN_PROMPT},
             {"role": "user", "content": PLAN_EXAMPLE_USER},
             {"role": "assistant", "content": json.dumps(PLAN_EXAMPLE)},
             {"role": "user", "content": f"Request: {request}\nUser preferences: {prefs}"}],
            json_schema=PLAN_SCHEMA, max_tokens=350, temperature=0.1, timeout=120,
        )
        seconds += result.seconds
        try:
            plan = EmailPlan.model_validate_json(result.text)
        except PydanticValidationError as exc:
            raise ComposeError(f"The model returned an invalid email plan ({exc.errors()[0]['msg']}).") from None

        plan.recipient_email = recipient  # grounded upstream; never the model's version
        if plan.recipient_name:
            # Whole words only, ignoring addresses: "john@example.com" does not say the name is John.
            said = set(_WORD.findall(_EMAIL.sub(" ", request).lower()))
            if not set(_WORD.findall(plan.recipient_name.lower())) <= said:
                plan.recipient_name = None
        kept = [f for f in plan.key_facts if f and not _added_words(f, request)]
        if len(kept) != len(plan.key_facts):
            notes.append(f"dropped {len(plan.key_facts) - len(kept)} detail(s) you did not mention")
        plan.key_facts = kept
        if plan.missing and plan.missing[0].strip():
            return ComposeResult("clarify", plan=plan, question=plan.missing[0].strip(), notes=notes, seconds=seconds)
        if not plan.subject.strip():
            plan.subject = plan.purpose[:MAX_SUBJECT_LEN]

        # -- pass 2: write -----------------------------------------------------------------
        brief = {"to": plan.recipient_name or "(no name given)", "purpose": plan.purpose,
                 "facts": plan.key_facts, "tone": plan.tone, "user preferences": prefs}
        messages = [{"role": "system", "content": WRITE_PROMPT},
                    {"role": "user", "content": json.dumps(brief, ensure_ascii=False)}]
        problem = None
        for attempt in range(2):
            if problem:
                messages = messages + [{"role": "user", "content": f"Rewrite it. Problem: {problem}"}]
            written = self.manager.generate(messages, max_tokens=350, temperature=0.4, timeout=180)
            seconds += written.seconds
            body = _clean_body(written.text, plan.recipient_name)
            leftover = _PLACEHOLDER.search(body)
            if leftover:  # e.g. [Date]: information the user has not given
                return ComposeResult("clarify", plan=plan, notes=notes, seconds=seconds,
                                     question=f"The email needs a detail you didn't give: what should replace "
                                              f"{leftover.group(0)}?")
            body = _greeting_fix(body, request, plan.recipient_name)
            problem = _body_problem(body, request, plan) or _coverage_problem(body, plan)
            if problem is None:
                if attempt:
                    notes.append("rewritten once to remove invented details")
                sources = " ".join([request, plan.purpose, *plan.key_facts, prefs, plan.subject])
                for sentence in _novel_sentences(body, sources):
                    notes.append(f"check this sentence, it adds details you didn't give: \"{sentence[:90]}\"")
                return ComposeResult("draft", plan=plan, subject=plan.subject.replace("|", "-").strip(),
                                     body=body, notes=notes, seconds=seconds)
        raise ComposeError(f"The drafted email was not acceptable ({problem}). Please add more detail or write it "
                           "with 'draft email to ...'.")


def _added_words(text: str, source: str) -> list[str]:
    said = set(_WORD.findall(source.lower()))
    stems = {w[:5] for w in said}
    return [w for w in _WORD.findall(text.lower())
            if w not in said and w not in _GLUE and w[:5] not in stems and len(w) > 2]


def _clean_body(text: str, recipient_name: str | None = None) -> str:
    lines = text.replace("\r\n", "\n").strip().split("\n")
    if lines and lines[0].lower().startswith("subject:"):
        lines = lines[1:]
    cleaned = []
    for line in lines:
        if _NAME_PLACEHOLDER.search(line):
            if _GREETING.match(line.strip()):
                line = f"Hello {recipient_name}," if recipient_name else "Hello,"
            else:
                line = _NAME_PLACEHOLDER.sub("", line).rstrip(" ,")
                if not line.strip():
                    continue  # a signature line that was only a placeholder
        cleaned.append(line)
    return "\n".join(cleaned).strip()


def _body_problem(body: str, request: str, plan: EmailPlan) -> str | None:
    if not body:
        return "the body is empty"
    if len(body) > MAX_BODY_LEN:
        return "the body is too long"
    placeholder = _PLACEHOLDER.search(body)
    if placeholder:
        return f"it contains a placeholder {placeholder.group(0)}"
    allowed_numbers = set(_NUMBER.findall(request))
    invented = [n for n in _NUMBER.findall(body) if n not in allowed_numbers]
    if invented:
        return f"it mentions numbers or dates you did not give ({', '.join(invented[:3])})"
    allowed_emails = {e.lower() for e in _EMAIL.findall(request)} | {(plan.recipient_email or "").lower()}
    extra = [e for e in _EMAIL.findall(body) if e.lower() not in allowed_emails]
    if extra:
        return f"it mentions an address you did not give ({extra[0]})"
    return None
