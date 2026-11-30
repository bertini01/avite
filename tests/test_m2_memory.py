"""M2: grounded memory answers and conservative, confirmed corrections."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from avite.core.commands import Origin
from avite.memory.models import MemoryCategory, SourceType


def test_memory_answers_are_supported_scoped_and_provenanced(app):
    work = app.memory.remember("I work as a data analyst at Kivu Labs").memory
    app.memory.remember("I enjoy mountain hiking")
    app.memory.suggest("I work at an unconfirmed company")
    contact = app.contacts.add("Sam")
    app.memory.remember("Sam works as an engineer", category=MemoryCategory.CONTACT, contact_id=contact.id)

    result = app.assistant.handle("What do you know about my work?")

    assert result.ok
    assert [memory.id for memory in result.data] == [work.id]
    assert f"#{work.id}: {work.content}" in result.message
    assert "you said" in result.message
    assert "mountain hiking" not in result.message
    assert "unconfirmed company" not in result.message
    assert "Sam works" not in result.message
    audit = " ".join(entry.event + json.dumps(entry.details) for entry in app.audit.recent(20))
    assert "Kivu Labs" not in audit


def test_contact_category_is_retrieved_only_when_contact_is_named(app):
    sam = app.contacts.add("Sam")
    note = app.memory.remember("Prefers brief work messages", category=MemoryCategory.CONTACT,
                               contact_id=sam.id).memory

    result = app.assistant.handle("What do you remember about Sam?")

    assert result.ok and [memory.id for memory in result.data] == [note.id]
    assert f"Sam - #{note.id}: {note.content}" in result.message
    assert not app.assistant.handle("What do you know about my work?").data


def test_memory_answers_cover_categories_and_paraphrased_topics(app):
    skills = app.memory.remember("I have worked with Python and SQL").memory
    project = app.memory.remember("I am building the Avite desktop assistant",
                                  category=MemoryCategory.ACTIVE_PROJECT).memory
    education = app.memory.remember("I study Software Engineering",
                                    category=MemoryCategory.GOAL).memory
    university = app.memory.remember("My university is Example University",
                                     category=MemoryCategory.GOAL).memory

    cases = [
        ("What programming languages have I worked with?", [skills.id]),
        ("What have I told you about my technical skills?", [skills.id]),
        ("What do you remember about my projects?", [project.id]),
        ("What university do I attend?", [university.id]),
    ]
    for query, expected_ids in cases:
        result = app.assistant.handle(query)
        assert result.ok
        assert [memory.id for memory in result.data] == expected_ids
    assert education.id not in app.assistant.handle("What university do I attend?").data


def test_memory_answer_admits_missing_and_conflicting_information(app):
    missing = app.assistant.handle("What do you know about my university?")
    assert missing.ok and not missing.data
    assert "don't currently have a confirmed" in missing.message

    first = app.memory.remember("My preferred email language is English",
                                category=MemoryCategory.COMMUNICATION_PREFERENCE).memory
    second = app.memory.remember("My preferred email language is French",
                                 category=MemoryCategory.COMMUNICATION_PREFERENCE).memory
    result = app.assistant.handle("What do I prefer for email language?")
    assert result.data == [first, second]
    assert "conflicting saved information" in result.message
    assert "I won't choose" in result.message


def test_memory_answer_excludes_expired_and_unconfirmed(app):
    expired = app.memory.remember(
        "My university is Old University", temporary=timedelta(seconds=1),
    ).memory
    app.memory._clock = lambda: datetime.now(timezone.utc) + timedelta(days=2)
    app.memory.suggest("My university is New University")

    result = app.assistant.handle("What university do I attend?")

    assert not result.data
    assert f"#{expired.id}" not in result.message
    assert "New University" not in result.message


def test_memory_correction_proposes_exact_candidate_then_confirms(app, desktop):
    old = app.memory.remember("My preferred email language is English",
                              category=MemoryCategory.COMMUNICATION_PREFERENCE).memory
    desktop.confirm_answers = [True]

    result = app.assistant.handle("Actually, my preferred email language is French.")

    current = app.memory.get(old.id)
    assert result.ok and current.id == old.id
    assert current.content == "my preferred email language is French"
    assert current.source_type is SourceType.USER_EXPLICIT
    assert current.source_ref == "user:correction"
    assert f"#{old.id}" in desktop.prompts[-1]
    assert "Old: My preferred email language is English" in desktop.prompts[-1]
    assert "Proposed: my preferred email language is French" in desktop.prompts[-1]
    revision = app.db.execute("SELECT previous_json, current_json FROM memory_revisions WHERE memory_id = ?",
                              (old.id,)).fetchone()
    assert json.loads(revision["previous_json"])["content"] == old.content
    assert json.loads(revision["current_json"])["source_ref"] == "user:correction"
    audit = " ".join(json.dumps(entry.details) for entry in app.audit.recent(20))
    assert "English" not in audit and "French" not in audit


def test_memory_correction_decline_and_duplicate_do_not_write(app, desktop):
    memory = app.memory.remember("My preferred email language is English",
                                 category=MemoryCategory.COMMUNICATION_PREFERENCE).memory
    desktop.confirm_answers = [False]
    rejected = app.assistant.handle("Actually, my preferred email language is French.")
    assert not rejected.ok and app.memory.get(memory.id).content == memory.content
    assert app.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0] == 0

    duplicate = app.assistant.handle("Actually, my preferred email language is English.")
    assert duplicate.ok and "already records that value" in duplicate.message
    assert app.memory.get(memory.id).content == memory.content
    assert app.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0] == 0


def test_memory_correction_disambiguates_candidates_without_guessing(app, desktop):
    first = app.memory.remember("My preferred email language is English").memory
    second = app.memory.remember("My preferred email language is Swahili").memory

    result = app.assistant.handle("Actually, my preferred email language is French.")

    assert result.ok and "multiple confirmed memories" in result.message
    assert f"#{first.id}" in result.message and f"#{second.id}" in result.message
    assert not desktop.prompts
    assert app.memory.get(first.id).content.endswith("English")
    assert app.memory.get(second.id).content.endswith("Swahili")
    assert app.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0] == 0


def test_user_can_resolve_ambiguous_candidate_then_confirm(app, desktop):
    first = app.memory.remember("My preferred email language is English").memory
    second = app.memory.remember("My preferred email language is Swahili").memory
    desktop.confirm_answers = [True]

    clarification = app.assistant.handle("Actually, my preferred email language is French.")
    assert "update memory #<id>" in clarification.message
    result = app.assistant.handle(f"Actually, update memory #{second.id}: my preferred email language is French.")

    assert result.ok
    assert app.memory.get(first.id).content.endswith("English")
    assert app.memory.get(second.id).content == "my preferred email language is French"
    assert f"#{second.id}" in desktop.prompts[-1]


def test_additional_and_unrelated_statements_never_overwrite(app):
    app.memory.remember("I prefer a formal email tone")
    additional = app.assistant.handle("Actually, my preferred email language is French.")
    assert "appears to add communication information" in additional.message
    assert app.memory.recall()[0].content == "I prefer a formal email tone"

    app.memory.remember("I enjoy Rwandan coffee")
    unrelated = app.assistant.handle("Actually, my preferred programming language is Python.")
    assert "couldn't find an existing confirmed memory" in unrelated.message
    assert all(memory.content != "my preferred programming language is Python" for memory in app.memory.recall())


def test_incomplete_correction_clarifies_without_writing(app, desktop):
    memory = app.memory.remember("My university is Example University").memory

    result = app.assistant.handle("Actually, my university has changed.")

    assert result.ok and "not its proposed value" in result.message
    assert not desktop.prompts
    assert app.memory.get(memory.id).content == memory.content
    assert app.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0] == 0


def test_non_specific_move_clarifies_and_does_not_update(app):
    memory = app.memory.remember("I live in Kigali").memory

    result = app.assistant.handle("Actually, I moved to another city.")

    assert "not its proposed value" in result.message
    assert app.memory.get(memory.id).content == memory.content


def test_correction_tracks_employer_negation_as_a_conflict(app, desktop):
    memory = app.memory.remember("I work at Acme").memory
    desktop.confirm_answers = [True]

    result = app.assistant.handle("Actually, I no longer work at Acme.")

    assert result.ok
    assert app.memory.get(memory.id).content == "I no longer work at Acme"


def test_additional_education_is_not_mistaken_for_a_contradiction(app):
    app.memory.remember("I study Software Engineering")

    result = app.assistant.handle("Actually, I am learning Machine Learning.")

    assert result.ok and "additional education information" in result.message
    assert [memory.content for memory in app.memory.recall()] == ["I study Software Engineering"]


def test_stale_correction_target_is_revalidated_after_confirmation(app, monkeypatch):
    original = app.memory.remember("My preferred email language is English").memory

    def change_during_confirmation(prompt):
        assert "Proposed: my preferred email language is French" in prompt
        app.memory.edit(original.id, "My preferred email language is Spanish")
        return True

    monkeypatch.setattr(app.assistant, "confirm", change_during_confirmation)
    result = app.assistant.handle("Actually, my preferred email language is French.")

    assert not result.ok and "changed after the update was proposed" in result.message
    assert app.memory.get(original.id).content == "My preferred email language is Spanish"
    assert app.db.execute("SELECT COUNT(*) FROM memory_revisions WHERE memory_id = ?",
                          (original.id,)).fetchone()[0] == 1


def test_memory_revisions_are_atomic_and_immutable(app):
    memory = app.memory.remember("My preferred email language is English").memory
    app.db.execute(
        "CREATE TRIGGER fail_memory_revision BEFORE INSERT ON memory_revisions "
        "BEGIN SELECT RAISE(ABORT, 'simulated revision failure'); END"
    )
    try:
        app.memory.edit(memory.id, "My preferred email language is French")
    except sqlite3.IntegrityError as exc:
        assert "simulated revision failure" in str(exc)
    else:
        raise AssertionError("revision insert failure should abort the memory edit")
    assert app.memory.get(memory.id).content == memory.content
    assert app.db.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0] == 0

    app.db.execute("DROP TRIGGER fail_memory_revision")
    app.memory.edit(memory.id, "My preferred email language is French")
    for statement in (
        "UPDATE memory_revisions SET changed_by = 'tampered'",
        "DELETE FROM memory_revisions",
    ):
        try:
            app.db.execute(statement)
        except sqlite3.IntegrityError as exc:
            assert "append-only" in str(exc)
        else:
            raise AssertionError("memory revision history must be immutable")


def test_model_cannot_propose_or_apply_memory_corrections(app):
    memory = app.memory.remember("My preferred email language is English").memory
    proposed = app.dispatcher.handle(
        "memory propose email_language | my preferred email language is French", Origin.MODEL,
    )
    revised = app.dispatcher.handle(
        "memory revise 1 " + "0" * 64 + " my preferred email language is French", Origin.MODEL,
    )
    assert not proposed.ok and not revised.ok
    assert app.memory.get(memory.id).content == memory.content
