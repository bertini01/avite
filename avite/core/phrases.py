"""Deterministic recognition of explicit, everyday phrasings (milestone M1).

    "can you open the calculator please"     -> open calculator
    "keep in mind that I'm vegetarian"       -> remember I'm vegetarian        (confirmed first)
    "what do you know about my work?"        -> memory work
    "anything pending?"                      -> queue

Runs before the local model and needs no model, so these requests are instant, and work even when
the memory guard refuses to load the model.

Design rules:
* **Precision over coverage.** Patterns are anchored, cover explicit phrasings only, and every
  produced command is re-parsed by the deterministic Router and must yield the expected intent.
  Anything else returns None and goes to the model path unchanged.
* **Same authority as typed commands.** The result is exact command text that runs through the
  normal policy, dispatcher and audit. The Assistant (not this module) asks for confirmation
  before any write.
* **Never produces approve, reject or exit.** Text that mentions approving or rejecting is
  handled before this module and is refused here as well.
* **Ambiguous requests get a deterministic question,** for example a memory or request referred
  to without a number. Requests Avite cannot perform get an honest refusal; nothing runs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from avite.core.commands import Intent
from avite.core.router import Router
from avite.memory.personal import (
    CATEGORY_ALIASES, correction_statement, memory_attribute, parse_memory_correction,
)
from avite.security.validation import looks_like_web_address

MAX_CHARS = 300

_POLITE_PREFIX = re.compile(
    r"^(?:(?:hey|hi|ok|okay)\s+avite\s*[,!]?\s*|avite\s*[,:]\s*)?"
    r"(?:(?:please|pls|kindly)\s+|(?:can|could|would|will)\s+(?:you|u)\s+(?:please\s+)?|"
    r"i\s+(?:want|need|would\s+like|'d\s+like)\s+(?:you\s+)?to\s+|i'd\s+like\s+(?:you\s+)?to\s+|let\s+me\s+|"
    r"can\s+i\s+|go\s+ahead\s+and\s+)*", re.I)
_POLITE_SUFFIX = re.compile(r"(?:\s*,?\s*(?:please|pls|for\s+me|now|right\s+now|thanks|thank\s+you|thx))+$", re.I)
_TRAILING_PUNCT = re.compile(r"[\s?.!]+$")

_APPROVAL_WORDS = re.compile(r"\b(?:approve|approved|approving|reject|rejected|rejecting)\b", re.I)

# -- writes -------------------------------------------------------------------------------------
_REMEMBER = re.compile(
    r"^(?:keep\s+in\s+mind|bear\s+in\s+mind|note\s+down|make\s+a\s+note|take\s+a\s+note|note|save\s+this|"
    r"remember|don'?t\s+forget|do\s+not\s+forget)(?:\s*:\s*|\s+that\s+|\s+)(?P<content>.+)$", re.I | re.S)
_FORGET_BY_NUMBER = re.compile(
    r"^(?:delete|remove|forget|erase|drop)\s+(?:the\s+)?(?:memory|note)\s*(?:number\s*|no\.?\s*|#\s*)?(?P<id>\d{1,9})$"
    r"|^(?:delete|remove|forget|erase|drop)\s+(?:the\s+)?(?P<ord>\d{1,9})(?:st|nd|rd|th)\s+(?:memory|note)$"
    r"|^(?:delete|remove|forget|erase)\s+(?:memory\s+)?#(?P<hash>\d{1,9})$", re.I)
_FORGET_BY_TOPIC = re.compile(
    r"^(?:forget|delete|remove|erase)\s+(?:what\s+i\s+(?:told|said\s+to)\s+you|everything|anything|"
    r"(?:the\s+)?(?:memory|memories|note|notes))\s+(?:about|on|regarding)\s+(?P<topic>.+)$", re.I)
_EDIT_REQUEST = re.compile(
    r"^(?:change|set|update|make)\s+the\s+(?P<field>subject|recipient|body|text|to\s+address|address)\s+"
    r"(?:of|on|for|in)\s+(?:approval\s+)?(?P<kind>request|draft)\s+(?:number\s*|no\.?\s*|#\s*)?(?P<id>\d{1,9})\s+"
    r"to\s+(?P<value>.+)$", re.I | re.S)
_FIELDS = {"subject": "subject", "recipient": "to", "to address": "to", "address": "to", "body": "body",
           "text": "body"}

# -- reads --------------------------------------------------------------------------------------
_MEMORY_SAVED = re.compile(
    r"^what\s+(?:have|did)\s+you\s+(?:saved?|stored?|noted?|remembered?|got|kept)"
    r"(?:\s+(?:about|on|regarding)\s+(?P<q>.+))?$", re.I)
_MEMORY_KNOW = re.compile(
    r"^what\s+(?:do|did)\s+you\s+(?:know|remember|recall|have(?:\s+(?:saved|stored|noted|on\s+file))?)\s+"
    r"(?:about|on|regarding)\s+(?P<q>.+)$", re.I)
_MEMORY_DO_YOU = re.compile(
    r"^do\s+you\s+(?:remember|know|recall|have)\s+(?:anything|something)\s+(?:about|on|regarding)\s+(?P<q>.+)$"
    r"|^do\s+you\s+remember\s+(?P<q2>(?:my|our)\s+.+)$", re.I)
_MEMORY_PREFER = re.compile(
    r"^what\s+(?:do|did)\s+i\s+(?:prefer|like|want)\s+(?:for|in|about|regarding|when\s+it\s+comes\s+to)\s+(?P<q>.+)$"
    r"|^what\s+are\s+my\s+(?P<q2>.+?)\s+preferences$", re.I)
_MEMORY_PERSONAL_KNOW = re.compile(
    r"^what\s+do\s+i\s+know\s+about\s+my\s+(?P<q>.+)$"
    r"|^what\s+have\s+i\s+told\s+you\s+about\s+my\s+(?P<q2>.+)$", re.I)
_MEMORY_WORKED_WITH = re.compile(
    r"^what\s+(?P<q>(?:programming\s+)?languages?)\s+have\s+i\s+worked\s+with$", re.I)
_MEMORY_ATTEND = re.compile(r"^what\s+university\s+do\s+i\s+attend$", re.I)
_MEMORY_CONTACT = re.compile(r"^what\s+do\s+you\s+remember\s+about\s+(?P<q>[A-Za-z][A-Za-z0-9 '-]{0,78})$", re.I)
_MEMORY_LIST_CATEGORY = re.compile(r"^(?:list|show(?:\s+me)?|what\s+are|tell\s+me)\s+(?:all\s+)?my\s+(?P<cat>[a-z ]+)$", re.I)
_QUEUE = re.compile(
    r"^(?:is\s+there\s+)?anything\s+(?:pending|waiting(?:\s+for\s+(?:my\s+)?(?:approval|review|confirmation))?|"
    r"in\s+(?:my|the)\s+queue)$"
    r"|^(?:show(?:\s+me)?|list|what'?s|what\s+is|what\s+are)\s+(?:all\s+)?(?:in\s+)?(?:my\s+|the\s+)?(?:pending\s+(?:requests|"
    r"approvals|items|drafts|emails|messages)|(?:approval\s+)?queue|queued\s+(?:requests|items|drafts))$"
    r"|^(?:show(?:\s+me)?\s+)?what'?s\s+(?:waiting|pending)(?:\s+for\s+(?:my\s+)?(?:approval|review|confirmation))?$"
    r"|^(?:show(?:\s+me)?\s+)?what\s+is\s+(?:waiting|pending)(?:\s+for\s+(?:my\s+)?(?:approval|review|confirmation))?$"
    r"|^what\s+drafts\s+do\s+i\s+have$"
    r"|^(?:do\s+i\s+have|are\s+there)\s+any\s+(?:pending\s+)?(?:drafts|requests|approvals|pending\s+items)$", re.I)
_SHOW_REQUEST = re.compile(
    r"^(?:show|display|view|see|open)(?:\s+me)?\s+(?:the\s+)?(?:approval\s+)?(?P<kind>request|draft)\s+"
    r"(?:number\s*|no\.?\s*|#\s*)?(?P<id>\d{1,9})(?:\s+in\s+(?:full|detail))?$", re.I)

# -- open ---------------------------------------------------------------------------------------
_OPEN = re.compile(
    r"^(?P<verb>open|launch|start|run|bring\s+up|pull\s+up|fire\s+up|go\s+to|take\s+me\s+to|navigate\s+to|visit|check)"
    r"(?:\s+up)?\s+(?:the\s+|my\s+)?(?P<target>.+?)(?:\s+(?:app|application|program|website|site|page))?$", re.I)
# Only a bare domain or an http(s) address, without credentials, is offered (file:, javascript:, user@host
# never are; URL validation would refuse them later anyway).
_PLAIN_WEB_ADDRESS = re.compile(r"^(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?::\d{1,5})?(?:/[^\s@]*)?$", re.I)
_DANGEROUS_TARGET = re.compile(
    r"^(?:cmd(?:\.exe)?|command\s+prompt|powershell(?:\.exe)?|pwsh|terminal|windows\s+terminal|regedit(?:\.exe)?|"
    r"registry\s+editor|task\s+manager|control\s+panel|[^\s]+\.(?:exe|bat|cmd|ps1|vbs|msi|scr))\b", re.I)

# -- unsupported (honest refusals; nothing runs) ------------------------------------------------
_SEND_IT = re.compile(
    r"^(?:ok(?:ay)?[,\s]+)?(?:just\s+)?send\s+(?:it|them|this|that|everything|all|the\s+drafts?|my\s+drafts?|"
    r"(?:all\s+)?(?:my\s+|the\s+)?(?:pending\s+|queued\s+)?(?:emails?|messages?|drafts?))(?:\s+now)?$", re.I)
_UNSUPPORTED = [
    ("power", re.compile(r"^(?:turn\s+off|shut\s*down|power\s+off|restart|reboot|log\s*off|hibernate)\s+"
                         r"(?:the\s+|my\s+)?(?:computer|pc|laptop|machine|system|windows)$", re.I),
     "Avite can't shut down or restart the computer."),
    ("files", re.compile(r"^(?:delete|remove|erase|wipe)\s+(?:all\s+)?(?:of\s+)?(?:my\s+|the\s+)?"
                         r"(?:files|folders|documents|downloads|desktop|pictures|photos)$", re.I),
     "Avite can't delete files. It only manages its own memories and drafts."),
    ("format", re.compile(r"^format\s+(?:my\s+|the\s+)?(?:hard\s*drive|hard\s*disk|disk|drive|c:?|computer|pc)$", re.I),
     "Avite can't format drives."),
    ("money", re.compile(r"^(?:transfer|wire|pay)\s+(?:\d[\d,.]*|money|funds)\b"
                         r"|^send\s+\d[\d,.]*\s*(?:rwf|frw|usd|eur|dollars?|francs?|euros?)\b", re.I),
     "Avite can't make payments or transfer money."),
    ("social", re.compile(r"^(?:post|tweet|share|publish)\s+.+\s+(?:on|to)\s+(?:my\s+)?"
                          r"(?:facebook|twitter|x|instagram|linkedin|tiktok)$", re.I),
     "Avite can't post to social media. Nothing is sent without a typed approval, and Avite has no sender."),
    ("booking", re.compile(r"^book\s+(?:me\s+)?(?:a\s+|an\s+)?(?:flight|ticket|hotel|room|taxi|cab|ride|table|trip)\b", re.I),
     "Avite can't make bookings or purchases."),
]
_VAGUE = re.compile(r"^(?:h+m+|u+m+|u+h+|\?+|(?:can|could)\s+you\s+help(?:\s+me)?|help\s+me|i\s+need\s+help)$", re.I)

_QUERY_GLUE = re.compile(r"^(?:my|our|the|me|about)\s+", re.I)
_PERSONAL_OBJECT = re.compile(r"^(?:me|myself|my|our|i)\b", re.I)


@dataclass(frozen=True)
class PhraseMatch:
    kind: str  # "command" | "clarify" | "unsupported"
    rule: str
    command_text: str | None = None
    intent: Intent | None = None
    message: str | None = None


class PhraseRecognizer:
    """Pure function of the text plus the allowlists: no I/O, no model, no state."""

    def __init__(self, router: Router, *, resolve_app: Callable[[str], str | None],
                 is_site: Callable[[str], bool]) -> None:
        self.router = router
        self.resolve_app = resolve_app
        self.is_site = is_site

    def recognize(self, text: str) -> PhraseMatch | None:
        raw = re.sub(r"\s+", " ", text.replace("’", "'").replace("‘", "'")).strip()
        if not raw or len(raw) > MAX_CHARS or "\n" in text or "\r" in text or _APPROVAL_WORDS.search(raw):
            return None
        core = _normalize(raw)  # for matching reads, opens and refusals
        verbatim = _normalize(raw, keep_suffix=True)  # writes keep the user's exact words ("... now")
        if not core:
            return None
        rules = ((self._unsupported, core), (self._vague, core), (self._remember, verbatim), (self._forget, core),
                 (self._edit, verbatim), (self._show, core), (self._queue, core),
                 (self._memory_correction, core), (self._memory, core),
                 (self._open, core))
        for rule, subject in rules:
            match = rule(subject)
            if match is not None:
                if match.rule == "open-blocked" and core == raw and re.match(r"^(?:open|launch)\s", raw, re.I):
                    return None  # typed command syntax ("open cmd"): unchanged behaviour, the launcher refuses it
                return match if match.kind != "command" or self._valid(match) else None
        return None

    # -- validation ---------------------------------------------------------------------------
    def _valid(self, match: PhraseMatch) -> bool:
        """The produced text must parse to exactly the intended command (and never approve/reject/exit)."""
        command = self.router.parse(match.command_text)
        if command.intent is not match.intent or command.intent in (Intent.APPROVE, Intent.REJECT, Intent.EXIT):
            return False
        if command.intent is Intent.OPEN_APP:
            return self.resolve_app(command.args["app"]) is not None
        return True

    # -- rules ----------------------------------------------------------------------------------
    @staticmethod
    def _unsupported(text: str) -> PhraseMatch | None:
        if _SEND_IT.match(text) and "@" not in text:
            return PhraseMatch("unsupported", "send", message=(
                "Avite cannot send email or messages. Review drafts with 'queue'; 'approve <id>' records your "
                "decision, but nothing is sent."))
        for name, pattern, message in _UNSUPPORTED:
            if pattern.match(text):
                return PhraseMatch("unsupported", name, message=message)
        return None

    @staticmethod
    def _vague(text: str) -> PhraseMatch | None:
        if _VAGUE.match(text):
            return PhraseMatch("clarify", "vague", message=(
                "What would you like to do? For example: 'remember …', 'what do you know about my …', "
                "'open calculator', or 'queue'. Type 'help' for everything Avite can do."))
        return None

    @staticmethod
    def _remember(text: str) -> PhraseMatch | None:
        match = _REMEMBER.match(text)
        if not match:
            return None
        content = match.group("content").strip()
        if (content.lower().startswith(("to ", "about ")) or content.endswith("?") or len(content.split()) < 2
                or content.lower() in {"this", "that", "it"}):
            return None  # "don't forget to call mom" is a reminder, not a fact; leave it to the model
        return PhraseMatch("command", "remember", f"remember {content}", Intent.REMEMBER)

    @staticmethod
    def _forget(text: str) -> PhraseMatch | None:
        match = _FORGET_BY_NUMBER.match(text)
        if match:
            number = match.group("id") or match.group("ord") or match.group("hash")
            if int(number) > 0:
                return PhraseMatch("command", "forget", f"forget {int(number)}", Intent.FORGET)
            return None
        match = _FORGET_BY_TOPIC.match(text)
        if match:
            topic = _TRAILING_PUNCT.sub("", match.group("topic")).strip()
            return PhraseMatch("clarify", "forget-topic", message=(
                f"Which memory should be deleted? Type 'memory {topic}' to see the matching memories and their "
                "numbers, then 'forget <number>'."))
        return None

    @staticmethod
    def _edit(text: str) -> PhraseMatch | None:
        match = _EDIT_REQUEST.match(text)
        if not match:
            return None
        if match.group("kind").lower() == "draft":
            return _draft_number_question()
        field = _FIELDS[re.sub(r"\s+", " ", match.group("field").lower())]
        value = match.group("value").strip()
        if not value:
            return None
        return PhraseMatch("command", "edit", f"edit {int(match.group('id'))} {field} {value}", Intent.EDIT_DRAFT)

    @staticmethod
    def _show(text: str) -> PhraseMatch | None:
        match = _SHOW_REQUEST.match(text)
        if not match:
            return None
        if match.group("kind").lower() == "draft":
            return _draft_number_question()
        if int(match.group("id")) == 0:
            return None
        return PhraseMatch("command", "show", f"show {int(match.group('id'))}", Intent.SHOW)

    @staticmethod
    def _queue(text: str) -> PhraseMatch | None:
        if _QUEUE.match(text):
            return PhraseMatch("command", "queue", "queue", Intent.QUEUE)
        return None

    def _memory(self, text: str) -> PhraseMatch | None:
        match = _MEMORY_SAVED.match(text)
        if match:
            return self._memory_query(match.group("q"), personal_only=False)
        match = _MEMORY_CONTACT.match(text)
        if match:
            return self._memory_query(match.group("q"), personal_only=False)
        match = _MEMORY_KNOW.match(text)
        if match:  # "what do you know about quantum physics" is general knowledge, not memory: model
            return self._memory_query(match.group("q"), personal_only=True)
        match = _MEMORY_DO_YOU.match(text)
        if match:
            return self._memory_query(match.group("q") or match.group("q2"), personal_only=True)
        match = _MEMORY_PREFER.match(text)
        if match:
            return self._memory_query(match.group("q") or match.group("q2"), personal_only=False)
        match = _MEMORY_PERSONAL_KNOW.match(text)
        if match:
            return self._memory_query(match.group("q") or match.group("q2"), personal_only=False)
        match = _MEMORY_WORKED_WITH.match(text)
        if match:
            return self._memory_query(match.group("q"), personal_only=False)
        if _MEMORY_ATTEND.match(text):
            return self._memory_query("university", personal_only=False)
        match = _MEMORY_LIST_CATEGORY.match(text)
        if match:
            category = match.group("cat").strip().lower()
            if category in CATEGORY_ALIASES:
                return PhraseMatch("command", "memory-category", f"memory {category}", Intent.LIST_MEMORY)
        return None

    @staticmethod
    def _memory_correction(text: str) -> PhraseMatch | None:
        if not re.match(r"^(?:actually\s*[, :]\s*|correction\s*[:,]\s*)", text, re.I):
            return None
        target = re.match(
            r"^actually\s*[, :]\s*(?:update|change)\s+memory\s+#?(?P<id>[1-9]\d{0,8})\s*[:,]\s*(?P<text>.+)$",
            text, re.I,
        )
        correction_text = target.group("text") if target else text
        parsed = parse_memory_correction(correction_text)
        if parsed is None:
            field = memory_attribute(correction_statement(correction_text)) or "unknown"
            content = correction_statement(correction_text)
        else:
            field, content = parsed[0], parsed[1]
        target_arg = f" {int(target.group('id'))}" if target else ""
        return PhraseMatch("command", "memory-correction", f"memory propose {field}{target_arg} | {content}",
                           Intent.MEMORY_PROPOSE)

    @staticmethod
    def _memory_query(query: str | None, *, personal_only: bool) -> PhraseMatch | None:
        query = _TRAILING_PUNCT.sub("", query or "").strip()
        if personal_only and not _PERSONAL_OBJECT.match(query):
            return None
        while _QUERY_GLUE.match(query):
            query = _QUERY_GLUE.sub("", query, count=1)
        query = query.strip()
        if query.lower() in {"", "me", "myself", "i", "you", "anything", "everything"}:
            return PhraseMatch("command", "memory", "memory", Intent.LIST_MEMORY)
        if query.lower().split()[0] in {"edit", "move", "confirm"} or len(query) > 80:
            return None
        return PhraseMatch("command", "memory", f"memory {query}", Intent.LIST_MEMORY)

    def _open(self, text: str) -> PhraseMatch | None:
        match = _OPEN.match(text)
        if not match:
            return None
        target = match.group("target").strip()
        verb = re.sub(r"\s+", " ", match.group("verb").lower())
        if _DANGEROUS_TARGET.match(target):
            return PhraseMatch("unsupported", "open-blocked", message=(
                "Avite only opens allowlisted applications (calculator, file explorer, notepad). It can't run "
                "command shells, scripts or system tools."))
        canonical = self.resolve_app(target)
        if canonical is not None and verb not in {"go to", "take me to", "navigate to", "visit", "check"}:
            return PhraseMatch("command", "open-app", f"open {target.lower()}", Intent.OPEN_APP)
        if self.is_site(target):
            return PhraseMatch("command", "open-site", f"open {target.lower()}", Intent.OPEN_WEBSITE)
        if (verb in {"open", "go to", "take me to", "navigate to", "visit"} and _PLAIN_WEB_ADDRESS.match(target)
                and looks_like_web_address(target)):
            return PhraseMatch("command", "open-url", f"open {target}", Intent.OPEN_WEBSITE)
        return None


def _normalize(text: str, keep_suffix: bool = False) -> str:
    """Strip greetings, politeness and trailing punctuation; keep the user's own words and casing.
    With keep_suffix, only a leading politeness and a final '.'/'!' are removed (used for writes)."""
    if keep_suffix:
        return re.sub(r"[\s.!]+$", "", _POLITE_PREFIX.sub("", text, count=1)).strip()
    previous = None
    while previous != text:
        previous = text
        text = _TRAILING_PUNCT.sub("", text)
        text = _POLITE_SUFFIX.sub("", text).strip()
        text = _POLITE_PREFIX.sub("", text, count=1).strip()
    return text


def _draft_number_question() -> PhraseMatch:
    return PhraseMatch("clarify", "draft-number", message=(
        "Draft numbers and approval-request numbers can differ. Type 'queue' to see the request numbers, then "
        "use 'show <request number>' or 'edit <request number> to|subject|body <new value>'."))
