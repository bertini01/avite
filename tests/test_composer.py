"""Two-pass email drafting: plan -> grounded checks -> body -> validation -> approval queue."""

import json

import pytest

from avite.core.lifecycle import build_app
from avite.intelligence.composer import ComposeError, EmailComposer
from avite.memory.models import ApprovalStatus, MemoryCategory
from tests.test_intelligence import StubManager

REQUEST = "send an email to john@example.com saying I'll be late for the 3 o'clock meeting"
PLAN = {"recipient_email": "john@example.com", "recipient_name": "John", "purpose": "Say I'll be late",
        "key_facts": ["will be late for the 3 o'clock meeting"], "tone": "professional",
        "subject": "Running late", "missing": []}


def composer(*outputs):
    stub = StubManager(*outputs)
    return EmailComposer(stub), stub


def test_two_passes_produce_a_validated_draft():
    c, stub = composer(PLAN, "Hello,\n\nI'll be a few minutes late for the 3 o'clock meeting.\n\nBest regards")
    result = c.compose(REQUEST, "john@example.com", ["Prefers concise professional email drafts"])
    assert result.kind == "draft" and result.subject == "Running late"
    assert "3 o'clock" in result.body
    plan_messages, plan_kwargs = stub.calls[0]
    assert plan_kwargs["json_schema"]  # pass 1 is grammar-constrained
    assert "Prefers concise professional email drafts" in plan_messages[-1]["content"]
    write_messages, write_kwargs = stub.calls[1]
    assert write_kwargs.get("json_schema") is None  # pass 2 is free text
    assert "will be late for the 3 o'clock meeting" in write_messages[-1]["content"]


def test_recipient_name_not_said_by_user_is_dropped():
    c, stub = composer(PLAN, "Hello,\n\nI'll be late.\n\nBest regards")
    result = c.compose("email john@example.com that I'll be late", "john@example.com")
    assert result.plan.recipient_name is None  # "John" was never said
    assert '"to": "(no name given)"' in stub.calls[1][0][-1]["content"]


def test_missing_information_becomes_one_focused_question():
    c, _ = composer({**PLAN, "missing": ["Which date did you agree on?"]})
    result = c.compose("email john@example.com to confirm the date we agreed", "john@example.com")
    assert result.kind == "clarify" and result.question == "Which date did you agree on?"


def test_invented_facts_are_dropped_before_writing():
    plan = {**PLAN, "key_facts": ["will be late for the 3 o'clock meeting", "traffic accident on the highway"]}
    c, stub = composer(plan, "Hello,\n\nI'll be late for the 3 o'clock meeting.\n\nBest")
    result = c.compose(REQUEST, "john@example.com")
    assert "dropped 1 detail" in result.notes[0]
    assert "accident" not in stub.calls[1][0][-1]["content"]


@pytest.mark.parametrize("body", [
    "Dear [Recipient's Name],\n\nI'll be late for the 3 o'clock meeting.\n\nBest regards,\n[Your Name]",
    "Hi [Name],\nI'll be late for the 3 o'clock meeting.\nThanks, [User's Name]",
])
def test_name_placeholders_are_removed_without_inventing(body):
    c, _ = composer({**PLAN, "recipient_name": None}, body)
    result = c.compose(REQUEST, "john@example.com")
    assert result.kind == "draft" and "[" not in result.body
    assert result.body.startswith("Hello,") and "3 o'clock" in result.body


def test_other_placeholders_become_a_focused_question():
    c, _ = composer(PLAN, "Hello,\n\nCan we meet on [Date] instead?\n\nBest")
    result = c.compose(REQUEST, "john@example.com")
    assert result.kind == "clarify" and "[Date]" in result.question


def test_invented_numbers_twice_fail_cleanly():
    c, _ = composer(PLAN, "I'll arrive at 4:15.", "I'll be there by 4:30.")
    with pytest.raises(ComposeError, match="numbers or dates you did not give"):
        c.compose(REQUEST, "john@example.com")


def test_extra_email_address_rejected():
    c, _ = composer(PLAN, "Please also copy boss@example.com.", "Please also copy boss@example.com.")
    with pytest.raises(ComposeError, match="address you did not give"):
        c.compose(REQUEST, "john@example.com")


def test_subject_line_in_body_is_stripped():
    c, _ = composer(PLAN, "Subject: Late\nHello,\nI'll be late for the 3 o'clock meeting.")
    assert c.compose(REQUEST, "john@example.com").body.startswith("Hello")


def test_invalid_plan_is_rejected():
    c, _ = composer('{"purpose": "x"}')
    with pytest.raises(ComposeError, match="invalid email plan"):
        c.compose(REQUEST, "john@example.com")


# -- end to end through the assistant ------------------------------------------------------
@pytest.fixture
def ai(settings, desktop):
    apps = []

    def factory(*outputs):
        stub = StubManager(*outputs)
        app = build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url, confirm=desktop.confirm,
                        platform="win32", model_manager=stub, protocol_apps=desktop.protocol_apps())
        apps.append(app)
        return app, stub

    yield factory
    for a in apps:
        a.close()


def test_natural_language_email_lands_in_queue_unsent(ai, desktop):
    app, _ = ai({"action": "draft_email", "email_to": "john@example.com"}, PLAN,
                "Hello John,\n\nI'll be a few minutes late for the 3 o'clock meeting.\n\nBest regards")
    result = app.assistant.handle(REQUEST)
    assert result.ok and "Approval request #1 queued" in result.message
    req = app.approvals.get(1)
    payload = json.loads(req.payload_json)
    assert req.status is ApprovalStatus.PENDING and req.requested_by == "model"
    assert payload["to"] == "john@example.com" and payload["subject"] == "Running late"
    assert desktop.prompts == [] and desktop.opened == []  # nothing approved, nothing sent


def test_only_confirmed_communication_preferences_reach_the_prompt(ai):
    app, stub = ai({"action": "draft_email", "email_to": "john@example.com"}, PLAN,
                   "Hello,\nI'll be late for the 3 o'clock meeting.")
    app.memory.remember("Prefers concise professional email drafts")
    app.memory.suggest("Likes exclamation marks", category=MemoryCategory.COMMUNICATION_PREFERENCE)
    app.memory.remember("I love Rwandan coffee")
    app.assistant.handle(REQUEST)
    plan_prompt = stub.calls[1][0][-1]["content"]
    assert "Prefers concise professional email drafts" in plan_prompt
    assert "exclamation" not in plan_prompt  # unconfirmed AI suggestion
    assert "coffee" not in plan_prompt  # not a communication preference


def test_compose_failure_is_reported_and_nothing_queued(ai):
    app, _ = ai({"action": "draft_email", "email_to": "john@example.com"}, PLAN, "Meet at 9.", "Meet at 10.")
    result = app.assistant.handle(REQUEST)
    assert not result.ok and "not acceptable" in result.message and app.approvals.all() == []


def test_invented_recipient_never_reaches_composer(ai):
    app, stub = ai({"action": "draft_email", "email_to": "boss@company.com"})
    result = app.assistant.handle("email my boss that I'll be late")
    assert not result.ok and "did not write" in result.message and len(stub.calls) == 1
