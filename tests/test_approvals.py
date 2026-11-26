"""Approval queue state machine, integrity verification and bypass attempts."""

import json

import pytest

from avite.core.commands import Origin
from avite.errors import (
    ApprovalIntegrityError,
    ApprovalStateError,
    NotAllowedError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from avite.hands.communications.email_drafts import EMAIL_SEND, email_payload
from avite.memory.models import ApprovalStatus
from avite.security.approvals import canonical_json, payload_hash


@pytest.fixture
def queued(app):
    draft, req = app.email_drafts.create("to@example.com", "Hello", "Body text", origin=Origin.USER)
    return draft, req


def status_of(app, request_id):
    return app.approvals.get(request_id).status


def test_draft_creates_pending_request_with_exact_payload(app, queued):
    draft, req = queued
    assert req.status is ApprovalStatus.PENDING
    assert req.action_type == EMAIL_SEND
    assert json.loads(req.payload_json) == {
        "draft_id": draft.id, "channel": "email", "to": "to@example.com", "subject": "Hello", "body": "Body text",
    }
    assert req.payload_hash == payload_hash(EMAIL_SEND, req.payload_json)


def test_invalid_draft_input_creates_nothing(app):
    for to, subject, body in [
        ("not-an-email", "S", "B"),
        ("a@b.com", "Line\r\nBcc: x@y.com", "B"),
        ("a@b.com", "S", "   "),
    ]:
        with pytest.raises(ValidationError):
            app.email_drafts.create(to, subject, body, origin=Origin.USER)
    assert app.approvals.all() == []
    assert app.db.execute("SELECT COUNT(*) FROM drafts").fetchone()[0] == 0


def test_approve_then_reapprove_and_reject_fail(app, queued):
    _, req = queued
    approved = app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=Origin.USER)
    assert approved.status is ApprovalStatus.APPROVED
    assert approved.decided_by == "user"
    with pytest.raises(ApprovalStateError):
        app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=Origin.USER)
    with pytest.raises(ApprovalStateError):
        app.approvals.reject(req.id, origin=Origin.USER)


def test_reject_is_terminal(app, queued):
    _, req = queued
    assert app.approvals.reject(req.id, origin=Origin.USER).status is ApprovalStatus.REJECTED
    with pytest.raises(ApprovalStateError):
        app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=Origin.USER)


def test_unknown_request(app):
    with pytest.raises(NotFoundError):
        app.approvals.verify(999)


@pytest.mark.parametrize("origin", [Origin.MODEL, Origin.SYSTEM])
def test_only_user_can_approve_or_reject(app, queued, origin):
    _, req = queued
    with pytest.raises(PermissionDeniedError):
        app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=origin)
    with pytest.raises(PermissionDeniedError):
        app.approvals.reject(req.id, origin=origin)
    assert status_of(app, req.id) is ApprovalStatus.PENDING


def test_approval_bound_to_reviewed_hash(app, queued):
    _, req = queued
    with pytest.raises(ApprovalIntegrityError):
        app.approvals.approve(req.id, expected_hash="0" * 64, origin=Origin.USER)
    assert status_of(app, req.id) is ApprovalStatus.PENDING


def test_modified_draft_invalidates_pending_request(app, queued):
    draft, req = queued
    app.drafts.update_body(draft.id, "Something the user never reviewed")
    with pytest.raises(ApprovalIntegrityError, match="modified"):
        app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=Origin.USER)
    assert status_of(app, req.id) is ApprovalStatus.INVALIDATED
    # Invalidation is permanent, even if the draft is changed back.
    app.drafts.update_body(draft.id, "Body text")
    with pytest.raises(ApprovalStateError):
        app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=Origin.USER)


