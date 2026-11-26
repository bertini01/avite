"""Categorised memory, provenance, confirmation, expiry and scoping."""

from datetime import datetime, timedelta, timezone

import pytest

from avite.core.commands import Origin
from avite.errors import NotFoundError, ValidationError
from avite.memory.models import MemoryCategory, SourceType
from avite.memory.personal import PersonalMemory, classify
from avite.memory.repositories import ContactRepository, MemoryRepository


def run(app, text, origin=Origin.USER):
    return app.dispatcher.handle(text, origin)


@pytest.mark.parametrize(
    "text, category",
    [
        ("I prefer concise professional email drafts", MemoryCategory.COMMUNICATION_PREFERENCE),
        ("Never use emojis in my work messages", MemoryCategory.COMMUNICATION_PREFERENCE),
        ("I love Rwandan coffee", MemoryCategory.PERSONAL_PREFERENCE),
        ("My goal is to become a staff engineer", MemoryCategory.GOAL),
        ("I'm working on a logistics app called Avite", MemoryCategory.ACTIVE_PROJECT),
        ("My passport expires in 2029", MemoryCategory.IMPORTANT_FACT),
    ],
)
def test_deterministic_classification(text, category):
    assert classify(text) is category


def test_explicit_memory_has_full_provenance(app):
    result = run(app, "remember I prefer concise professional email drafts")
    assert result.ok and "communication preference" in result.message
    m = result.data
    assert (m.category, m.source_type, m.confidence, m.status) == (
        MemoryCategory.COMMUNICATION_PREFERENCE, SourceType.USER_EXPLICIT, 1.0, "confirmed")
    assert m.source_ref == "user:command"


def test_category_override_and_move(app):
    m = run(app, "remember goal: finish the Avite installer by March").data
    assert m.category is MemoryCategory.GOAL
    moved = run(app, f"memory move {m.id} project")
    assert moved.ok and moved.data.category is MemoryCategory.ACTIVE_PROJECT


def test_listing_is_grouped_with_provenance(app):
    run(app, "remember I love Rwandan coffee")
    run(app, "remember goal: become a staff engineer")
    app.memory.suggest("Prefers morning meetings", category=MemoryCategory.PERSONAL_PREFERENCE)
    text = run(app, "memory").message
    assert text.index("Personal preferences:") < text.index("Goals:")
    assert "[you said]" in text
    assert "AI-suggested; unconfirmed" in text
    assert "goal" in run(app, "memory goals").message.lower()


def test_ai_memories_are_unconfirmed_and_excluded_from_context(app):
    s = app.memory.suggest("Prefers short replies", category=MemoryCategory.COMMUNICATION_PREFERENCE, confidence=0.99).memory
    i = app.memory.suggest("Is probably a morning person", inferred=True).memory
    assert (s.status, s.source_type) == ("unconfirmed", SourceType.AI_SUGGESTED)
    assert (i.status, i.source_type) == ("unconfirmed", SourceType.AI_INFERRED)
    assert s.confidence <= 0.9  # an AI guess is never full confidence
    assert app.memory.context_for() == []  # never used as facts
    run(app, f"memory confirm {s.id}")
    confirmed = app.memory.get(s.id)
    assert confirmed.status == "confirmed" and confirmed.source_type is SourceType.AI_SUGGESTED  # provenance kept
    assert [m.id for m in app.memory.context_for()] == [s.id]


def test_model_cannot_confirm_edit_or_move_memories(app):
    s = app.memory.suggest("Likes jazz").memory
    for text in [f"memory confirm {s.id}", f"memory edit {s.id} Loves jazz", f"memory move {s.id} goal", f"forget {s.id}"]:
        assert not run(app, text, Origin.MODEL).ok
    assert app.memory.get(s.id).status == "unconfirmed"


def test_edit_makes_memory_the_users_statement(app):
    s = app.memory.suggest("Likes jazz").memory
    edited = run(app, f"memory edit {s.id} I like jazz and afrobeats").data
    assert (edited.content, edited.source_type, edited.status) == ("I like jazz and afrobeats", SourceType.USER_EXPLICIT, "confirmed")


