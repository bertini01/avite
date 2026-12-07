"""Central permission policy: which origins may perform which intents.

Default deny: an intent missing from the table is refused for every origin.

The language model (Origin.MODEL) may:
* read (memories, queue, contacts) and prepare local drafts / reply suggestions
  that never leave the PC without an explicit typed approval;
* open built-in allowlisted applications and catalog websites (PO decision 2026-11-26);
  user-added apps/sites and arbitrary URLs need the user's confirmation.
It can never approve, reject, alter memory or contacts, or exit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping

from avite.config import DEFAULT_APP_ALIASES, DEFAULT_APPS, DEFAULT_SITES
from avite.core.commands import Command, Intent, Origin

_USER = frozenset({Origin.USER})
_USER_MODEL = frozenset({Origin.USER, Origin.MODEL})
_ANY = frozenset(Origin)

DEFAULT_RULES: Mapping[Intent, frozenset[Origin]] = {
    Intent.EMPTY: _ANY,
    Intent.HELP: _ANY,
    Intent.EXIT: _USER,
    Intent.OPEN_APP: _USER_MODEL,  # the launcher's allowlist still decides what can run
    Intent.OPEN_WEBSITE: _USER_MODEL,  # narrowed for MODEL by ARGUMENT_RULES below
    Intent.REMEMBER: _USER,
    Intent.LIST_MEMORY: _USER_MODEL,
    Intent.FORGET: _USER,
    Intent.MEMORY_EDIT: _USER,
    Intent.MEMORY_MOVE: _USER,
    Intent.MEMORY_CONFIRM: _USER,
    Intent.MEMORY_PROPOSE: _USER,
    Intent.MEMORY_REVISE: _USER,
    Intent.BACKUP_CREATE: _USER,
    Intent.BACKUP_LIST: _USER,
    Intent.BACKUP_RESTORE: _USER,
    Intent.DRAFT_EMAIL: _USER_MODEL,
    # Editing supersedes the request (and revokes any approval).
    Intent.EDIT_DRAFT: _USER,
    Intent.QUEUE: _USER_MODEL,
    Intent.SHOW: _USER_MODEL,
    Intent.APPROVE: _USER,
    Intent.REJECT: _USER,
    Intent.AUDIT: _USER,
    Intent.MODEL_STATUS: _USER,
    Intent.MODEL_UNLOAD: _USER,
    Intent.CONTACT_ADD: _USER,
    Intent.CONTACT_SET: _USER,
    Intent.CONTACT_NOTE: _USER,
    Intent.CONTACT_FORGET: _USER,
    Intent.CONTACT_LIST: _USER_MODEL,
    Intent.CONTACT_SHOW: _USER_MODEL,
    # Message help reads the clipboard only because the user just asked for it.
    Intent.MESSAGE_REPLY: _USER_MODEL,
    Intent.MESSAGE_EXPLAIN: _USER_MODEL,
    Intent.MESSAGE_REVISE: _USER_MODEL,
    Intent.MESSAGE_USE: _USER,  # the user picks which suggestion becomes a draft
    Intent.MESSAGE_COPY: _USER,
    # Research: every command can cause network requests or shows retrieved data, so
    # only the user may issue it (R1). The model never triggers a request.
    Intent.RESEARCH_ADD: _USER,
    Intent.RESEARCH_PASTE: _USER,
    Intent.RESEARCH_LIST: _USER,
    Intent.RESEARCH_SHOW: _USER,
    Intent.RESEARCH_REFRESH: _USER,
    Intent.RESEARCH_FORGET: _USER,
    # R2 discovery: planning shows what WOULD be sent; running sends it. The model can neither
    # build, edit, approve nor run a plan, nor select results.
    Intent.RESEARCH_PLAN: _USER,
    Intent.RESEARCH_PLAN_EDIT: _USER,
    Intent.RESEARCH_RUN: _USER,
    Intent.RESEARCH_CANCEL: _USER,
    Intent.RESEARCH_RESULTS: _USER,
    Intent.RESEARCH_SELECT: _USER,
    # R3 evidence: local only (no network). The model suggests classifications inside
    # 'research extract' (stored as provisional) but can never confirm, mark or reject them.
    Intent.RESEARCH_CLAIM: _USER,
    Intent.RESEARCH_CLAIMS: _USER,
    Intent.RESEARCH_EXTRACT: _USER,
    Intent.RESEARCH_EVIDENCE: _USER,
    Intent.RESEARCH_MARK: _USER,
    Intent.RESEARCH_REJECT: _USER,
    # Employment profile changes, document selection and external discovery are
    # explicit user actions. The model cannot trigger retrieval or alter them.
    Intent.EMPLOYMENT: _USER,
    # External provider access and workflow writes require an explicit user
    # action. Reads remain deterministic and do not load the local model.
    Intent.PRODUCTIVITY: _USER,
}

# Extra per-argument conditions for specific (intent, origin) pairs.
ArgumentRule = Callable[[Command], str | None]  # returns a denial reason or None


def _model_websites_only_from_catalog(command: Command) -> str | None:
    site = command.args.get("site")
    if site is None:
        return "Opening an address that is not in the trusted site list needs your confirmation."
    if site not in DEFAULT_SITES:
        return "Opening a user-added website needs your confirmation."
    return None


def _model_builtin_apps_only(command: Command) -> str | None:
    name = " ".join(str(command.args.get("app", "")).lower().split())
    if name not in DEFAULT_APPS and name not in DEFAULT_APP_ALIASES:
        return "Opening a user-added application needs your confirmation."
    return None


ARGUMENT_RULES: Mapping[tuple[Intent, Origin], ArgumentRule] = {
    (Intent.OPEN_APP, Origin.MODEL): _model_builtin_apps_only,
    (Intent.OPEN_WEBSITE, Origin.MODEL): _model_websites_only_from_catalog,
}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""


class PolicyEngine:
    def __init__(
        self,
        rules: Mapping[Intent, frozenset[Origin]] = DEFAULT_RULES,
        argument_rules: Mapping[tuple[Intent, Origin], ArgumentRule] = ARGUMENT_RULES,
    ) -> None:
        self._rules = dict(rules)
        self._argument_rules = dict(argument_rules)

    def evaluate(self, command: Command, origin: Origin) -> Decision:
        if command.intent is Intent.INVALID:
            return Decision(False, command.args.get("error", "Malformed command."))
        if command.intent is Intent.UNKNOWN:
            return Decision(False, "Unsupported command. Type 'help' to see what Avite can do.")
        allowed = self._rules.get(command.intent)
        if allowed is None:
            return Decision(False, f"No policy permits '{command.intent}'.")
        if origin not in allowed:
            return Decision(False, f"'{command.intent}' is not permitted for origin '{origin}'.")
        rule = self._argument_rules.get((command.intent, origin))
        if rule is not None:
            reason = rule(command)
            if reason:
                return Decision(False, reason)
        return Decision(True)
