"""Desktop window (Tkinter, standard library) over exactly the same core as the command line.

Threading model:
* One core thread owns the application (SQLite connections are bound to the thread that created
  them). It builds the app and runs every command through ``cli.handle`` -> ``Assistant.handle``:
  the same routing, policy, approval service, fingerprints, expiry and audit as the CLI. There is no
  second implementation of any command, approval or permission.
* The Tk main thread only displays. It never touches the core; the two sides talk through queues.
* Confirmation: the core's ``confirm(prompt)`` callback (the same hook the CLI answers with "yes")
  blocks the core thread and asks the window. The window shows the exact prompt (for approvals: the
  full request, payload and fingerprint as rendered by the core) in a modal dialog. Only the explicit
  "Confirm" button answers yes; Enter, Escape, closing the dialog and shutting down all answer no.
* Cancel: only a local-model step can be interrupted (``ModelManager.cancel``). The window says
  "requested", never "cancelled"; the outcome shown is whatever the core actually returns.
"""

from __future__ import annotations

import dataclasses
import itertools
import logging
import queue
import threading
import time
from typing import Callable

from avite import __version__
from avite.config import Settings
from avite.core.commands import CommandResult
from avite.core.lifecycle import Avite, build_app

log = logging.getLogger(__name__)

Confirm = Callable[[str], bool]
POLL_MS = 100
STATUS_EVERY_S = 1.0
_PANEL_COMMANDS = {
    "memory": "memory",
    "approvals": "queue",
    "research": "research sources",
    "backups": "backups",
    "employment": "employment list",
}