def test_temporary_memories_expire(app):
    m = run(app, "remember temporarily: I'm in Musanze until Friday").data
    assert m.category is MemoryCategory.TEMPORARY_CONTEXT and m.expires_at
    later = datetime.now(timezone.utc) + timedelta(hours=25)
    app.memory._clock = lambda: later
    assert run(app, "memory").message == "No memories saved yet."  # purged on listing
    with pytest.raises(NotFoundError):
        app.memory.get(m.id)


def test_moving_out_of_temporary_clears_expiry(app):
    m = run(app, "remember temporarily: project deadline is close").data
    assert run(app, f"memory move {m.id} fact").data.expires_at is None


def test_invalid_inputs(app):
    with pytest.raises(ValidationError):
        app.memory.remember("x", confidence=2)
    assert not run(app, "memory move 1 nonsense").ok
    assert not run(app, "memory confirm 99").ok


def test_keyword_search_without_semantic_index(app):
    run(app, "remember My sister's birthday is on 12 March")
    run(app, "remember I prefer concise professional email drafts")
    result = run(app, "memory birthday sister")
    assert "keyword search" in result.message and "12 March" in result.message and "email" not in result.message


def test_contact_memories_stay_out_of_general_listing_and_search(app):
    sam = ContactRepository(app.db).add("Sam", relationship="partner")
    app.memory.remember("Sam is travelling this week", contact_id=sam.id)
    run(app, "remember I have a meeting this week")
    assert "travelling" not in run(app, "memory").message
    assert all(h.memory.contact_id is None for h in app.memory.search("this week"))
    assert [h.memory.content for h in app.memory.search("travelling", contact_id=sam.id)] == ["Sam is travelling this week"]


def test_memories_persist_with_provenance_across_restart(make_app, settings):
    first = make_app()
    first.memory.suggest("Prefers tea over coffee", category=MemoryCategory.PERSONAL_PREFERENCE)
    first.dispatcher.handle("remember goal: learn Kinyarwanda proverbs")
    first.close()
    second = make_app(settings)
    memories = {m.content: m for m in second.memory.recall()}
    assert memories["Prefers tea over coffee"].status == "unconfirmed"
    assert memories["learn Kinyarwanda proverbs"].category is MemoryCategory.GOAL


class FakeSemantic:
    method = "semantic"

    def __init__(self, scores):
        self.scores = scores

    def rank(self, query, memories):
        return sorted(((m, self.scores.get(m.content, 0.0)) for m in memories), key=lambda x: -x[1])


def test_similar_memories_are_flagged_never_blocked(tmp_path):
    """A correction (12 -> 13 March) scored 0.955 with real MiniLM: it must still be saved."""
    from avite.memory.database import Database

    db = Database(tmp_path / "a.db")
    repo = MemoryRepository(db)
    memory = PersonalMemory(repo)
    first = memory.remember("My sister's birthday is on 12 March").memory
    memory.semantic = FakeSemantic({"My sister's birthday is on 12 March": 0.955})
    result = memory.remember("My sister's birthday is on 13 March")
    assert result.outcome == "created" and result.similar_to.id == first.id
    assert len(repo.list()) == 2
    assert memory.remember("My sister's birthday is on 13 March").outcome == "duplicate"  # exact text only
    db.close()


def test_similar_notice_in_cli(app):
    app.dispatcher.handle("remember My sister's birthday is on 12 March")
    app.memory.semantic = FakeSemantic({"My sister's birthday is on 12 March": 0.955})
    result = app.dispatcher.handle("remember My sister's birthday is on 13 March")
    assert result.ok and "Remembered (#2)" in result.message and "Similar to #1" in result.message
    assert "forget 1" in result.message


def test_semantic_failure_falls_back_to_keywords(tmp_path):
    from avite.memory.database import Database

    class Broken:
        method = "semantic"

        def rank(self, query, memories):
            raise RuntimeError("model unavailable")

    db = Database(tmp_path / "a.db")
    memory = PersonalMemory(MemoryRepository(db), semantic=Broken())
    memory.remember("Birthday party on Saturday")
    hits = memory.search("birthday")
    assert hits and hits[0].method == "keyword"
    db.close()
