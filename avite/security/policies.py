"""Central permission policy: which origins may perform which intents.

Default deny: an intent missing from the table is refused for every origin.
The language model (Origin.MODEL, Phase 2+) may only read, and prepare local
drafts that land in the approval queue. It can never approve, reject, launch
anything or alter memory.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from avite.core.commands import Command, Intent, Origin

_USER = frozenset({Origin.USER})
_USER_MODEL = frozenset({Origin.USER, Origin.MODEL})
_ANY = frozenset(Origin)

DEFAULT_RULES: Mapping[Intent, frozenset[Origin]] = {
    Intent.EMPTY: _ANY,
    Intent.HELP: _ANY,
    Intent.EXIT: _USER,
    Intent.OPEN_APP: _USER,
    Intent.OPEN_WEBSITE: _USER,
    Intent.REMEMBER: _USER,
    Intent.LIST_MEMORY: _USER_MODEL,
    Intent.FORGET: _USER,
    Intent.DRAFT_EMAIL: _USER_MODEL,
    # Editing supersedes the request (and revokes any approval). User-only for
    # now; Milestone 3 will decide whether the model may propose revisions.
    Intent.EDIT_DRAFT: _USER,
    Intent.QUEUE: _USER_MODEL,
    Intent.SHOW: _USER_MODEL,
    Intent.APPROVE: _USER,
    Intent.REJECT: _USER,
    Intent.AUDIT: _USER,
    Intent.MODEL_STATUS: _USER,
    Intent.MODEL_UNLOAD: _USER,
}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""


class PolicyEngine:
    def __init__(self, rules: Mapping[Intent, frozenset[Origin]] = DEFAULT_RULES) -> None:
        self._rules = dict(rules)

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
        return Decision(True)