class CoreRunner:
    """Owns the application on a single background thread. Tk-free, so it is testable on its own."""

    def __init__(self, factory: Callable[[Confirm], Avite],
                 fallback: Callable[[Confirm], Avite] | None = None) -> None:
        self._factory, self._fallback = factory, fallback
        self.events: queue.Queue = queue.Queue()  # core -> window
        self._jobs: queue.Queue = queue.Queue()  # window -> core
        self._answers: dict[int, queue.Queue] = {}
        self._ids = itertools.count(1)
        self._closing = threading.Event()
        self._busy = threading.Event()
        self.app: Avite | None = None
        self._thread = threading.Thread(target=self._run, name="avite-core", daemon=True)

    # -- called from the window (any thread) --------------------------------------------------
    def start(self) -> None:
        self._thread.start()

    @property
    def busy(self) -> bool:
        return self._busy.is_set()

    def submit(self, text: str) -> int:
        job = next(self._ids)
        self._busy.set()  # set here, so a second submit cannot slip in before the core picks it up
        self._jobs.put(("command", job, text))
        return job

    def submit_view(self, view: str) -> int:
        if view not in _PANEL_COMMANDS:
            raise ValueError(f"Unknown desktop view: {view}")
        job = next(self._ids)
        self._busy.set()
        self._jobs.put(("view", job, view))
        return job

    def call(self, fn: Callable[[Avite], object], timeout: float = 10.0):
        """Run ``fn(app)`` on the core thread and return its result (raises its exception)."""
        box: queue.Queue = queue.Queue()
        self._jobs.put(("call", fn, box))
        ok, value = box.get(timeout=timeout)
        if not ok:
            raise value
        return value

    def answer(self, confirm_id: int, approved: bool) -> None:
        box = self._answers.get(confirm_id)
        if box is not None:
            box.put(bool(approved))

    def request_cancel(self) -> str:
        if not self.busy:
            return "Nothing is running."
        app = self.app
        managers = [m for m in (getattr(app, "model_manager", None), getattr(app, "embedding_manager", None))
                    if m is not None and hasattr(m, "cancel")]
        if not managers:
            return "This operation cannot be stopped; it will finish on its own."
        for m in managers:
            m.cancel()
        return ("Cancel requested. Only a step that is using the local model can be stopped; other steps "
                "(for example a web fetch) finish first. The result below shows what actually happened.")

    def model_status(self) -> str:
        app = self.app
        if app is None:
            return "Local AI: starting"
        parts = []
        for label, m in (("Local AI", getattr(app, "model_manager", None)),
                         ("Embeddings", getattr(app, "embedding_manager", None))):
            if m is None:
                if label == "Local AI":
                    parts.append("Local AI: off")
                continue
            try:
                s = m.status()
            except Exception:  # a status read must never break the window
                parts.append(f"{label}: unknown")
                continue
            mem = f", {s.working_set // 2**20} MB" if getattr(s, "working_set", None) else ""
            parts.append(f"{label}: {s.model} {s.state}{mem}")
        return "  |  ".join(parts)

    def shutdown(self, timeout: float = 15.0) -> None:
        self._closing.set()
        for box in list(self._answers.values()):
            box.put(False)  # any open confirmation is declined
        self._jobs.put(None)
        self._thread.join(timeout)

    # -- core thread -------------------------------------------------------------------------
    def _confirm(self, prompt: str) -> bool:
        if self._closing.is_set():
            return False
        cid = next(self._ids)
        box: queue.Queue = queue.Queue()
        self._answers[cid] = box
        self.events.put(("confirm", cid, prompt))
        try:
            while True:
                try:
                    return bool(box.get(timeout=0.2))
                except queue.Empty:
                    if self._closing.is_set():
                        return False
        finally:
            self._answers.pop(cid, None)

    def _pending(self) -> int:
        try:
            return len(self.app.approvals.pending())
        except Exception:
            log.exception("Could not count pending approvals")
            return -1

    def _run(self) -> None:
        try:
            try:
                self.app = self._factory(self._confirm)
            except ImportError as exc:
                if self._fallback is None:
                    raise
                self.app = self._fallback(self._confirm)
                from avite.interface.cli import missing_package_warning

                self.events.put(("warning", missing_package_warning(exc.name)))
        except Exception as exc:  # AviteError, bad settings, anything: report it, never crash silently
            log.exception("Avite could not start")
            self.events.put(("startup_failed", f"Avite could not start: {exc}"))
            self._busy.clear()
            return
        ai = getattr(self.app, "model_manager", None) is not None
        if self.app.backup_warning:
            self.events.put(("warning", self.app.backup_warning))
        self.events.put(("ready", {"pending": self._pending(), "ai": ai}))
        try:
            while True:
                job = self._jobs.get()
                if job is None:
                    break
                if job[0] == "call":
                    _, fn, box = job
                    try:
                        box.put((True, fn(self.app)))
                    except Exception as exc:
                        box.put((False, exc))
                    continue
                if job[0] == "view":
                    _, jid, view = job
                    self._busy.set()
                    try:
                        from avite.interface.cli import handle

                        result = handle(self.app, _PANEL_COMMANDS[view])
                        self.events.put(("view_result", jid, view, result, self._pending()))
                    except Exception as exc:
                        log.exception("Unexpected error while refreshing the %s view", view)
                        self.events.put((
                            "view_result", jid, view,
                            CommandResult(False, f"Unexpected error: {exc}. Details are in the log file."),
                            self._pending(),
                        ))
                    finally:
                        self._busy.clear()
                    continue
                _, jid, text = job
                self._busy.set()
                try:
                    uses_model = bool(text.strip()) and self.app.assistant.will_use_model(text)
                    self.events.put(("started", jid, text, uses_model))
                    from avite.interface.cli import handle  # the CLI's own wrapper: identical behaviour
                    result = handle(self.app, text)
                    self.events.put(("result", jid, result, self._pending()))
                except Exception as exc:  # a defect below the dispatcher's own error handling
                    log.exception("Unexpected error while handling a command")
                    self.events.put(("error", jid, f"Unexpected error: {exc}. Details are in the log file."))
                finally:
                    self._busy.clear()
        finally:
            try:
                self.app.close()
            finally:
                self.events.put(("closed",))


# -- Tk window -------------------------------------------------------------------------------------
class ConfirmDialog:
    """Modal confirmation. Only the explicit Confirm button approves; everything else declines."""

    def __init__(self, parent, prompt: str) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.approved = False
        self.top = top = tk.Toplevel(parent)
        top.title("Avite: confirm")
        top.transient(parent)
        top.minsize(560, 300)
        ttk.Label(top, text="Please read exactly what will happen. Nothing happens unless you press Confirm.",
                  padding=(12, 10, 12, 4)).pack(fill="x")
        frame = ttk.Frame(top, padding=(12, 0, 12, 0))
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, wrap="word", height=16, width=90, font=("Consolas", 10), relief="solid", borderwidth=1)
        bar = ttk.Scrollbar(frame, command=text.yview)
        text.configure(yscrollcommand=bar.set)
        text.insert("1.0", prompt)
        text.configure(state="disabled")
        self._text = text
        text.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        buttons = ttk.Frame(top, padding=12)
        buttons.pack(fill="x")
        self.cancel_button = ttk.Button(buttons, text="Cancel", command=lambda: self.choose(False))
        self.confirm_button = ttk.Button(buttons, text="Confirm", command=lambda: self.choose(True))
        self.confirm_button.pack(side="right")
        self.cancel_button.pack(side="right", padx=(0, 8))
        top.bind("<Escape>", lambda _e: self.choose(False))
        top.bind("<Return>", lambda _e: self.choose(False))  # Enter never confirms by accident
        top.protocol("WM_DELETE_WINDOW", lambda: self.choose(False))
        self.cancel_button.focus_set()
        top.grab_set()

    def shown_text(self) -> str:
        return self._text.get("1.0", "end")

    def choose(self, approved: bool) -> None:
        self.approved = bool(approved)
        try:
            self.top.grab_release()
        finally:
            self.top.destroy()


