"""Assistant: the front door for user input.

    exact command?  -> Dispatcher (unchanged deterministic path; the model is never consulted)
    anything else   -> Interpreter (local model) -> Proposal -> policy-governed execution

Execution rules for a model proposal (deterministic, not up to the model):
* clarify / unsupported: shown to the user, nothing runs.
* Intents the policy permits for Origin.MODEL (read-only queries, preparing a
  draft that lands in the approval queue) run as Origin.MODEL.
* Intents restricted to the user (open, remember, forget, edit) run only after
  the user confirms the exact deterministic command; they then run as
  Origin.USER, exactly as if typed.
* Approve/reject/exit can never come from a proposal.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from typing import TYPE_CHECKING

from avite.core.commands import CommandResult, Intent, Origin
from avite.core.dispatcher import Confirm, Dispatcher, deny_all
from avite.errors import AviteError

if TYPE_CHECKING:
    from avite.intelligence.interpreter import Interpreter, Turn

log = logging.getLogger(__name__)

NEVER_FROM_MODEL = {Intent.APPROVE, Intent.REJECT, Intent.EXIT}
# Malformed commands with these verbs get the usage message, not interpretation:
# measured on qwen2.5-1.5b, "approve request 1" was mapped to "open calculator".
DETERMINISTIC_ONLY_VERBS = {"approve", "reject"}
CONTEXT_TURNS = 4


class Assistant:
    def __init__(self, dispatcher: Dispatcher, interpreter: "Interpreter | None" = None,
                 confirm: Confirm = deny_all) -> None:
        self.dispatcher = dispatcher
        self.interpreter = interpreter
        self.confirm = confirm
        self.recent: deque["Turn"] = deque(maxlen=CONTEXT_TURNS)  # session only, never persisted

    def will_use_model(self, text: str) -> bool:
        return self.interpreter is not None and not self._is_exact(text)

    def handle(self, text: str) -> CommandResult:
        if self.interpreter is None:
            result = self.dispatcher.handle(text, Origin.USER)
            if self.dispatcher.router.parse(text).intent is Intent.UNKNOWN:
                return CommandResult(False, result.message + " (Natural-language requests need the local AI: start Avite with --ai.)")
            return result
        if self._is_exact(text):
            return self.dispatcher.handle(text, Origin.USER)
        return self._natural_language(text)

    def _is_exact(self, text: str) -> bool:
        """An exact command bypasses the model entirely. 'open the calculator
        please' starts with a command word but is not exact: it goes to the
        interpreter instead of failing as an unknown application."""
        command = self.dispatcher.router.parse(text)
        if command.intent is Intent.INVALID and _verb(text) in DETERMINISTIC_ONLY_VERBS:
            return True  # "approve request 1": show the exact usage, never ask the model
        if command.intent in (Intent.UNKNOWN, Intent.INVALID):
            return False
        if command.intent is Intent.OPEN_APP:
            return self.dispatcher.launcher.resolve(command.args["app"]) is not None
        return True

    def _natural_language(self, text: str) -> CommandResult:
        from avite.intelligence.interpreter import PendingSummary, Turn

        audit = self.dispatcher.audit
        started = time.perf_counter()
        pending = [
            PendingSummary(r.id, p.get("to", ""), p.get("subject", ""))
            for r in self.dispatcher.approvals.pending()
            for p in [self.dispatcher.approvals.payload_of(r)]
        ]
        try:
            proposal = self.interpreter.interpret(text, pending=pending, recent=list(self.recent))
        except AviteError as exc:
            audit.record("assistant.interpret", origin=Origin.MODEL, outcome="failed",
                         details={"error": type(exc).__name__, "input_chars": len(text)})
            return CommandResult(False, f"{exc}\nExact commands still work; type 'help'.")
        # Privacy: the user's words are not written to the audit log.
        details = {"action": proposal.interpretation.action, "confidence": proposal.interpretation.confidence,
                   "model": self.interpreter.manager.spec.key, "seconds": round(time.perf_counter() - started, 2),
                   "input_chars": len(text)}

        if proposal.kind != "command":
            audit.record("assistant.interpret", origin=Origin.MODEL, outcome=proposal.kind, details=details)
            self.recent.append(Turn(text, f"{proposal.kind}: {proposal.message}"))
            return CommandResult(proposal.kind == "clarify", proposal.message)

        command = proposal.command
        if command.intent in NEVER_FROM_MODEL:  # unreachable via the schema; enforced anyway
            audit.record("assistant.interpret", origin=Origin.MODEL, outcome="blocked", details=details)
            return CommandResult(False, "That has to be typed as an exact command.")

        shown = f"Interpreted as: {_shown(proposal.command_text)}"
        if self.dispatcher.policy.evaluate(command, Origin.MODEL).allowed:
            audit.record("assistant.interpret", origin=Origin.MODEL, outcome="proposed", details=details)
            result = self.dispatcher.handle(proposal.command_text, Origin.MODEL)
        else:
            audit.record("assistant.interpret", origin=Origin.MODEL, outcome="needs_confirmation", details=details)
            if not self.confirm(f"{shown}\nRun this command?"):
                self.recent.append(Turn(text, f"declined: {proposal.command_text}"))
                return CommandResult(False, "Cancelled. Nothing was done.")
            result = self.dispatcher.handle(proposal.command_text, Origin.USER)
        self.recent.append(Turn(text, f"ran: {proposal.command_text}" if result.ok else f"failed: {proposal.command_text}"))
        return CommandResult(result.ok, f"{shown}\n{result.message}", result.should_exit, result.data, result.audit_details)


def _verb(text: str) -> str:
    parts = text.split(None, 1)
    return parts[0].lower() if parts else ""


def _shown(command_text: str) -> str:
    return command_text.replace("\\n", "\n    ") if len(command_text) < 400 else command_text[:400] + "..."
