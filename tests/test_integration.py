"""End-to-end flows through the dispatcher (text in, result out)."""

import logging

import pytest

from avite.core.commands import Intent, Origin
from avite.memory.models import ApprovalStatus

DRAFT = "draft email to example@gmail.com | Subject: Follow-up | Hello, just following up."


def run(app, text, origin=Origin.USER):
    return app.dispatcher.handle(text, origin)


def test_open_app_and_websites(app, desktop, fake_system_root):
    assert run(app, "open notepad").ok
    assert run(app, "open calculator").ok
    assert run(app, "open youtube").ok
    assert run(app, "open whatsapp").ok
    assert run(app, "open example.com").ok
    assert desktop.spawned == [
        [str(fake_system_root / "System32" / "notepad.exe")],
        [str(fake_system_root / "System32" / "calc.exe")],
    ]
    assert desktop.opened == ["https://www.youtube.com/", "https://web.whatsapp.com/", "https://example.com/"]


@pytest.mark.parametrize(
    "text",
    ["open cmd", "open powershell", "open javascript:alert(1)", "open file:///C:/Windows",
     r"open C:\Windows\System32\cmd.exe", "open ms-settings:privacy"],
)
def test_unsafe_open_is_refused_and_audited(app, desktop, text):
    result = run(app, text)
    assert not result.ok
    assert desktop.spawned == [] and desktop.opened == []
    assert app.audit.recent(1)[0].outcome == "failed"


def test_memory_flow(app):
    assert "Remembered (#1)" in run(app, "remember I prefer concise email drafts").message
    assert "Already remembered as #1" in run(app, "remember  I prefer concise   email drafts ").message
    run(app, "remember My timezone is Africa/Kigali")
    listing = run(app, "memory").message
    assert "I prefer concise email drafts" in listing and "Africa/Kigali" in listing
    filtered = run(app, "memory timezone")
    assert len(filtered.data) == 1
    assert run(app, "memory 100%").message == "No matching memories."  # LIKE wildcards are escaped
    assert run(app, "forget 1").ok
    assert not run(app, "forget 1").ok
    assert "concise" not in run(app, "memory").message


def test_draft_queue_approve_flow(app, desktop):
    result = run(app, DRAFT)
    assert result.ok and "Approval request #1 queued" in result.message
    assert "Nothing has been sent" in result.message
    assert "example@gmail.com" in run(app, "queue").message

    desktop.confirm_answers = [True]
    result = run(app, "approve 1")
    assert result.ok and "nothing was sent" in result.message
    # The user was shown the exact destination and content before approving.
    assert "To:      example@gmail.com" in desktop.prompts[0]
    assert "Hello, just following up." in desktop.prompts[0]
    assert app.approvals.get(1).status is ApprovalStatus.APPROVED
    assert run(app, "queue").message == "No pending approval requests."
    assert "status=approved" in run(app, "queue all").message
    assert desktop.spawned == [] and desktop.opened == []  # no side effects at all


def test_declined_or_silent_confirmation_does_not_approve(app, desktop):
    run(app, DRAFT)
    desktop.confirm_answers = [False]
    result = run(app, "approve 1")
    assert not result.ok and "still pending" in result.message
    desktop.confirm_answers = []  # no answer (e.g. EOF) counts as "no"
    assert not run(app, "approve 1").ok
    assert app.approvals.get(1).status is ApprovalStatus.PENDING


def test_reject_flow(app):
    run(app, DRAFT)
    assert run(app, "reject 1").ok
    assert app.approvals.get(1).status is ApprovalStatus.REJECTED
    assert not run(app, "approve 1").ok
    assert not run(app, "reject 1").ok


def test_modified_draft_cannot_be_approved_via_cli(app, desktop):
    run(app, DRAFT)
    app.drafts.update_body(1, "Tampered body")
    desktop.confirm_answers = [True]
    result = run(app, "approve 1")
    assert not result.ok and "invalidated" in result.message
    assert desktop.prompts == []  # the user was never asked to approve tampered content
    assert app.approvals.get(1).status is ApprovalStatus.INVALIDATED