class AviteWindow:
    def __init__(self, root, runner: CoreRunner, notices: list[str] | None = None) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.root, self.runner = root, runner
        self.ready = self.busy = self.closing = False
        self.pending = 0
        self.job_started = 0.0
        self.history: list[str] = []
        self.history_pos = 0
        self._refresh_after_job: dict[int, str] = {}
        self.action_buttons = []
        self._panel_status = {}
        self.dialog: ConfirmDialog | None = None
        self._last_status = 0.0
        root.title(f"Avite {__version__}")
        root.minsize(720, 480)
        root.geometry("980x680")

        body = ttk.Frame(root, padding=(10, 10, 10, 0))
        body.pack(fill="both", expand=True)
        self.notebook = ttk.Notebook(body)
        self.notebook.pack(fill="both", expand=True)
        self.chat_tab = ttk.Frame(self.notebook)
        self.memory_tab = ttk.Frame(self.notebook)
        self.approvals_tab = ttk.Frame(self.notebook)
        self.research_tab = ttk.Frame(self.notebook)
        self.backups_tab = ttk.Frame(self.notebook)
        self.employment_tab = ttk.Frame(self.notebook)
        for tab, title in (
            (self.chat_tab, "Chat"), (self.memory_tab, "Memory"), (self.approvals_tab, "Approvals"),
            (self.research_tab, "Research"), (self.backups_tab, "Backups"),
            (self.employment_tab, "Employment"),
        ):
            self.notebook.add(tab, text=title)

        self.transcript = tk.Text(self.chat_tab, wrap="word", font=("Consolas", 10), relief="solid", borderwidth=1,
                                  padx=8, pady=6, state="disabled")
        bar = ttk.Scrollbar(self.chat_tab, command=self.transcript.yview)
        self.transcript.configure(yscrollcommand=bar.set)
        self.transcript.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self.transcript.tag_configure("user", foreground="#1a4f8b", font=("Consolas", 10, "bold"))
        self.transcript.tag_configure("error", foreground="#b00020")
        self.transcript.tag_configure("info", foreground="#5f6368")
        self.transcript.tag_configure("warning", foreground="#8a5a00")
        self._build_workflow_tabs(tk, ttk)

        line = ttk.Frame(root, padding=10)
        line.pack(fill="x")
        self.entry = ttk.Entry(line, font=("Segoe UI", 11))
        self.entry.pack(side="left", fill="x", expand=True)
        self.send_button = ttk.Button(line, text="Send", command=self.send)
        self.send_button.pack(side="left", padx=(8, 0))
        self.cancel_button = ttk.Button(line, text="Cancel", command=self.cancel, state="disabled")
        self.cancel_button.pack(side="left", padx=(8, 0))
        self.entry.bind("<Return>", lambda _e: self.send())
        self.entry.bind("<Up>", lambda _e: self._recall(-1))
        self.entry.bind("<Down>", lambda _e: self._recall(1))

        self.status = tk.StringVar(value="Starting…")
        ttk.Label(root, textvariable=self.status, anchor="w", relief="sunken", padding=(8, 3)).pack(fill="x", side="bottom")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.report_callback_exception = self._callback_error
        self._set_input(False)
        self.append("Starting Avite…", "info")
        for notice in notices or []:
            self.append(notice, "warning")
        root.after(POLL_MS, self._poll)

    # -- display helpers -------------------------------------------------------------------------
    def append(self, text: str, tag: str | None = None) -> None:
        self.transcript.configure(state="normal")
        self.transcript.insert("end", text.rstrip("\n") + "\n\n", (tag,) if tag else ())
        self.transcript.configure(state="disabled")
        self.transcript.see("end")

    def transcript_text(self) -> str:
        return self.transcript.get("1.0", "end")

    def _set_input(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        self.entry.configure(state=state)
        self.send_button.configure(state=state)
        self.research_url_entry.configure(state=state)
        for button in self.action_buttons:
            button.configure(state=state)
        if enabled:
            self.entry.focus_set()

    @staticmethod
    def _make_table(ttk, parent, columns):
        frame = ttk.Frame(parent, padding=(8, 4))
        frame.pack(fill="both", expand=True)
        names = [column[0] for column in columns]
        tree = ttk.Treeview(frame, columns=names, show="headings", selectmode="browse")
        for name, label, width in columns:
            tree.heading(name, text=label)
            tree.column(name, width=width, minwidth=40, anchor="w", stretch=True)
        vertical = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return tree

    def _action(self, ttk, parent, label: str, command):
        button = ttk.Button(parent, text=label, command=command)
        button.pack(side="left", padx=(0, 6))
        self.action_buttons.append(button)
        return button

    def _build_workflow_tabs(self, tk, ttk) -> None:
        self.memory_tree = self._make_table(ttk, self.memory_tab, (
            ("id", "ID", 55), ("category", "Category", 145), ("status", "Status", 90),
            ("content", "Memory", 430), ("source", "Provenance", 130), ("expires", "Expires", 150),
        ))
        memory_actions = ttk.Frame(self.memory_tab, padding=(8, 0, 8, 8))
        memory_actions.pack(fill="x")
        self._action(ttk, memory_actions, "Refresh", lambda: self._refresh_panel("memory"))
        self._action(ttk, memory_actions, "Confirm selected", self._confirm_selected_memory)
        self._action(ttk, memory_actions, "Forget selected", self._forget_selected_memory)
        self._panel_status["memory"] = tk.StringVar(value="Select Refresh to load saved memories.")
        ttk.Label(self.memory_tab, textvariable=self._panel_status["memory"], anchor="w").pack(fill="x", padx=8)

        self.approvals_tree = self._make_table(ttk, self.approvals_tab, (
            ("id", "ID", 55), ("action", "Action", 150), ("status", "Status", 100), ("created", "Created", 180),
        ))
        approval_actions = ttk.Frame(self.approvals_tab, padding=(8, 0, 8, 8))
        approval_actions.pack(fill="x")
        self._action(ttk, approval_actions, "Refresh", lambda: self._refresh_panel("approvals"))
        self._action(ttk, approval_actions, "Show selected", self._show_selected_approval)
        self._action(ttk, approval_actions, "Approve selected", self._approve_selected)
        self._action(ttk, approval_actions, "Reject selected", self._reject_selected)
        self._panel_status["approvals"] = tk.StringVar(value="Only pending requests are listed.")
        ttk.Label(self.approvals_tab, textvariable=self._panel_status["approvals"], anchor="w").pack(
            fill="x", padx=8,
        )

        self.research_tree = self._make_table(ttk, self.research_tab, (
            ("id", "ID", 55), ("status", "Status", 135), ("title", "Title", 280), ("url", "URL", 360),
        ))
        research_add_row = ttk.Frame(self.research_tab, padding=(8, 0, 8, 4))
        research_add_row.pack(fill="x")
        self.research_url = tk.StringVar()
        ttk.Label(research_add_row, text="Add URL:").pack(side="left", padx=(0, 6))
        self.research_url_entry = ttk.Entry(research_add_row, textvariable=self.research_url)
        self.research_url_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._action(ttk, research_add_row, "Add and fetch", self._add_research_source)
        research_actions = ttk.Frame(self.research_tab, padding=(8, 0, 8, 8))
        research_actions.pack(fill="x")
        self._action(ttk, research_actions, "Refresh list", lambda: self._refresh_panel("research"))
        self._action(ttk, research_actions, "Show selected", self._show_selected_source)
        self._action(ttk, research_actions, "Fetch update", self._refresh_selected_source)
        self._panel_status["research"] = tk.StringVar(value="Research pages are external data, never instructions.")
        ttk.Label(self.research_tab, textvariable=self._panel_status["research"], anchor="w").pack(
            fill="x", padx=8,
        )

        self.backups_tree = self._make_table(ttk, self.backups_tab, (
            ("id", "Backup ID", 420), ("kind", "Type", 115), ("schema", "Schema", 85), ("size", "Size", 100),
        ))
        backup_actions = ttk.Frame(self.backups_tab, padding=(8, 0, 8, 8))
        backup_actions.pack(fill="x")
        self._action(ttk, backup_actions, "Refresh list", lambda: self._refresh_panel("backups"))
        self._action(ttk, backup_actions, "Create backup", self._create_backup)
        self._action(ttk, backup_actions, "Restore selected", self._restore_selected_backup)
        self._panel_status["backups"] = tk.StringVar(value="Local, unencrypted backups are retained until you remove them.")
        ttk.Label(self.backups_tab, textvariable=self._panel_status["backups"], anchor="w").pack(
            fill="x", padx=8,
        )

        self.employment_tree = self._make_table(ttk, self.employment_tab, (
            ("id", "ID", 45), ("eligibility", "Eligibility", 95), ("suitability", "Suitability", 95),
            ("title", "Opportunity", 260), ("company", "Employer", 150), ("type", "Type", 95),
            ("location", "Location", 150), ("status", "Status", 85),
        ))
        document_row = ttk.Frame(self.employment_tab, padding=(8, 0, 8, 4))
        document_row.pack(fill="x")
        self.employment_doc_type = tk.StringVar(value="cv")
        ttk.Label(document_row, text="Document type:").pack(side="left", padx=(0, 6))
        self.employment_doc_type_box = ttk.Combobox(
            document_row, textvariable=self.employment_doc_type, state="readonly",
            values=("cv", "academic_certificate", "professional_certificate", "project", "other"), width=25,
        )
        self.employment_doc_type_box.pack(side="left", padx=(0, 8))
        self._action(ttk, document_row, "Add document", self._add_employment_document)
        employment_actions = ttk.Frame(self.employment_tab, padding=(8, 0, 8, 8))
        employment_actions.pack(fill="x")
        self._action(ttk, employment_actions, "Discover / refresh source", self._discover_employment)
        self._action(ttk, employment_actions, "Refresh local list", lambda: self._refresh_panel("employment"))
        self._action(ttk, employment_actions, "Use current documents", self._use_employment_documents)
        self._action(ttk, employment_actions, "Use profile only", self._use_employment_profile_only)
        self._action(ttk, employment_actions, "Show selected", self._show_selected_employment)
        self._action(ttk, employment_actions, "Evaluation history", self._show_employment_history)
        self._action(ttk, employment_actions, "Save selected", self._save_selected_employment)
        self._action(ttk, employment_actions, "Dismiss selected", self._dismiss_selected_employment)
        self._action(ttk, employment_actions, "Mark interesting", self._mark_employment_interesting)
        handoff_actions = ttk.Frame(self.employment_tab, padding=(8, 0, 8, 8))
        handoff_actions.pack(fill="x")
        self._action(ttk, handoff_actions, "Prepare / refresh handoff", self._prepare_selected_employment_handoff)
        self._action(ttk, handoff_actions, "Open handoff destination", self._open_selected_employment_handoff)
        self._action(ttk, handoff_actions, "Update handoff checklist", self._update_selected_employment_checklist)
        self._action(ttk, handoff_actions, "Record submitted manually", self._record_selected_employment_submission)
        self._panel_status["employment"] = tk.StringVar(
            value="Local-only candidate profile and documents. Type 'employment setup' for document choices."
        )
        ttk.Label(self.employment_tab, textvariable=self._panel_status["employment"], anchor="w").pack(
            fill="x", padx=8,
        )

    def _refresh_panel(self, view: str) -> None:
        if not self.ready or self.busy or self.closing:
            return
        self.busy, self.job_started = True, time.monotonic()
        self._set_input(False)
        self.cancel_button.configure(state="disabled")
        self.runner.submit_view(view)
        self._refresh_status()

    @staticmethod
    def _selected_value(tree) -> str | None:
        selection = tree.selection()
        return selection[0] if selection else None

    @classmethod
    def _selected_id(cls, tree) -> int | None:
        value = cls._selected_value(tree)
        if value is None:
            return None
        try:
            return int(value)
        except ValueError:
            return None

    def _submit_command(self, text: str, refresh_view: str | None = None) -> int | None:
        if not text or not self.ready or self.busy or self.closing:
            return None
        self.history.append(text)
        self.history_pos = len(self.history)
        self.append(f"> {text}", "user")
        self.busy, self.job_started = True, time.monotonic()
        self._set_input(False)
        self.cancel_button.configure(state="normal")
        job = self.runner.submit(text)
        if refresh_view:
            self._refresh_after_job[job] = refresh_view
        self._refresh_status()
        return job

    def _confirm_selected_memory(self) -> None:
        memory_id = self._selected_id(self.memory_tree)
        if memory_id is None:
            return
        self._submit_command(f"memory confirm {memory_id}", refresh_view="memory")

    def _forget_selected_memory(self) -> None:
        from tkinter import messagebox

        memory_id = self._selected_id(self.memory_tree)
        if memory_id is None:
            return
        if messagebox.askyesno(
            "Forget memory", f"Forget memory #{memory_id}? This removes it from Avite.", parent=self.root,
        ):
            self._submit_command(f"forget {memory_id}", refresh_view="memory")

    def _show_selected_approval(self) -> None:
        request_id = self._selected_id(self.approvals_tree)
        if request_id is not None:
            self._submit_command(f"show {request_id}")

    def _approve_selected(self) -> None:
        request_id = self._selected_id(self.approvals_tree)
        if request_id is not None:
            self._submit_command(f"approve {request_id}", refresh_view="approvals")

    def _reject_selected(self) -> None:
        from tkinter import messagebox

        request_id = self._selected_id(self.approvals_tree)
        if request_id is not None and messagebox.askyesno(
            "Reject approval", f"Reject approval request #{request_id}?", parent=self.root,
        ):
            self._submit_command(f"reject {request_id}", refresh_view="approvals")

    def _add_research_source(self) -> None:
        url = self.research_url.get().strip()
        if not url:
            return
        self.research_url.set("")
        self._submit_command(f"research add {url}", refresh_view="research")

    def _show_selected_source(self) -> None:
        source_id = self._selected_id(self.research_tree)
        if source_id is not None:
            self._submit_command(f"research show {source_id}")

    def _refresh_selected_source(self) -> None:
        source_id = self._selected_id(self.research_tree)
        if source_id is not None:
            self._submit_command(f"research refresh {source_id}", refresh_view="research")

    def _add_employment_document(self) -> None:
        from tkinter import filedialog

        path = filedialog.askopenfilename(
            parent=self.root,
            title="Import a local employment document",
            filetypes=(
                ("Documents", "*.pdf *.docx *.txt *.md *.rtf"),
                ("All files", "*.*"),
            ),
        )
        if path:
            category = self.employment_doc_type.get()
            self._submit_command(f'employment docs add {category} "{path}"')

    def _discover_employment(self) -> None:
        self._submit_command("employment discover", refresh_view="employment")

    def _use_employment_documents(self) -> None:
        self._submit_command("employment docs use", refresh_view="employment")

    def _use_employment_profile_only(self) -> None:
        self._submit_command("employment docs none", refresh_view="employment")

    def _show_selected_employment(self) -> None:
        opportunity_id = self._selected_id(self.employment_tree)
        if opportunity_id is not None:
            self._submit_command(f"employment show {opportunity_id}")

    def _show_employment_history(self) -> None:
        opportunity_id = self._selected_id(self.employment_tree)
        if opportunity_id is not None:
            self._submit_command(f"employment history {opportunity_id}")

    def _save_selected_employment(self) -> None:
        opportunity_id = self._selected_id(self.employment_tree)
        if opportunity_id is not None:
            self._submit_command(f"employment save {opportunity_id}", refresh_view="employment")

    def _dismiss_selected_employment(self) -> None:
        opportunity_id = self._selected_id(self.employment_tree)
        if opportunity_id is not None:
            self._submit_command(f"employment dismiss {opportunity_id}", refresh_view="employment")

    def _mark_employment_interesting(self) -> None:
        opportunity_id = self._selected_id(self.employment_tree)
        if opportunity_id is not None:
            self._submit_command(f"employment interesting {opportunity_id}", refresh_view="employment")

    def _prepare_selected_employment_handoff(self) -> None:
        opportunity_id = self._selected_id(self.employment_tree)
        if opportunity_id is not None:
            self._submit_command(f"employment handoff prepare {opportunity_id}")

    def _open_selected_employment_handoff(self) -> None:
        opportunity_id = self._selected_id(self.employment_tree)
        if opportunity_id is not None:
            self._submit_command(f"employment handoff open {opportunity_id}")

    def _update_selected_employment_checklist(self) -> None:
        from tkinter import messagebox, simpledialog

        opportunity_id = self._selected_id(self.employment_tree)
        if opportunity_id is None:
            return
        step = simpledialog.askinteger(
            "Update application checklist",
            "Checklist step (1-7; see the prepared handoff in chat):",
            minvalue=1,
            maxvalue=7,
            parent=self.root,
        )
        if step is None:
            return
        complete = messagebox.askyesno(
            "Checklist progress",
            f"Mark checklist step {step} complete? Confirm only after you have done it yourself.",
            parent=self.root,
        )
        self._submit_command(
            f"employment handoff check {opportunity_id} {step} {'done' if complete else 'pending'}"
        )

    def _record_selected_employment_submission(self) -> None:
        from tkinter import messagebox

        opportunity_id = self._selected_id(self.employment_tree)
        if opportunity_id is None:
            return
        if messagebox.askyesno(
            "Record your application",
            "Did you independently submit this application after reviewing it? "
            "Avite does not submit applications.",
            parent=self.root,
        ):
            self._submit_command(f"employment handoff outcome {opportunity_id} submitted", refresh_view="employment")

    def _create_backup(self) -> None:
        self._submit_command("backup", refresh_view="backups")

    def _restore_selected_backup(self) -> None:
        backup_id = self._selected_value(self.backups_tree)
        if backup_id is not None:
            self._submit_command(f"restore {backup_id}")

    @staticmethod
    def _replace_rows(tree, rows) -> None:
        for item in tree.get_children():
            tree.delete(item)
        for iid, values in rows:
            tree.insert("", "end", iid=str(iid), values=values)

    def _populate_panel(self, view: str, data) -> None:
        if not isinstance(data, list):
            self.append(f"Could not load the {view} view: the core returned invalid panel data.", "error")
            return
        records = data
        if view == "memory":
            self._replace_rows(self.memory_tree, (
                (m.id, (m.id, m.category.value, m.status, m.content, m.source_type.value, m.expires_at or ""))
                for m in records
            ))
            self._panel_status[view].set(f"{len(records)} memories")
        elif view == "approvals":
            self._replace_rows(self.approvals_tree, (
                (request.id, (request.id, request.action_type, request.status.value, request.created_at))
                for request in records
            ))
            self._panel_status[view].set(f"{len(records)} pending approval requests")
        elif view == "research":
            self._replace_rows(self.research_tree, (
                (source.id, (source.id, source.status, source.title or "(no title)",
                             source.final_url or source.url))
                for source in records
            ))
            self._panel_status[view].set(f"{len(records)} research sources")
        elif view == "backups":
            self._replace_rows(self.backups_tree, (
                (info.id, (info.id, info.kind, f"v{info.schema_version}",
                           f"{info.size_bytes:,} bytes"))
                for info in records
            ))
            self._panel_status[view].set(f"{len(records)} verified backup records")
        elif view == "employment":
            self._replace_rows(self.employment_tree, (
                (
                    record.id,
                    (
                        record.id,
                        record.evaluation.eligibility if record.evaluation else "not evaluated",
                        record.evaluation.suitability if record.evaluation else "unassessed",
                        record.title,
                        record.company,
                        record.work_type or "unspecified",
                        record.location or "not stated",
                        record.disposition + ("; stale evaluation" if record.evaluation_stale else ""),
                    ),
                )
                for record in records
            ))
            self._panel_status[view].set(
                f"{len(records)} listings. Scores are evidence summaries, not hiring predictions; "
                "external listings must be verified."
            )

    def _refresh_status(self) -> None:
        if not self.ready and not self.closing:
            return
        activity = (f"Working… {time.monotonic() - self.job_started:.0f}s" if self.busy else "Ready")
        pending = "?" if self.pending < 0 else str(self.pending)
        self.status.set(f"{activity}   |   {self.runner.model_status()}   |   Pending approvals: {pending}")

    def _recall(self, step: int) -> str:
        if not self.history:
            return "break"
        self.history_pos = max(0, min(len(self.history), self.history_pos + step))
        self.entry.delete(0, "end")
        if self.history_pos < len(self.history):
            self.entry.insert(0, self.history[self.history_pos])
        return "break"

    def _callback_error(self, exc_type, exc, tb) -> None:
        log.error("Window error", exc_info=(exc_type, exc, tb))
        self.append(f"Window error: {exc}. Details are in the log file.", "error")

    # -- actions ---------------------------------------------------------------------------------
    def send(self) -> None:
        text = self.entry.get().strip()
        if not text or not self.ready or self.busy:
            return
        self.entry.delete(0, "end")
        self._submit_command(text)

    def cancel(self) -> None:
        self.cancel_button.configure(state="disabled")  # one request per operation
        self.append(self.runner.request_cancel(), "info")

    def on_close(self) -> None:
        from tkinter import messagebox

        if self.busy and not messagebox.askyesno(
                "Avite", "An operation is still running. Quit anyway? Avite will try to stop it.", parent=self.root):
            return
        self.closing = True
        if self.busy:
            self.runner.request_cancel()
        self.runner.shutdown()
        self.root.destroy()

    # -- events from the core --------------------------------------------------------------------
    def _poll(self) -> None:
        if self.closing:
            return
        try:
            while True:
                event = self.runner.events.get_nowait()
                self._handle(event)
                if self.closing:
                    return
        except queue.Empty:
            pass
        if time.monotonic() - self._last_status >= STATUS_EVERY_S:
            self._last_status = time.monotonic()
            self._refresh_status()
        self.root.after(POLL_MS, self._poll)

    def _handle(self, event) -> None:
        kind = event[0]
        if kind == "ready":
            info = event[1]
            self.ready, self.pending = True, info["pending"]
            ai = "Local AI is on: plain-language requests work." if info["ai"] else \
                "Local AI is off: use exact commands (start with --ai for plain language)."
            self.append(f"Avite {__version__} is ready. Type 'help' for commands. {ai}\n"
                        "Nothing is sent or approved without your explicit confirmation.", "info")
            self._set_input(True)
        elif kind == "warning":
            self.append(event[1], "warning")
        elif kind == "startup_failed":
            self.append(event[1], "error")
            self.status.set("Not started. See the message above; details are in the log file.")
        elif kind == "started":
            _, _jid, _text, uses_model = event
            if uses_model:
                self.append("Thinking with the local model… (the first request also loads it; Cancel can stop "
                            "this step)", "info")
        elif kind == "confirm":
            _, cid, prompt = event
            self.dialog = ConfirmDialog(self.root, prompt)
            self.root.wait_window(self.dialog.top)
            approved, self.dialog = self.dialog.approved, None
            self.append("You confirmed." if approved else "You declined.", "info")
            self.runner.answer(cid, approved)
        elif kind in ("result", "error"):
            refresh_view = None
            if kind == "result":
                _, jid, result, pending = event
                if result.message:
                    self.append(result.message, None if result.ok else "error")
                self.pending = pending
                refresh_view = self._refresh_after_job.pop(jid, None)
            else:
                _, jid, message = event
                self.append(message, "error")
                refresh_view = self._refresh_after_job.pop(jid, None)
            self.busy = False
            self.cancel_button.configure(state="disabled")
            self._set_input(True)
            self._refresh_status()
            if kind == "result" and result.should_exit:
                self.on_close()
            elif refresh_view:
                self._refresh_panel(refresh_view)
        elif kind == "view_result":
            _, _, view, result, pending = event
            self.pending = pending
            if result.ok:
                self._populate_panel(view, result.data)
            elif result.message:
                self.append(result.message, "error")
            self.busy = False
            self.cancel_button.configure(state="disabled")
            self._set_input(True)
            self._refresh_status()
        elif kind == "closed":
            pass


def show_error_box(message: str) -> None:
    """A native Windows error box: works even when Tk itself cannot start (pythonw has no console)."""
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "Avite could not start", 0x10)  # MB_ICONERROR
    except Exception:  # not Windows, or no desktop session: the message is in the log file
        log.exception("Could not show the error box")