def test_tampered_snapshot_detected(app, queued):
    _, req = queued
    evil = canonical_json({**json.loads(req.payload_json), "to": "attacker@evil.com"})
    app.db.execute("UPDATE approval_requests SET payload_json = ? WHERE id = ?", (evil, req.id))
    with pytest.raises(ApprovalIntegrityError, match="hash"):
        app.approvals.verify(req.id)
    assert status_of(app, req.id) is ApprovalStatus.INVALIDATED


def test_tampered_snapshot_and_hash_still_detected_against_source(app, queued):
    _, req = queued
    evil = canonical_json({**json.loads(req.payload_json), "to": "attacker@evil.com"})
    app.db.execute(
        "UPDATE approval_requests SET payload_json = ?, payload_hash = ? WHERE id = ?",
        (evil, payload_hash(EMAIL_SEND, evil), req.id),
    )
    with pytest.raises(ApprovalIntegrityError, match="modified"):
        app.approvals.verify(req.id)


def test_deleted_draft_invalidates(app, queued):
    draft, req = queued
    app.db.execute("DELETE FROM drafts WHERE id = ?", (draft.id,))
    with pytest.raises(ApprovalIntegrityError, match="no longer exists"):
        app.approvals.verify(req.id)


def test_corrupt_payload_invalidates(app, queued):
    _, req = queued
    for bad in ["not json", "[1, 2]", '{"draft_id": "1"}', "{}"]:
        new = app.approvals.submit(EMAIL_SEND, {"draft_id": req.id}, Origin.USER)
        app.db.execute(
            "UPDATE approval_requests SET payload_json = ?, payload_hash = ? WHERE id = ?",
            (bad, payload_hash(EMAIL_SEND, bad), new.id),
        )
        with pytest.raises(ApprovalIntegrityError):
            app.approvals.verify(new.id)


def test_unknown_action_type_cannot_be_submitted(app):
    with pytest.raises(NotAllowedError):
        app.approvals.submit("shell.exec", {"cmd": "format C:"}, Origin.USER)


# -- execution gate (Phase 3 contract) -----------------------------------------
def test_execution_requires_approval(app, queued):
    draft, req = queued
    with pytest.raises(ApprovalStateError):
        app.approvals.consume_for_execution(req.id, EMAIL_SEND, email_payload(draft))


def test_execution_succeeds_once_with_exact_payload(app, queued):
    draft, req = queued
    app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=Origin.USER)
    done = app.approvals.consume_for_execution(req.id, EMAIL_SEND, email_payload(draft))
    assert done.status is ApprovalStatus.EXECUTED
    with pytest.raises(ApprovalStateError):
        app.approvals.consume_for_execution(req.id, EMAIL_SEND, email_payload(draft))


def test_execution_with_different_payload_is_refused_and_invalidates(app, queued):
    draft, req = queued
    app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=Origin.USER)
    changed = {**email_payload(draft), "to": "someone-else@example.com"}
    with pytest.raises(ApprovalIntegrityError):
        app.approvals.consume_for_execution(req.id, EMAIL_SEND, changed)
    assert status_of(app, req.id) is ApprovalStatus.INVALIDATED


def test_draft_modified_after_approval_blocks_execution(app, queued):
    draft, req = queued
    app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=Origin.USER)
    app.drafts.update_body(draft.id, "changed after approval")
    with pytest.raises(ApprovalIntegrityError):
        app.approvals.consume_for_execution(req.id, EMAIL_SEND, email_payload(draft))
    assert status_of(app, req.id) is ApprovalStatus.INVALIDATED


def test_execution_with_wrong_action_type_refused(app, queued):
    draft, req = queued
    app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=Origin.USER)
    with pytest.raises(ApprovalIntegrityError):
        app.approvals.consume_for_execution(req.id, "whatsapp.send", email_payload(draft))


def test_state_transitions_are_audited(app, queued):
    _, req = queued
    app.approvals.approve(req.id, expected_hash=req.payload_hash, origin=Origin.USER)
    events = [e.event for e in app.audit.recent(50)]
    assert "approval.submitted" in events and "approval.approved" in events
