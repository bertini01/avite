"""Personal memory: categorised facts and preferences with provenance.

Rules:
* Every memory records where it came from (``source_type``) and how sure we are.
* Only what the user stated (or content the user provided) is *confirmed*.
  AI-suggested or AI-inferred memories are stored as *unconfirmed* and are
  never used as facts (e.g. in prompts) until the user confirms them.
* Categories are assigned by an explainable keyword classifier, never by the
  model; the user can override them.
* Temporary context expires (default 24 h) and is purged.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Protocol, Sequence

from avite.errors import NotFoundError, ValidationError
from avite.memory.models import Memory, MemoryCategory, SourceType
from avite.memory.repositories import MemoryRepository
from avite.security.validation import MAX_MEMORY_LEN, validate_text

CATEGORY_ALIASES: dict[str, MemoryCategory] = {
    "preference": MemoryCategory.PERSONAL_PREFERENCE,
    "preferences": MemoryCategory.PERSONAL_PREFERENCE,
    "personal": MemoryCategory.PERSONAL_PREFERENCE,
    "communication": MemoryCategory.COMMUNICATION_PREFERENCE,
    "communications": MemoryCategory.COMMUNICATION_PREFERENCE,
    "contact": MemoryCategory.CONTACT,
    "contacts": MemoryCategory.CONTACT,
    "project": MemoryCategory.ACTIVE_PROJECT,
    "projects": MemoryCategory.ACTIVE_PROJECT,
    "goal": MemoryCategory.GOAL,
    "goals": MemoryCategory.GOAL,
    "fact": MemoryCategory.IMPORTANT_FACT,
    "facts": MemoryCategory.IMPORTANT_FACT,
    "temporary": MemoryCategory.TEMPORARY_CONTEXT,
    "temp": MemoryCategory.TEMPORARY_CONTEXT,
    "today": MemoryCategory.TEMPORARY_CONTEXT,
}
CATEGORY_ALIASES.update({c.value: c for c in MemoryCategory})

CATEGORY_LABELS = {
    MemoryCategory.PERSONAL_PREFERENCE: "Personal preferences",
    MemoryCategory.COMMUNICATION_PREFERENCE: "Communication preferences",
    MemoryCategory.CONTACT: "Contacts",
    MemoryCategory.ACTIVE_PROJECT: "Active projects",
    MemoryCategory.GOAL: "Goals",
    MemoryCategory.IMPORTANT_FACT: "Important facts",
    MemoryCategory.TEMPORARY_CONTEXT: "Temporary context",
}

SOURCE_LABELS = {
    SourceType.USER_EXPLICIT: "you said",
    SourceType.USER_CONTENT: "from content you provided",
    SourceType.AI_SUGGESTED: "AI-suggested",
    SourceType.AI_INFERRED: "AI-inferred",
}

_COMMUNICATION = re.compile(
    r"\b(e-?mails?|repl(y|ies)|messages?|messaging|texts?|texting|tone|drafts?|writing|wording|formal|informal|"
    r"concise|sign[- ]?off|greetings?|respond|responses?)\b", re.I)
_PREFERENCE = re.compile(r"\b(prefer|prefers|like|likes|love|enjoy|hate|dislike|favou?rite|don'?t like|"
                         r"rather|always|never|want)\b", re.I)
_GOAL = re.compile(r"\b(goal|goals|aim|aiming|aspire|plan to|planning to|hoping to|hope to|want to become|"
                   r"objective|dream)\b", re.I)
_PROJECT = re.compile(r"\b(working on|project|building|developing|my app|my startup|thesis)\b", re.I)

AI_SOURCES = {SourceType.AI_SUGGESTED, SourceType.AI_INFERRED}
DEFAULT_TEMPORARY = timedelta(hours=24)
# Similarity only *informs*; it never blocks a save. Measured with MiniLM on
# 2026-11-26: "birthday on 12 March" vs "13 March" = 0.955 and "concise" vs "long
# detailed" emails = 0.887, higher than a true paraphrase (0.856). A correction
# must never be refused as a "duplicate".
SIMILAR_NOTICE = 0.80


def classify(content: str) -> MemoryCategory:
    """Deterministic, explainable category guess."""
    if _COMMUNICATION.search(content) and _PREFERENCE.search(content):
        return MemoryCategory.COMMUNICATION_PREFERENCE
    if _GOAL.search(content):
        return MemoryCategory.GOAL
    if _PROJECT.search(content):
        return MemoryCategory.ACTIVE_PROJECT
    if _PREFERENCE.search(content):
        return MemoryCategory.PERSONAL_PREFERENCE
    return MemoryCategory.IMPORTANT_FACT


def parse_category(name: str) -> MemoryCategory:
    try:
        return CATEGORY_ALIASES[name.strip().lower()]
    except KeyError:
        raise ValidationError(
            f"Unknown category '{name}'. Use one of: preference, communication, contact, project, goal, fact, temporary."
        ) from None


class SemanticIndex(Protocol):
    method: str

    def rank(self, query: str, memories: Sequence[Memory]) -> list[tuple[Memory, float]]: ...


@dataclass(frozen=True)
class RememberResult:
    memory: Memory
    outcome: str  # "created" | "duplicate" (exact text already stored)
    similar_to: Memory | None = None  # an existing memory that may be the same or contradicted


@dataclass(frozen=True)
class SearchHit:
    memory: Memory
    score: float
    method: str  # "semantic" | "keyword"


@dataclass(frozen=True)
class MemoryAnswer:
    text: str
    memories: tuple[Memory, ...]
    method: str | None
    conflicting: bool = False


@dataclass(frozen=True)
class MemoryUpdateProposal:
    outcome: str  # "conflict" | "duplicate" | "additional" | "unrelated" | "clarify"
    message: str
    memory: Memory | None = None
    new_content: str | None = None
    fingerprint: str | None = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


_ATTRIBUTE_PATTERNS = (
    ("email_language", re.compile(r"\b(?:preferred\s+)?(?:e-?mail\s+language|language\s+for\s+(?:my\s+)?e-?mails?)\b", re.I)),
    ("email_tone", re.compile(r"\b(?:preferred\s+)?(?:e-?mail\s+tone|tone\s+for\s+(?:my\s+)?e-?mails?)\b", re.I)),
    ("programming_language", re.compile(r"\b(?:preferred\s+)?programming\s+language\b", re.I)),
    ("university", re.compile(r"\b(?:university|college)\b", re.I)),
    ("employer", re.compile(r"\b(?:work\s+(?:at|for)|employer|company)\b", re.I)),
    ("location", re.compile(r"\b(?:live\s+(?:in|at)|moved\s+to|city|location)\b", re.I)),
)
MEMORY_ATTRIBUTES = frozenset(name for name, _pattern in _ATTRIBUTE_PATTERNS)

_VALUE_PATTERNS = {
    "email_language": re.compile(
        r"(?:e-?mail\s+language|language\s+for\s+(?:my\s+)?e-?mails?)\s+(?:is|are|is now|has changed to)\s+(.+)$", re.I),
    "email_tone": re.compile(
        r"(?:e-?mail\s+tone|tone\s+for\s+(?:my\s+)?e-?mails?)\s+(?:is|are|is now|has changed to)\s+(.+)$", re.I),
    "programming_language": re.compile(
        r"programming\s+language\s+(?:is|is now|has changed to)\s+(.+)$", re.I),
    "university": re.compile(
        r"(?:university|college)\s+(?:is|is now|has changed to)\s+(.+)$", re.I),
    "employer": re.compile(
        r"(?:work\s+(?:at|for)|employer\s+is|company\s+is)\s+(.+)$", re.I),
    "location": re.compile(
        r"(?:live\s+(?:in|at)|moved\s+to|city\s+is|location\s+is)\s+(.+)$", re.I),
}
_DOMAIN_PATTERNS = (
    ("communication", re.compile(r"\b(?:email|message|reply|tone|writing)\b", re.I)),
    ("education", re.compile(r"\b(?:study|studying|learn|learning|university|college|degree|student)\b", re.I)),
    ("work", re.compile(r"\b(?:work|job|employer|company|career)\b", re.I)),
    ("projects", re.compile(r"\b(?:project|building|developing|thesis)\b", re.I)),
    ("location", re.compile(r"\b(?:live|moved|city|location)\b", re.I)),
    ("skills", re.compile(r"\b(?:skill|know|proficient|experienced|programming|language)\b", re.I)),
    ("preferences", re.compile(r"\b(?:prefer|preference|like|dislike|favorite|favourite)\b", re.I)),
)

_ANSWER_STOP_WORDS = {
    "about", "anything", "do", "for", "have", "i", "know", "me", "my", "of", "on", "our",
    "remember", "the", "what", "you",
}
_ANSWER_SYNONYMS = {
    "skills": {"skill", "skills", "know", "proficient", "experienced", "experience", "worked", "programming"},
    "languages": {"language", "languages", "speak", "programming"},
    "work": {"work", "worked", "job", "employer", "company", "career"},
    "projects": {"project", "projects", "building", "developing", "thesis"},
    "university": {"university", "college", "degree", "school"},
    "email": {"email", "emails", "mail", "draft", "tone"},
}


def memory_fingerprint(memory: Memory) -> str:
    state = {
        "id": memory.id, "content": memory.content, "created_at": memory.created_at,
        "category": memory.category.value, "source_type": memory.source_type.value,
        "confidence": memory.confidence, "status": memory.status, "source_ref": memory.source_ref,
        "updated_at": memory.updated_at, "expires_at": memory.expires_at, "contact_id": memory.contact_id,
    }
    encoded = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def memory_attribute(content: str) -> str | None:
    for name, pattern in _ATTRIBUTE_PATTERNS:
        if pattern.search(content):
            return name
    return None


def memory_attribute_value(content: str, attribute: str) -> str | None:
    pattern = _VALUE_PATTERNS.get(attribute)
    match = pattern.search(content) if pattern else None
    if not match:
        return None
    value = re.sub(r"[.!?]+$", "", match.group(1).strip()).casefold()
    if attribute == "employer" and re.search(r"\b(?:no longer|do not|don't|not)\b.*\bwork\b", content, re.I):
        return "not-current:" + value
    return value


def memory_domain(content: str) -> str | None:
    for domain, pattern in _DOMAIN_PATTERNS:
        if pattern.search(content):
            return domain
    return None


def correction_statement(text: str) -> str:
    return re.sub(r"^(?:actually\s*[, :]\s*|correction\s*[:,]\s*)", "", text.strip(), flags=re.I)


def parse_memory_correction(text: str) -> tuple[str, str, str] | None:
    """Return (attribute, canonical new statement, value) for supported explicit corrections."""
    statement = correction_statement(text)
    attribute = memory_attribute(statement)
    if attribute is None:
        return None
    value = memory_attribute_value(statement, attribute)
    if not value:
        return None
    if value in {"another city", "somewhere else", "a different place", "new university", "a new university"}:
        return None
    content = re.sub(r"[.!?]+$", "", " ".join(statement.split())).strip()
    return attribute, content, value


class PersonalMemory:
    def __init__(self, repo: MemoryRepository, *, clock: Callable[[], datetime] = _utc_now,
                 semantic: SemanticIndex | None = None) -> None:
        self.repo = repo
        self._clock = clock
        self.semantic = semantic

    def _now(self) -> str:
        return self._clock().isoformat(timespec="seconds")

    # -- writing ---------------------------------------------------------------------
    def remember(
        self,
        content: str,
        *,
        category: MemoryCategory | None = None,
        source_type: SourceType = SourceType.USER_EXPLICIT,
        confidence: float = 1.0,
        contact_id: int | None = None,
        temporary: timedelta | None = None,
        source_ref: str | None = None,
    ) -> RememberResult:
        content = " ".join(validate_text(content, "Memory", max_len=MAX_MEMORY_LEN).split())
        if not 0.0 <= confidence <= 1.0:
            raise ValidationError("Confidence must be between 0 and 1.")
        existing = self.repo.find_exact(content, contact_id)
        if existing is not None:
            return RememberResult(existing, "duplicate")
        similar = self._most_similar(content, contact_id)

        category = category or classify(content)
        if temporary is None and category is MemoryCategory.TEMPORARY_CONTEXT:
            temporary = DEFAULT_TEMPORARY
        if temporary is not None:
            category = MemoryCategory.TEMPORARY_CONTEXT
        expires = (self._clock() + temporary).isoformat(timespec="seconds") if temporary else None
        unconfirmed = source_type in AI_SOURCES
        memory = self.repo.add(
            content, category=category, source_type=source_type,
            confidence=min(confidence, 0.9) if unconfirmed else confidence,
            status="unconfirmed" if unconfirmed else "confirmed",
            source_ref=source_ref, expires_at=expires, contact_id=contact_id,
        )
        return RememberResult(memory, "created", similar_to=similar)

    def suggest(self, content: str, *, category: MemoryCategory | None = None, confidence: float = 0.6,
                inferred: bool = False, contact_id: int | None = None, source_ref: str | None = None) -> RememberResult:
        """Store an AI suggestion/inference as *unconfirmed*."""
        return self.remember(content, category=category, confidence=confidence, contact_id=contact_id,
                             source_type=SourceType.AI_INFERRED if inferred else SourceType.AI_SUGGESTED,
                             source_ref=source_ref)

    def edit(self, memory_id: int, content: str, *, expected_fingerprint: str | None = None) -> Memory:
        current = self.get(memory_id)
        if expected_fingerprint is not None and memory_fingerprint(current) != expected_fingerprint:
            raise ValidationError("This memory changed after the update was proposed. Nothing was changed; review it again.")
        content = " ".join(validate_text(content, "Memory", max_len=MAX_MEMORY_LEN).split())
        # The user wrote the new text: it is now their explicit, confirmed statement.
        source_ref = "user:correction" if expected_fingerprint is not None else current.source_ref
        if not self.repo.update(
            memory_id, expected=current, content=content, source_type=SourceType.USER_EXPLICIT,
            status="confirmed", confidence=1.0, source_ref=source_ref,
        ):
            raise ValidationError("This memory changed after the update was proposed. Nothing was changed; review it again.")
        return self.get(memory_id)

    def move(self, memory_id: int, category: MemoryCategory) -> Memory:
        memory = self.get(memory_id)
        if category is MemoryCategory.TEMPORARY_CONTEXT and memory.expires_at is None:
            expires_at = (self._clock() + DEFAULT_TEMPORARY).isoformat(timespec="seconds")
            self.repo.update(memory_id, category=category, expires_at=expires_at)
        elif category is not MemoryCategory.TEMPORARY_CONTEXT:
            self.repo.update(memory_id, category=category, expires_at=None)
        else:
            self.repo.update(memory_id, category=category)
        return self.get(memory_id)

    def confirm(self, memory_id: int) -> Memory:
        memory = self.get(memory_id)
        if memory.confirmed:
            return memory
        # Provenance is preserved (still AI-suggested), but the user vouched for it.
        self.repo.update(memory_id, status="confirmed", confidence=1.0)
        return self.get(memory_id)

    def forget(self, memory_id: int) -> None:
        if not self.repo.delete(memory_id):
            raise NotFoundError(f"Memory #{memory_id} does not exist.")

    def purge_expired(self) -> int:
        return self.repo.purge_expired(self._now())

    # -- reading ---------------------------------------------------------------------
    def get(self, memory_id: int) -> Memory:
        memory = self.repo.get(memory_id)
        if memory is None:
            raise NotFoundError(f"Memory #{memory_id} does not exist.")
        return memory

    def recall(self, query: str | None = None, *, category: MemoryCategory | None = None) -> list[Memory]:
        """General (non-contact) memories, unexpired, keyword-filtered. Contact
        notes are shown with their contact (``contact <name>``)."""
        return self.repo.list(query=query.strip() if query else None, category=category, now=self._now(),
                              contact_id=None, any_contact=False)

    def search(self, query: str, *, contact_id: int | None = None, limit: int = 10,
               confirmed_only: bool = False) -> list[SearchHit]:
        """Semantic search when available, otherwise keyword search. Scoped: with
        ``contact_id`` only that contact's memories; without, only general ones."""
        candidates = self.repo.list(contact_id=contact_id, any_contact=False, now=self._now(),
                                    include_unconfirmed=not confirmed_only)
        if self.semantic is not None and candidates:
            try:
                ranked = self.semantic.rank(query, candidates)
                return [SearchHit(m, s, self.semantic.method) for m, s in ranked[:limit] if s >= 0.25]
            except Exception:  # model unavailable: degrade to keyword search, never fail the request
                pass
        words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
        scored = []
        for m in candidates:
            text = m.content.lower()
            hits = sum(1 for w in words if w in text)
            if hits:
                scored.append(SearchHit(m, hits / len(words), "keyword"))
        return sorted(scored, key=lambda h: -h.score)[:limit]

    def answer(self, query: str) -> MemoryAnswer:
        """Answer from relevant confirmed, unexpired memories, preserving record provenance."""
        raw_words = {word for word in re.findall(r"\w+", query.lower())
                     if word not in _ANSWER_STOP_WORDS and any(char.isalpha() for char in word)}
        query_words = {word for word in raw_words if len(word) > 2}
        expanded_words = set(query_words)
        for key, synonyms in _ANSWER_SYNONYMS.items():
            if key in raw_words or any(synonym in raw_words for synonym in synonyms):
                expanded_words.update(synonyms)
        if not query_words:
            return MemoryAnswer("No matching memories.", (), None)
        hits = self.search(query, limit=30, confirmed_only=True)
        by_id = {hit.memory.id: hit for hit in hits}
        contact_names: dict[int, str] = {}
        for memory, name in self.repo.named_contact_memories(query, self._now()):
            by_id[memory.id] = SearchHit(memory, 1.0, "keyword")
            contact_names[memory.id] = name
        for memory in self.repo.list(
            any_contact=False, include_unconfirmed=False, now=self._now()
        ):
            content_words = set(re.findall(r"\w+", memory.content.lower()))
            matches = expanded_words & content_words
            if matches and memory.id not in by_id:
                by_id[memory.id] = SearchHit(memory, len(matches) / max(1, len(expanded_words)), "keyword")
        relevant = []
        for hit in by_id.values():
            content_words = set(re.findall(r"\w+", hit.memory.content.lower()))
            keyword_match = bool(expanded_words & content_words)
            name_words = set(re.findall(r"\w+", contact_names.get(hit.memory.id, "").lower()))
            contact_topic_words = query_words - name_words - _ANSWER_STOP_WORDS
            contact_match = hit.memory.id in contact_names and (
                not contact_topic_words or bool(contact_topic_words & content_words)
            )
            if keyword_match or contact_match or (hit.method == "semantic" and hit.score >= 0.55):
                relevant.append(hit)
        relevant.sort(key=lambda hit: (-hit.score, hit.memory.id))
        relevant = relevant[:10]
        if not relevant:
            topic = query.strip() or "that"
            return MemoryAnswer(f"I don't currently have a confirmed, unexpired memory about {topic}.", (), None)

        memories = tuple(hit.memory for hit in relevant)
        fields: dict[str, set[str]] = {}
        for memory in memories:
            attribute = memory_attribute(memory.content)
            value = memory_attribute_value(memory.content, attribute) if attribute else None
            if attribute and value:
                fields.setdefault(attribute, set()).add(value)
        conflicting = any(len(values) > 1 for values in fields.values())
        intro = ("I have conflicting saved information; I won't choose between these records:"
                 if conflicting else "Based on these confirmed memories:")
        lines = [intro]
        for memory in memories:
            contact = f"{contact_names[memory.id]} - " if memory.id in contact_names else ""
            provenance = SOURCE_LABELS[memory.source_type]
            if memory.source_type in AI_SOURCES:
                provenance += "; confirmed by you"
            lines.append(f"  {contact}#{memory.id}: {memory.content} "
                         f"[{CATEGORY_LABELS[memory.category].lower()}; {provenance}]")
        method = relevant[0].method
        return MemoryAnswer("\n".join(lines), memories, method, conflicting)

    def propose_correction(
        self, text: str, expected_attribute: str | None = None, target_id: int | None = None,
    ) -> MemoryUpdateProposal:
        parsed = parse_memory_correction(text)
        if parsed is None:
            statement = correction_statement(text)
            attribute = memory_attribute(statement)
            if attribute:
                return MemoryUpdateProposal(
                    "clarify",
                    f"I can identify the {attribute.replace('_', ' ')} field, but not its proposed value. "
                    "What should it be? Nothing was changed.",
                )
            domain = memory_domain(statement)
            related = [
                memory for memory in self.repo.list(
                    any_contact=False, include_unconfirmed=False, now=self._now()
                )
                if domain and memory_domain(memory.content) == domain
            ]
            if related:
                return MemoryUpdateProposal(
                    "additional",
                    f"This appears to be additional {domain} information, not a correction to the same known field. "
                    "No memory was changed; use 'remember <text>' to save it separately.",
                )
            return MemoryUpdateProposal(
                "unrelated",
                "I couldn't match this to an existing memory field. It may be unrelated or ambiguous. "
                "Which existing fact should change? Nothing was changed.",
            )
        attribute, content, value = parsed
        if expected_attribute is not None and expected_attribute != attribute:
            return MemoryUpdateProposal(
                "clarify", "The proposed field does not match the statement. Nothing was changed; please clarify."
            )
        candidates = [
            memory for memory in self.repo.list(
                any_contact=False, include_unconfirmed=False, now=self._now()
            )
            if memory_attribute(memory.content) == attribute
        ]
        if target_id is not None:
            candidates = [memory for memory in candidates if memory.id == target_id]
            if not candidates:
                return MemoryUpdateProposal(
                    "clarify",
                    f"Memory #{target_id} is not a confirmed, unexpired memory of this field. "
                    "Nothing was changed; review the current memories.",
                )
        if len(candidates) > 1:
            lines = [f"I found multiple confirmed memories about {attribute.replace('_', ' ')}; "
                     "which one should change? Nothing was changed. To select one, say "
                     "'Actually, update memory #<id>: <new statement>'."]
            lines.extend(f"  #{memory.id}: {memory.content}" for memory in candidates)
            return MemoryUpdateProposal("clarify", "\n".join(lines))
        if not candidates:
            domain = memory_domain(content)
            related = [
                memory for memory in self.repo.list(
                    any_contact=False, include_unconfirmed=False, now=self._now()
                )
                if domain and memory_domain(memory.content) == domain
            ]
            if related:
                return MemoryUpdateProposal(
                    "additional",
                    f"This appears to add {domain} information, not contradict an existing {attribute.replace('_', ' ')} "
                    "value. No memory was changed; use 'remember <text>' to save it separately.",
                )
            return MemoryUpdateProposal(
                "unrelated",
                f"I couldn't find an existing confirmed memory about {attribute.replace('_', ' ')}. "
                "This may be additional information; use 'remember <text>' to save it, or clarify which old fact "
                "should change. Nothing was changed.",
            )
        memory = candidates[0]
        old_value = memory_attribute_value(memory.content, attribute)
        if old_value is None:
            return MemoryUpdateProposal(
                "clarify",
                f"I found memory #{memory.id}, but can't safely compare its value. Please identify the exact "
                "memory to change. Nothing was changed.",
            )
        if old_value == value:
            return MemoryUpdateProposal("duplicate", f"Memory #{memory.id} already records that value. Nothing changed.",
                                        memory=memory)
        return MemoryUpdateProposal(
            "conflict",
            f"Replace memory #{memory.id}:\n  Old: {memory.content}\n  Proposed: {content}",
            memory=memory, new_content=content, fingerprint=memory_fingerprint(memory),
        )

    def context_for(self, *, contact_id: int | None = None,
                    categories: Sequence[MemoryCategory] | None = None) -> list[Memory]:
        """Confirmed, unexpired memories for use as prompt context. Unconfirmed
        (AI-suggested/inferred) memories are never treated as facts."""
        memories = self.repo.list(contact_id=contact_id, any_contact=False, include_unconfirmed=False,
                                  now=self._now())
        if categories:
            memories = [m for m in memories if m.category in categories]
        return memories

    def _most_similar(self, content: str, contact_id: int | None) -> Memory | None:
        if self.semantic is None:
            return None
        candidates = self.repo.list(contact_id=contact_id, any_contact=False, now=self._now())
        if not candidates:
            return None
        try:
            ranked = self.semantic.rank(content, candidates)
        except Exception:
            return None
        return ranked[0][0] if ranked and ranked[0][1] >= SIMILAR_NOTICE else None


def describe(memory: Memory) -> str:
    """One line with provenance, e.g. '#3 I prefer tea  [you said]'."""
    tags = [SOURCE_LABELS.get(memory.source_type, str(memory.source_type))]
    if not memory.confirmed:
        tags.append("unconfirmed: 'memory confirm %d' to accept" % memory.id)
    elif memory.source_type in AI_SOURCES:
        tags.append("confirmed by you")
    if memory.expires_at:
        tags.append(f"expires {memory.expires_at[:16].replace('T', ' ')} UTC")
    return f"#{memory.id:<4} {memory.content}  [{'; '.join(tags)}]"
