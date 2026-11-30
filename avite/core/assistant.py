"""Assistant: the front door for user input.

    exact command?          -> Dispatcher (unchanged deterministic path; the model is never consulted)
    recognized phrasing?    -> PhraseRecognizer (deterministic, M1) -> exact command -> same path;
                               writes are shown and confirmed first; works without the model
    anything else           -> Interpreter (local model) -> Proposal -> policy-governed execution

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
import re
import time
from collections import deque
from typing import TYPE_CHECKING

from avite.core.commands import CommandResult, Intent, Origin
from avite.core.dispatcher import Confirm, Dispatcher, deny_all
from avite.core.phrases import PhraseMatch, PhraseRecognizer
from avite.errors import AviteError
from avite.memory.personal import MemoryUpdateProposal

if TYPE_CHECKING:
    from avite.intelligence.interpreter import Interpreter, Turn

log = logging.getLogger(__name__)

NEVER_FROM_MODEL = {Intent.APPROVE, Intent.REJECT, Intent.EXIT}
# Recognized phrasings that only read run directly; everything else (writes) is shown and confirmed first.
PHRASE_READ_ONLY = {Intent.LIST_MEMORY, Intent.QUEUE, Intent.SHOW}
# Malformed commands with these verbs get the usage message, not interpretation:
# measured on qwen2.5-1.5b, "approve request 1" was mapped to "open calculator".
DETERMINISTIC_ONLY_VERBS = {"approve", "reject"}
CONTEXT_TURNS = 4


class Assistant:
    def __init__(self, dispatcher: Dispatcher, interpreter: "Interpreter | None" = None,
                 confirm: Confirm = deny_all, composer=None, phrases: PhraseRecognizer | None = None) -> None:
        self.dispatcher = dispatcher
        self.interpreter = interpreter
        self.composer = composer
        self.confirm = confirm
        self.phrases = phrases if phrases is not None else PhraseRecognizer(
            dispatcher.router, resolve_app=dispatcher.launcher.resolve, is_site=dispatcher.web.has_site)
        self.recent: deque["Turn"] = deque(maxlen=CONTEXT_TURNS)  # session only, never persisted

    def will_use_model(self, text: str) -> bool:
        return (self.interpreter is not None and not self._is_exact(text)
                and self.phrases.recognize(text) is None)

    def handle(self, text: str) -> CommandResult:
        if self.interpreter is not None and _mentions_approval(text) \
                and self.dispatcher.router.parse(text).intent not in (Intent.APPROVE, Intent.REJECT):
            return CommandResult(False, "Approvals are never interpreted. Type exactly 'approve <id>' or "
                                        "'reject <id>' (see 'queue').")
        if self._is_exact(text):
            return self.dispatcher.handle(text, Origin.USER)
        phrase = self.phrases.recognize(text)
        if phrase is not None:
            return self._phrase(text, phrase)
        if self.interpreter is None:
            result = self.dispatcher.handle(text, Origin.USER)
            if self.dispatcher.router.parse(text).intent is Intent.UNKNOWN:
                return CommandResult(False, result.message + " (Natural-language requests need the local AI: start Avite with --ai.)")
            return result
        return self._natural_language(text)

    def _phrase(self, text: str, match: PhraseMatch) -> CommandResult:
        """A deterministically recognized phrasing (no model). Reads run; writes are shown and confirmed."""
        audit = self.dispatcher.audit
        details = {"rule": match.rule, "input_chars": len(text)}  # privacy: never the user's words
        if match.kind != "command":
            audit.record("assistant.phrase", origin=Origin.USER, outcome=match.kind, details=details)
            self._remember_turn(text, f"{match.kind}: {match.message}")
            return CommandResult(match.kind == "clarify", match.message)
        command = self.dispatcher.router.parse(match.command_text)
        if command.intent in NEVER_FROM_MODEL or command.intent is not match.intent:  # enforced again
            audit.record("assistant.phrase", origin=Origin.USER, outcome="blocked", details=details)
            return CommandResult(False, "That has to be typed as an exact command.")
        details["intent"] = command.intent.value
        shown = f"Interpreted as: {_shown(match.command_text)}"
        if command.intent is Intent.MEMORY_PROPOSE:
            audit.record("assistant.phrase", origin=Origin.USER, outcome="proposed_update", details=details)
            proposal_result = self.dispatcher.handle(match.command_text, Origin.USER)
            proposal = proposal_result.data
            if not proposal_result.ok or not isinstance(proposal, MemoryUpdateProposal):
                return proposal_result
            if proposal.outcome != "conflict":
                return CommandResult(True, proposal.message, data=proposal)
            if proposal.memory is None or proposal.fingerprint is None or proposal.new_content is None:
                return CommandResult(False, "This memory update proposal is incomplete. Nothing was changed.")
            prompt = f"Review this exact memory correction before applying it:\n{proposal.message}\nApply this update?"
            if not self.confirm(prompt):
                self._remember_turn(text, "declined memory correction")
                return CommandResult(False, "Cancelled. Nothing was changed.")
            revise_text = f"memory revise {proposal.memory.id} {proposal.fingerprint} {proposal.new_content}"
            result = self.dispatcher.handle(revise_text, Origin.USER)
            self._remember_turn(text, "memory correction applied" if result.ok else "memory correction failed")
            return CommandResult(result.ok, f"{proposal.message}\n{result.message}", data=result.data,
                                 audit_details=result.audit_details)
        if self._phrase_needs_confirmation(command):
            audit.record("assistant.phrase", origin=Origin.USER, outcome="needs_confirmation", details=details)
            if not self.confirm(f"{shown}\nRun this command?"):
                self._remember_turn(text, f"declined: {match.command_text}")
                return CommandResult(False, "Cancelled. Nothing was done.")
        else:
            audit.record("assistant.phrase", origin=Origin.USER, outcome="recognized", details=details)
        result = self.dispatcher.handle(match.command_text, Origin.USER)
        self._remember_turn(text, f"ran: {match.command_text}" if result.ok else f"failed: {match.command_text}")
        return CommandResult(result.ok, f"{shown}\n{result.message}", result.should_exit, result.data,
                             result.audit_details)

    @staticmethod
    def _phrase_needs_confirmation(command) -> bool:
        if command.intent in PHRASE_READ_ONLY:
            return False
        if command.intent is Intent.OPEN_APP:
            return False  # allowlisted app named by the user (PO decision: explicit opens run)
        if command.intent is Intent.OPEN_WEBSITE and "site" in command.args:
            return False  # catalog site named by the user; any other address is confirmed
        return True

    def _remember_turn(self, text: str, outcome: str) -> None:
        if self.interpreter is not None:
            from avite.intelligence.interpreter import Turn

            self.recent.append(Turn(text, outcome))

    def _is_exact(self, text: str) -> bool:
        """An exact command bypasses the model entirely. 'open the calculator
        please' starts with a command word but is not exact: it goes to the
        interpreter instead of failing as an unknown application."""
        command = self.dispatcher.router.parse(text)
        if _mentions_approval(text):
            return True  # "approve request 1", "yes approve it": exact usage only, never the model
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

        notes: list[str] = []
        if proposal.kind == "compose":
            try:
                proposal, notes = self._compose_email(text, proposal)
            except AviteError as exc:
                audit.record("assistant.compose", origin=Origin.MODEL, outcome="failed",
                             details={"error": type(exc).__name__})
                return CommandResult(False, f"{exc}\nExact commands still work; type 'help'.")
            details["composed"] = True
        if proposal.kind != "command":
            audit.record("assistant.interpret", origin=Origin.MODEL, outcome=proposal.kind, details=details)
            self.recent.append(Turn(text, f"{proposal.kind}: {proposal.message}"))
            return CommandResult(proposal.kind == "clarify", proposal.message)

        command = proposal.command
        if command.intent in NEVER_FROM_MODEL:  # unreachable via the schema; enforced anyway
            audit.record("assistant.interpret", origin=Origin.MODEL, outcome="blocked", details=details)
            return CommandResult(False, "That has to be typed as an exact command.")

        shown = f"Interpreted as: {_shown(proposal.command_text)}"
        model_may_run = self.dispatcher.policy.evaluate(command, Origin.MODEL).allowed
        if (model_may_run and command.intent in (Intent.OPEN_APP, Intent.OPEN_WEBSITE)
                and not self._names_target(command, text)):
            model_may_run = False  # implicit target ("I need to jot something down"): ask first
        if model_may_run:
            audit.record("assistant.interpret", origin=Origin.MODEL, outcome="proposed", details=details)
            result = self.dispatcher.handle(proposal.command_text, Origin.MODEL)
        else:
            audit.record("assistant.interpret", origin=Origin.MODEL, outcome="needs_confirmation", details=details)
            if not self.confirm(f"{shown}\nRun this command?"):
                self.recent.append(Turn(text, f"declined: {proposal.command_text}"))
                return CommandResult(False, "Cancelled. Nothing was done.")
            result = self.dispatcher.handle(proposal.command_text, Origin.USER)
        self.recent.append(Turn(text, f"ran: {proposal.command_text}" if result.ok else f"failed: {proposal.command_text}"))
        note = f"\n(Note: {'; '.join(notes)}.)" if notes else ""
        message = f"{shown}\n{result.message}{note}{self._model_notice()}"
        return CommandResult(result.ok, message, result.should_exit, result.data, result.audit_details)

    def _compose_email(self, text: str, proposal):
        """Pass 1 + pass 2 (EmailComposer), then back through the deterministic checks."""
        from avite.intelligence.interpreter import Proposal
        from avite.memory.models import MemoryCategory

        if self.composer is None:
            raise AviteError("Email composition is not available.")
        prefs = [m.content for m in self.dispatcher.memory.context_for(
            categories=[MemoryCategory.COMMUNICATION_PREFERENCE])]
        composed = self.composer.compose(text, proposal.interpretation.email_to, prefs)
        if composed.kind == "clarify":
            return Proposal("clarify", proposal.interpretation, message=composed.question), composed.notes
        return self.interpreter.finalize_email(proposal.interpretation, composed.subject, composed.body), composed.notes

    def _names_target(self, command, text: str) -> bool:
        """True if the user's own words name the app or site, so the request is explicit."""
        words = " " + " ".join(re.findall(r"[a-z0-9.]+", text.lower())) + " "
        if command.intent is Intent.OPEN_APP:
            canonical = self.dispatcher.launcher.resolve(command.args["app"])
            names = self.dispatcher.launcher.names_for(canonical) if canonical else set()
        else:
            names = {command.args.get("site", "")}
        return any(name and f" {name} " in words for name in names)

    def _model_notice(self) -> str:
        take = getattr(self.interpreter.manager, "take_warning", None)
        warning = take() if take else None
        return f"\n(Warning: {warning})" if warning else ""


def _mentions_approval(text: str) -> bool:
    return bool(set(re.findall(r"[a-z]+", text.lower())) & DETERMINISTIC_ONLY_VERBS)


def _verb(text: str) -> str:
    parts = text.split(None, 1)
    return parts[0].lower() if parts else ""


def _shown(command_text: str) -> str:
    return command_text.replace("\\n", "\n    ") if len(command_text) < 400 else command_text[:400] + "..."
