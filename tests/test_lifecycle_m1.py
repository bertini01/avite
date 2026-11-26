"""Milestone 1: draft editing (supersede), approval expiry, schema v2 migration."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from avite.core.commands import Intent, Origin
from avite.core.router import Router
from avite.errors import ApprovalIntegrityError, ApprovalStateError, ValidationError
from avite.hands.communications.email_drafts import EMAIL_SEND, email_payload
from avite.memory.database import MIGRATIONS, SCHEMA_VERSION, Database
from avite.memory.models import ApprovalStatus
from avite.memory.repositories import ApprovalRepository

DRAFT = "draft email to example@gmail.com | Subject: Follow-up | Hello, just following up."


def run(app, text, origin=Origin.USER):
    return app.dispatcher.handle(text, origin)


# -- router ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "text, args",
    [
        ("edit 1 body New text", {"id": 1, "field": "body", "value": "New text"}),
        ("edit #2 Subject  Re: hello", {"id": 2, "field": "subject", "value": "Re: hello"}),
        ("edit 3 to a@b.com", {"id": 3, "field": "to", "value": "a@b.com"}),
        (r"edit 1 body a\nb", {"id": 1, "field": "body", "value": "a\nb"}),
    ],
)
def test_edit_parsing(text, args):
    cmd = Router(is_site=lambda _: False).parse(text)
    assert cmd.intent is Intent.EDIT_DRAFT and dict(cmd.args) == args


@pytest.mark.parametrize("text", ["edit", "edit 1", "edit 1 body", "edit x body y", "edit 1 cc a@b.com"])
def test_edit_malformed(text):
    assert Router(is_site=lambda _: False).parse(text).intent is Intent.INVALID


# -- editing -----------------------------------------------------------------------
def test_edit_pending_supersedes_and_requires_new_approval(app, desktop):
    run(app, DRAFT)
    result = run(app, "edit 1 body Hi! Following up on my application.")
    assert result.ok and "superseded by #2" in result.message
    old, new = app.approvals.get(1), app.approvals.get(2)
    assert old.status is ApprovalStatus.SUPERSEDED and "replaced by #2" in old.status_reason
    assert new.status is ApprovalStatus.PENDING and new.replaces_id == 1
    assert json.loads(new.payload_json)["body"] == "Hi! Following up on my application."
    assert app.drafts.get(1).body == "Hi! Following up on my application."
    # The old request can no longer be approved; the new one can.
    desktop.confirm_answers = [True, True]
    assert not run(app, "approve 1").ok
    assert run(app, "approve 2").ok
    assert "Following up on my application" in desktop.prompts[-1]


def test_edit_approved_revokes_approval(app, desktop):
    run(app, DRAFT)
    desktop.confirm_answers = [True]
    run(app, "approve 1")
    result = run(app, "edit 1 to other@example.com")
    assert result.ok and "approval was revoked" in result.message
    assert app.approvals.get(1).status is ApprovalStatus.SUPERSEDED
    assert app.approvals.get(2).status is ApprovalStatus.PENDING
    # The old approval cannot be used for execution with either payload.
    draft = app.drafts.get(1)
    with pytest.raises(ApprovalStateError):
        app.approvals.consume_for_execution(1, EMAIL_SEND, email_payload(draft))


@pytest.mark.parametrize("final", ["reject 1", None])
def test_cannot_edit_terminal_requests(app, final):
    run(app, DRAFT)
    if final:
        run(app, final)
    else:
        run(app, "edit 1 body changed")  # 1 is now superseded
    result = run(app, "edit 1 subject anything")
    assert not result.ok and "only pending or approved" in result.message


def test_edit_validates_input_and_changes_nothing_on_failure(app):
    run(app, DRAFT)
    assert not run(app, "edit 1 to not-an-email").ok
    with pytest.raises(ValidationError):  # header injection via a real CR/LF
        app.email_drafts.revise(1, "subject", "Hi\r\nBcc: victim@example.com", origin=Origin.USER)
    assert app.approvals.get(1).status is ApprovalStatus.PENDING
    assert len(app.approvals.all()) == 1


def test_identical_edit_rejected(app):
    run(app, DRAFT)
    result = run(app, "edit 1 subject Follow-up")
    assert not result.ok and "Nothing changed" in result.message
    assert app.approvals.get(1).status is ApprovalStatus.PENDING


def test_edit_of_tampered_request_invalidates_instead(app):
    run(app, DRAFT)
    app.db.execute("UPDATE drafts SET body = 'sneaky' WHERE id = 1")
    result = run(app, "edit 1 subject New subject")
    assert not result.ok and "invalidated" in result.message
    assert app.approvals.get(1).status is ApprovalStatus.INVALIDATED
    assert len(app.approvals.all()) == 1


def test_edit_is_atomic(app, monkeypatch):
    run(app, DRAFT)

    def fail(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(app.approvals.repo, "transition", fail)
    with pytest.raises(RuntimeError):
        app.email_drafts.revise(1, "body", "changed", origin=Origin.USER)
    monkeypatch.undo()
    assert app.drafts.get(1).body == "Hello, just following up."  # draft edit rolled back
    assert [r.id for r in app.approvals.all()] == [1]
    assert app.approvals.verify(1).status is ApprovalStatus.PENDING


def test_model_cannot_edit(app):
    run(app, DRAFT)
    assert not run(app, "edit 1 body changed", origin=Origin.MODEL).ok
    assert app.approvals.get(1).status is ApprovalStatus.PENDING


def test_unknown_field_rejected_at_service(app):
    run(app, DRAFT)
    with pytest.raises(ValidationError):
        app.email_drafts.revise(1, "bcc", "x@y.com", origin=Origin.USER)


# -- approval expiry ------------------------------------------------------------------
def test_approval_expires_before_execution(app, desktop):
    run(app, DRAFT)
    desktop.confirm_answers = [True]
    run(app, "approve 1")
    later = datetime.now(timezone.utc) + app.approvals.approval_ttl + timedelta(minutes=1)
    app.approvals._clock = lambda: later
    with pytest.raises(ApprovalStateError, match="expired"):
        app.approvals.consume_for_execution(1, EMAIL_SEND, email_payload(app.drafts.get(1)))
    assert app.approvals.get(1).status is ApprovalStatus.EXPIRED
    assert app.audit.recent(1)[0].event == "approval.expired"


def test_fresh_approval_executes(app, desktop):
    run(app, DRAFT)
    desktop.confirm_answers = [True]
    run(app, "approve 1")
    done = app.approvals.consume_for_execution(1, EMAIL_SEND, email_payload(app.drafts.get(1)))
    assert done.status is ApprovalStatus.EXECUTED


# -- schema migration v1 -> v2 --------------------------------------------------------
def test_v1_database_upgrades_preserving_data_and_id_sequence(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(MIGRATIONS[0][1] + "\nPRAGMA user_version = 1;")
    for i in range(3):
        conn.execute(
            "INSERT INTO approval_requests (action_type, payload_json, payload_hash, status, requested_by, created_at)"
            " VALUES ('email.send', '{}', ?, 'pending', 'user', 'now')", ("a" * 64,),
        )
    conn.execute("DELETE FROM approval_requests WHERE id = 3")  # highest id gone
    conn.commit()
    conn.close()

    db = Database(path)
    assert db.schema_version == SCHEMA_VERSION
    repo = ApprovalRepository(db)
    assert [r.id for r in repo.list()] == [1, 2]
    assert repo.get(1).replaces_id is None
    new = repo.insert("email.send", "{}", "b" * 64, "user")
    assert new.id == 4  # id 3 is never reused
    db.close()
