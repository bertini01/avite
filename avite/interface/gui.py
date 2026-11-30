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
        self.dialog: ConfirmDialog | None = None
        self._last_status = 0.0
        root.title(f"Avite {__version__}")
        root.minsize(720, 480)
        root.geometry("980x680")

        body = ttk.Frame(root, padding=(10, 10, 10, 0))
        body.pack(fill="both", expand=True)
        self.transcript = tk.Text(body, wrap="word", font=("Consolas", 10), relief="solid", borderwidth=1,
                                  padx=8, pady=6, state="disabled")
        bar = ttk.Scrollbar(body, command=self.transcript.yview)
        self.transcript.configure(yscrollcommand=bar.set)
        self.transcript.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self.transcript.tag_configure("user", foreground="#1a4f8b", font=("Consolas", 10, "bold"))
        self.transcript.tag_configure("error", foreground="#b00020")
        self.transcript.tag_configure("info", foreground="#5f6368")
        self.transcript.tag_configure("warning", foreground="#8a5a00")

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
        if enabled:
            self.entry.focus_set()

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
        self.history.append(text)
        self.history_pos = len(self.history)
        self.append(f"> {text}", "user")
        self.busy, self.job_started = True, time.monotonic()
        self._set_input(False)
        self.cancel_button.configure(state="normal")
        self.runner.submit(text)
        self._refresh_status()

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
            if kind == "result":
                _, _jid, result, pending = event
                if result.message:
                    self.append(result.message, None if result.ok else "error")
                self.pending = pending
            else:
                self.append(event[2], "error")
            self.busy = False
            self.cancel_button.configure(state="disabled")
            self._set_input(True)
            self._refresh_status()
            if kind == "result" and result.should_exit:
                self.on_close()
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
        fallback = lambda confirm: build_app(dataclasses.replace(settings, model=None), confirm=confirm)  # noqa: E731
    runner = CoreRunner(lambda confirm: build_app(settings, confirm=confirm), fallback)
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
