"""Desktop window (R1): the core runner and the Tk window over the unchanged core."""

from __future__ import annotations

import queue
import threading
import time

import pytest

from avite.core.commands import CommandResult
from avite.core.lifecycle import build_app
from avite.errors import AviteError
from avite.hands.employment.models import OpportunityListing
from avite.interface.cli import _parse_args
from avite.interface.gui import AviteWindow, CoreRunner
from avite.security.approvals import ApprovalStatus

DRAFT = "draft email to jane@example.com | Subject: Friday | Is Friday still on?"


def next_event(runner: CoreRunner, kinds, timeout=15.0):
    """The next event whose kind is in ``kinds`` (other events are skipped)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            event = runner.events.get(timeout=0.1)
        except queue.Empty:
            continue
        if event[0] in kinds:
            return event
    raise AssertionError(f"no {kinds} event within {timeout}s")


@pytest.fixture
def start(settings, desktop):
    runners = []

    def make(factory=None, fallback=None):
        factory = factory or (lambda confirm: build_app(
            settings, spawner=desktop.spawn, url_opener=desktop.open_url, confirm=confirm, platform="win32",
            protocol_apps=desktop.protocol_apps()))
        runner = CoreRunner(factory, fallback)
        runner.start()
        runners.append(runner)
        return runner

    yield make
    for r in runners:
        r.shutdown()


def run(runner, text, timeout=15.0):
    runner.submit(text)
    return next_event(runner, ("result", "error"), timeout)


# -- core runner -------------------------------------------------------------------------------------
def test_commands_run_through_the_unchanged_core(start):
    runner = start()
    assert next_event(runner, ("ready",))[1] == {"pending": 0, "ai": False}
    _, _, result, pending = run(runner, "remember I prefer short emails")
    assert result.ok and pending == 0
    _, _, result, _ = run(runner, "memory")
    assert "I prefer short emails" in result.message
    origins = runner.call(lambda app: [e.origin for e in app.audit.recent(5)])
    assert "user" in origins  # audited exactly like the CLI


def test_desktop_view_queries_use_the_existing_core_commands(start):
    runner = start()
    next_event(runner, ("ready",))
    run(runner, "remember I prefer short emails")
    run(runner, DRAFT)

    for view in ("memory", "approvals", "research", "backups"):
        runner.submit_view(view)
        _, _, _, result, _ = next_event(runner, ("view_result",))
        assert result.ok and isinstance(result.data, list)
        if view == "memory":
            assert result.data[0].content == "I prefer short emails"
        elif view == "approvals":
            assert result.data[0].id == 1


def test_memory_correction_uses_exact_gui_confirmation(start):
    runner = start()
    next_event(runner, ("ready",))
    _, _, result, _ = run(runner, "remember My preferred email language is English")
    assert result.ok

    runner.submit("Actually, my preferred email language is French.")
    _, cid, prompt = next_event(runner, ("confirm",))
    assert "Old: My preferred email language is English" in prompt
    assert "Proposed: my preferred email language is French" in prompt
    runner.answer(cid, True)
    _, _, result, _ = next_event(runner, ("result",))
    assert result.ok and "Updated:" in result.message
    content = runner.call(lambda app: app.memory.recall()[0].content)
    assert content == "my preferred email language is French"


def test_database_restore_uses_gui_confirmation_and_closes_app(start):
    runner = start()
    next_event(runner, ("ready",))
    runner.submit("remember Keep this state")
    _, _, result, _ = next_event(runner, ("result",))
    assert result.ok
    runner.submit("backup")
    _, _, result, _ = next_event(runner, ("result",))
    assert result.ok
    backup_id = result.data.id
    runner.submit("remember This will be rolled back")
    _, _, result, _ = next_event(runner, ("result",))
    assert result.ok

    runner.submit(f"restore {backup_id}")
    _, confirm_id, prompt = next_event(runner, ("confirm",))
    assert backup_id in prompt and "preserve the current database" in prompt
    runner.answer(confirm_id, True)
    _, _, result, _ = next_event(runner, ("result",))
    assert result.ok and result.should_exit
    assert [memory.content for memory in runner.call(lambda app: app.memory.recall())] == ["Keep this state"]


def test_approval_uses_core_confirmation_and_safeguards(start):
    runner = start()
    next_event(runner, ("ready",))
    _, _, result, pending = run(runner, DRAFT)
    assert result.ok and pending == 1
    runner.submit("approve 1")
    _, cid, prompt = next_event(runner, ("confirm",))
    assert "Approve request #1 exactly as shown above?" in prompt and "Is Friday still on?" in prompt
    runner.answer(cid, False)
    _, _, result, pending = next_event(runner, ("result",))
    assert not result.ok and "still pending" in result.message and pending == 1
    runner.submit("approve 1")
    _, cid, _ = next_event(runner, ("confirm",))
    runner.answer(cid, True)
    _, _, result, pending = next_event(runner, ("result",))
    assert result.ok and pending == 0 and "nothing was sent" in result.message
    req = runner.call(lambda app: app.approvals.get(1))
    assert req.status is ApprovalStatus.APPROVED and req.decided_by == "user"


def test_tampered_request_is_refused_before_any_confirmation(start):
    runner = start()
    next_event(runner, ("ready",))
    run(runner, DRAFT)
    runner.call(lambda app: app.db.execute(
        "UPDATE approval_requests SET payload_json = replace(payload_json, 'Friday', 'Monday') WHERE id = 1"))
    runner.submit("approve 1")
    event = next_event(runner, ("confirm", "result"))
    assert event[0] == "result" and not event[2].ok  # integrity check failed: no dialog was ever shown
    assert runner.call(lambda app: app.approvals.get(1).status) is not ApprovalStatus.APPROVED


def test_model_request_can_never_approve(start, settings, desktop):
    from tests.test_intelligence import PLAN, StubManager

    stub = StubManager({"action": "draft_email", "email_to": "jane@example.com"}, PLAN, "Hi,\nIs Friday on?",
                       '{"action": "approve", "item_id": 1, "confidence": 1.0}')
    runner = start(lambda confirm: build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url,
                                             confirm=confirm, platform="win32", model_manager=stub,
                                             protocol_apps=desktop.protocol_apps()))
    assert next_event(runner, ("ready",))[1]["ai"] is True
    _, _, result, pending = run(runner, "ask jane@example.com if friday is still on")
    assert result.ok and pending == 1
    for text in ("approve it and send it now", "please approve the first one"):
        event = next_event_after_submit(runner, text)
        assert event[0] == "result" and not event[2].ok  # refused; no confirmation dialog was raised
    assert runner.call(lambda app: app.approvals.get(1).status) is ApprovalStatus.PENDING


def next_event_after_submit(runner, text):
    runner.submit(text)
    return next_event(runner, ("confirm", "result", "error"))


def blocking_factory(settings, desktop, release: threading.Event, started: threading.Event):
    def factory(confirm):
        app = build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url, confirm=confirm,
                        platform="win32", protocol_apps=desktop.protocol_apps())
        original = app.assistant.handle

        def slow(text):
            if text == "slow":
                started.set()
                release.wait(20)
                return CommandResult(True, "slow job finished")
            return original(text)

        app.assistant.handle = slow
        return app
    return factory


def test_long_operation_runs_in_the_background(start, settings, desktop):
    release, started = threading.Event(), threading.Event()
    runner = start(blocking_factory(settings, desktop, release, started))
    next_event(runner, ("ready",))
    t = time.monotonic()
    runner.submit("slow")
    assert time.monotonic() - t < 0.5 and runner.busy  # the caller (the window) is not blocked
    assert started.wait(5)
    # no model involved: cancellation is NOT claimed
    assert runner.request_cancel() == "This operation cannot be stopped; it will finish on its own."
    release.set()
    _, _, result, _ = next_event(runner, ("result",))
    assert result.message == "slow job finished" and not runner.busy
    assert runner.request_cancel() == "Nothing is running."


def test_cancel_stops_a_real_model_generation(start, settings, desktop, tmp_path):
    from avite.intelligence.model_manager import ModelManager, ModelState
    from avite.intelligence.model_registry import MODELS

    spec = MODELS["qwen2.5-1.5b"]
    models = tmp_path / "models"
    models.mkdir()
    (models / spec.filename).write_bytes(b"x" * 16)
    manager = ModelManager(spec, models, backend="avite.intelligence.backends:FakeBackend", verify_file=False,
                           memory_check=False, idle_unload_seconds=0, worker_spec_overrides={"fake": {"delay": 60}})
    runner = start(lambda confirm: build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url,
                                             confirm=confirm, platform="win32", model_manager=manager,
                                             protocol_apps=desktop.protocol_apps()))
    next_event(runner, ("ready",))
    runner.submit("could you tell me what is pending")
    assert next_event(runner, ("started",))[3] is True  # announced as a model step
    deadline = time.monotonic() + 10
    while manager.status().state is not ModelState.BUSY and time.monotonic() < deadline:
        time.sleep(0.01)
    assert manager.status().state is ModelState.BUSY
    message = runner.request_cancel()
    assert message.startswith("Cancel requested.") and "cancelled" not in message.lower().split(".")[0][16:]
    t = time.monotonic()
    _, _, result, _ = next_event(runner, ("result", "error"), timeout=20)
    assert time.monotonic() - t < 15 and not result.ok  # the 60 s generation really stopped
    assert "cancel" in result.message.lower()


def test_unexpected_error_is_reported_and_the_core_keeps_working(start, settings, desktop):
    def factory(confirm):
        app = build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url, confirm=confirm,
                        platform="win32", protocol_apps=desktop.protocol_apps())
        original = app.assistant.handle
        app.assistant.handle = lambda text: (_ for _ in ()).throw(RuntimeError("boom")) if text == "explode" \
            else original(text)
        return app
    runner = start(factory)
    next_event(runner, ("ready",))
    event = run(runner, "explode")
    assert event[0] == "error" and "boom" in event[2] and not runner.busy
    assert run(runner, "help")[2].ok


def test_startup_failure_and_missing_ai_packages_are_reported(start, settings, desktop):
    runner = start(lambda confirm: (_ for _ in ()).throw(AviteError("database is locked")))
    assert "could not start: database is locked" in next_event(runner, ("startup_failed",))[1]

    def no_ai(confirm):
        error = ImportError("no llama")
        error.name = "llama_cpp"
        raise error
    runner = start(no_ai, lambda confirm: build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url,
                                                    confirm=confirm, platform="win32"))
    assert "missing package 'llama_cpp'" in next_event(runner, ("warning",))[1]
    assert next_event(runner, ("ready",))[1]["ai"] is False


def test_closing_declines_an_open_confirmation(start, make_app):
    runner = start()
    next_event(runner, ("ready",))
    run(runner, DRAFT)
    runner.submit("approve 1")
    next_event(runner, ("confirm",))
    runner.shutdown()
    assert next_event(runner, ("result",))[2].message.startswith("Not approved")
    assert make_app().approvals.get(1).status is ApprovalStatus.PENDING  # same data dir, reopened


def test_cli_gui_flag():
    assert _parse_args(["--gui"]).gui and not _parse_args([]).gui
    with pytest.raises(SystemExit):
        _parse_args(["--gui", "-c", "help"])


# -- Tk window ---------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def _tk_module_root():
    # One Tk interpreter per test module, as in the product (one per process). Creating a second
    # interpreter in the same process intermittently fails on Windows with "Can't find a usable tk.tcl".
    tk = pytest.importorskip("tkinter")
    root = tk.Tk()
    yield root
    root.destroy()


@pytest.fixture
def tk_root(_tk_module_root):
    yield _tk_module_root
    for child in _tk_module_root.winfo_children():  # a clean window for the next test
        child.destroy()
    _tk_module_root.update()


def pump(root, condition, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached")


def type_and_send(window, text):
    window.entry.insert(0, text)
    window.send()


def test_window_end_to_end_with_approval_dialog(start, tk_root):
    runner = start()
    window = AviteWindow(tk_root, runner)
    pump(tk_root, lambda: window.ready)
    type_and_send(window, DRAFT)
    pump(tk_root, lambda: not window.busy)
    assert "Approval request #1" in window.transcript_text() and window.pending == 1
    seen = {}

    def inspect_then(approved):
        dialog = window.dialog
        seen["focus_is_cancel"] = tk_root.focus_get() == dialog.cancel_button
        seen["prompt"] = dialog.shown_text()
        dialog.top.event_generate("<Return>") if approved is None else dialog.choose(approved)

    tk_root.after(400, lambda: inspect_then(None))  # Enter in the dialog must decline
    window.notebook.select(window.approvals_tab)
    window._refresh_panel("approvals")
    pump(tk_root, lambda: not window.busy)
    window.approvals_tree.selection_set("1")
    window._approve_selected()
    pump(tk_root, lambda: not window.busy)
    assert seen["focus_is_cancel"] and "You declined." in window.transcript_text()
    # the dialog shows the core's exact rendering of the request: payload and the question
    assert "Is Friday still on?" in seen["prompt"] and "Approve request #1 exactly as shown above?" in seen["prompt"]
    assert runner.call(lambda app: app.approvals.get(1).status) is ApprovalStatus.PENDING
    tk_root.after(400, lambda: inspect_then(True))  # only the explicit Confirm button approves
    type_and_send(window, "approve 1")
    pump(tk_root, lambda: not window.busy)
    assert "You confirmed." in window.transcript_text() and "Approved request #1" in window.transcript_text()
    assert window.pending == 0 and "Pending approvals: 0" in window.status.get()


def test_window_stays_responsive_during_a_long_operation(start, settings, desktop, tk_root):
    release, started = threading.Event(), threading.Event()
    runner = start(blocking_factory(settings, desktop, release, started))
    window = AviteWindow(tk_root, runner)
    pump(tk_root, lambda: window.ready)
    type_and_send(window, "slow")
    assert started.wait(5)
    gaps, last = [], time.monotonic()
    for _ in range(40):  # 40 UI iterations while the core is busy
        tk_root.update()
        now = time.monotonic()
        gaps.append(now - last)
        last = now
        time.sleep(0.02)
    assert max(gaps) < 0.5  # the event loop never stalled
    assert window.busy and str(window.send_button["state"]) == "disabled"
    assert str(window.cancel_button["state"]) == "normal"
    window._refresh_status()
    assert window.status.get().startswith("Working")
    window.cancel()
    assert "cannot be stopped" in window.transcript_text()  # no model: cancellation not claimed
    release.set()
    pump(tk_root, lambda: not window.busy)
    assert "slow job finished" in window.transcript_text()


def test_window_reports_startup_failure(start, tk_root):
    runner = start(lambda confirm: (_ for _ in ()).throw(AviteError("database is locked")))
    window = AviteWindow(tk_root, runner)
    pump(tk_root, lambda: "could not start" in window.transcript_text())
    assert not window.ready and str(window.entry["state"]) == "disabled"


def test_memory_panel_confirms_an_unconfirmed_memory(start, tk_root):
    runner = start()
    window = AviteWindow(tk_root, runner)
    pump(tk_root, lambda: window.ready)
    assert [window.notebook.tab(tab, "text") for tab in window.notebook.tabs()] == [
        "Chat", "Memory", "Approvals", "Research", "Backups", "Employment",
    ]
    memory = runner.call(lambda app: app.memory.suggest("A suggested memory").memory)

    window._refresh_panel("memory")
    pump(tk_root, lambda: not window.busy)
    row = window.memory_tree.item(str(memory.id))["values"]
    assert row[2] == "unconfirmed"

    window.memory_tree.selection_set(str(memory.id))
    window._confirm_selected_memory()
    pump(tk_root, lambda: not window.busy and
         window.memory_tree.item(str(memory.id))["values"][2] == "confirmed")
    assert runner.call(lambda app: app.memory.get(memory.id).confirmed)


def test_employment_panel_discovers_and_saves_through_the_shared_core(start, tk_root):
    class LocalSource:
        source_id = "remotive"
        display_name = "Remotive"
        min_interval_seconds = 0
        max_requests_per_day = 4

        def fetch(self):
            return [OpportunityListing(
                source_id="remotive", external_id="gui-1", title="Junior Python Developer",
                company="Example", category="Software Development", work_type="part_time",
                location="Rwanda", salary="$10/hour", description="Flexible Python role.",
                source_url="https://remotive.com/remote-jobs/software-dev/gui-1",
                application_url=None, published_at="2026-11-25",
            )]

    runner = start()
    window = AviteWindow(tk_root, runner)
    pump(tk_root, lambda: window.ready)
    runner.call(lambda app: setattr(app.employment, "sources", (LocalSource(),)))

    window._use_employment_profile_only()
    pump(tk_root, lambda: not window.busy)
    window._discover_employment()
    pump(tk_root, lambda: len(window.employment_tree.get_children()) == 1)

    listing_id = int(window.employment_tree.get_children()[0])
    assert window.employment_tree.item(str(listing_id))["values"][3] == "Junior Python Developer"
    window.employment_tree.selection_set(str(listing_id))
    window._save_selected_employment()
    pump(tk_root, lambda: window.employment_tree.item(str(listing_id))["values"][-1] == "saved")
    assert runner.call(lambda app: app.employment.get_opportunity(listing_id).disposition) == "saved"
    pump(tk_root, lambda: not window.busy)
    window.employment_tree.selection_set(str(listing_id))
    window._show_employment_history()
    pump(tk_root, lambda: not window.busy)
    assert f"Evaluation history for opportunity #{listing_id}" in window.transcript_text(), window.transcript_text()


def test_backup_panel_restore_keeps_existing_confirmation(start, tk_root):
    runner = start()
    window = AviteWindow(tk_root, runner)
    pump(tk_root, lambda: window.ready)
    type_and_send(window, "backup")
    pump(tk_root, lambda: not window.busy)
    backup_id = runner.call(lambda app: app.backups.list()[0].id)

    window._refresh_panel("backups")
    pump(tk_root, lambda: not window.busy)
    assert window.backups_tree.exists(backup_id)
    window.backups_tree.selection_set(backup_id)
    tk_root.after(400, lambda: window.dialog.choose(False))
    window._restore_selected_backup()
    pump(tk_root, lambda: not window.busy)
    assert "Cancelled. Nothing was changed." in window.transcript_text()