@pytest.mark.parametrize("text", ["approve 1", "reject 1", "open example.com", "open https://evil.example/x",
                                  "remember x", "forget 1", "audit"])
def test_model_origin_cannot_act(app, desktop, text):
    run(app, DRAFT)
    run(app, "remember something")
    desktop.confirm_answers = [True]
    result = run(app, text, origin=Origin.MODEL)
    assert not result.ok and result.message.startswith("Blocked:")
    assert desktop.spawned == [] and desktop.opened == [] and desktop.prompts == []
    assert app.approvals.get(1).status is ApprovalStatus.PENDING


def test_model_origin_may_open_allowlisted_apps_and_catalog_sites(app, desktop):
    assert app.dispatcher.handle("open notepad", Origin.MODEL).ok
    assert app.dispatcher.handle("open youtube", Origin.MODEL).ok
    assert not app.dispatcher.handle("open cmd", Origin.MODEL).ok  # allowlist still applies
    assert len(desktop.spawned) == 1 and desktop.opened == ["https://www.youtube.com/"]
    assert [e.origin for e in app.audit.recent(3)] == ["model", "model", "model"]


def test_model_origin_may_only_prepare_drafts_and_read(app):
    assert run(app, DRAFT, origin=Origin.MODEL).ok
    assert run(app, "queue", origin=Origin.MODEL).ok
    assert run(app, "memory", origin=Origin.MODEL).ok
    assert app.approvals.get(1).requested_by == "model"


@pytest.mark.parametrize("text", ["send email 1", "execute 1", "run calc", "approve all", "draft sms to x"])
def test_unsupported_actions_blocked_and_audited(app, text):
    result = run(app, text)
    assert not result.ok and result.message.startswith("Blocked:")
    entry = app.audit.recent(1)[0]
    assert entry.outcome == "blocked"
    assert entry.details["verb"] == text.split()[0] and entry.details["input_chars"] == len(text)


def test_blocked_input_text_is_not_stored_in_audit(app):
    secret = "I miss you so much, call me tonight please"
    run(app, secret)
    stored = app.db.execute("SELECT group_concat(details_json, ' ') FROM audit_log").fetchone()[0]
    assert "miss you" not in stored and "tonight" not in stored


def test_unexpected_exception_is_reported_logged_and_audited(app, monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(app.memory, "recall", boom)
    with caplog.at_level(logging.ERROR, logger="avite"):
        result = run(app, "memory")
    assert not result.ok and "RuntimeError: disk on fire" in result.message
    assert "disk on fire" in caplog.text
    assert app.audit.recent(1)[0].outcome == "error"


def test_policy_allowed_intent_without_handler_fails_closed(app):
    del app.dispatcher._handlers[Intent.QUEUE]
    result = run(app, "queue")
    assert not result.ok and "not implemented" in result.message


def test_help_and_exit(app):
    assert "approve <id>" in run(app, "help").message
    assert run(app, "exit").should_exit


def test_persistence_across_restart(make_app, settings, desktop):
    first = make_app()
    first.dispatcher.handle("remember I prefer concise email drafts")
    first.dispatcher.handle(DRAFT)
    first.dispatcher.handle("draft email to b@example.com | Subject: Two | Second")
    desktop.confirm_answers = [True]
    first.dispatcher.handle("approve 1")
    first.close()

    second = make_app(settings)
    assert "I prefer concise email drafts" in second.dispatcher.handle("memory").message
    assert second.approvals.get(1).status is ApprovalStatus.APPROVED
    assert second.approvals.get(2).status is ApprovalStatus.PENDING
    assert second.drafts.get(2).subject == "Two"
    # The restored pending request is still intact and approvable.
    desktop.confirm_answers = [True]
    assert second.dispatcher.handle("approve 2").ok
    assert len(second.audit.recent(500)) > 5