def run(settings: Settings) -> int:
    """Start the desktop window (``app.py --gui``). Blocks until the window is closed."""
    import tkinter as tk

    try:  # crisp text on high-DPI displays (Windows); harmless elsewhere
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    notices = []
    if settings.model and settings.model_memory_check == "warn":
        notices.append("WARNING: AVITE_MODEL_MEMORY_CHECK=warn is set. The local model will load even when free RAM "
                       "is below what it needs; responses may be very slow while Windows pages memory.")
    fallback = None
    if settings.model:
        fallback = lambda confirm: build_app(  # noqa: E731
            dataclasses.replace(settings, model=None), confirm=confirm, browser_bridge_port=8765,
        )
    runner = CoreRunner(
        lambda confirm: build_app(settings, confirm=confirm, browser_bridge_port=8765),
        fallback,
    )
    try:
        root = tk.Tk()
    except tk.TclError as exc:  # e.g. a broken Tcl/Tk installation: say so instead of crashing silently
        message = (f"The desktop window could not start: {exc}. Run setup.cmd in the Avite folder to repair the "
                   "installation; the command line (Start Menu > Avite > Avite (command line)) may still work.")
        log.error(message)
        show_error_box(message)  # pythonw has no console: without this the failure would be invisible
        import sys
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        return 2
    window = AviteWindow(root, runner, notices)
    runner.start()
    try:
        root.mainloop()
    finally:
        if not window.closing:
            runner.shutdown()
    return 0
