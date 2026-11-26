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


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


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

    def edit(self, memory_id: int, content: str) -> Memory:
        self.get(memory_id)
        content = " ".join(validate_text(content, "Memory", max_len=MAX_MEMORY_LEN).split())
        # The user wrote the new text: it is now their explicit, confirmed statement.
        self.repo.update(memory_id, content=content, source_type=SourceType.USER_EXPLICIT,
                         status="confirmed", confidence=1.0)
        return self.get(memory_id)

    def move(self, memory_id: int, category: MemoryCategory) -> Memory:
        memory = self.get(memory_id)
        fields = {"category": category}
        if category is MemoryCategory.TEMPORARY_CONTEXT and memory.expires_at is None:
            fields["expires_at"] = (self._clock() + DEFAULT_TEMPORARY).isoformat(timespec="seconds")
        elif category is not MemoryCategory.TEMPORARY_CONTEXT:
            fields["expires_at"] = None
        self.repo.update(memory_id, **fields)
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
