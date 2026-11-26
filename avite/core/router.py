"""Deterministic command router: text -> Command.

The router only classifies and extracts arguments. It never performs actions
or decides permissions. Phase 2 can put a learned classifier in front of it;
this router remains the authoritative fallback.
"""

from __future__ import annotations

import re
from typing import Callable

from avite.core.commands import Command, Intent
from avite.security.validation import looks_like_web_address

_ID = re.compile(r"^#?([1-9]\d{0,8})$")
_DRAFT_EMAIL = re.compile(r"^email\s+to\s+(.*)$", re.IGNORECASE | re.DOTALL)
_SUBJECT = re.compile(r"^subject\s*:\s*(.*)$", re.IGNORECASE | re.DOTALL)

DRAFT_USAGE = "Usage: draft email to <address> | Subject: <subject> | <body>"
EDIT_USAGE = "Usage: edit <request id> to|subject|body <new value>"


class Router:
    def __init__(self, *, is_site: Callable[[str], bool]) -> None:
        self._is_site = is_site

    def parse(self, text: str) -> Command:
        raw = text.strip()
        if not raw:
            return Command(Intent.EMPTY, raw)
        parts = raw.split(None, 1)
        verb = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""

        if verb in {"help", "?", "commands"} and not rest:
            return Command(Intent.HELP, raw)
        if verb in {"exit", "quit", "bye"} and not rest:
            return Command(Intent.EXIT, raw)
        if verb in {"open", "launch"}:
            return self._open(raw, rest)
        if verb == "remember":
            if not rest:
                return _invalid(raw, "Usage: remember <something about you>")
            return Command(Intent.REMEMBER, raw, {"content": rest})
        if verb in {"memory", "memories"}:
            return Command(Intent.LIST_MEMORY, raw, {"query": rest or None})
        if verb == "forget":
            return self._with_id(Intent.FORGET, raw, rest, "Usage: forget <memory id>")
        if verb == "draft":
            return self._draft(raw, rest)
        if verb == "edit":
            return self._edit(raw, rest)
        if verb in {"queue", "pending"}:
            if rest.lower() in {"", "all"}:
                return Command(Intent.QUEUE, raw, {"all": rest.lower() == "all"})
            return _invalid(raw, "Usage: queue  |  queue all")
        if verb == "show":
            return self._with_id(Intent.SHOW, raw, rest, "Usage: show <request id>")
        if verb == "approve":
            return self._with_id(Intent.APPROVE, raw, rest, "Usage: approve <request id> (one request at a time)")
        if verb == "reject":
            return self._with_id(Intent.REJECT, raw, rest, "Usage: reject <request id>")
        if verb == "model":
            if rest.lower() in {"", "status"}:
                return Command(Intent.MODEL_STATUS, raw)
            if rest.lower() == "unload":
                return Command(Intent.MODEL_UNLOAD, raw)
            return _invalid(raw, "Usage: model [status]  |  model unload")
        if verb == "audit":
            if not rest:
                return Command(Intent.AUDIT, raw, {"limit": 20})
            if rest.isdigit() and 1 <= int(rest) <= 500:
                return Command(Intent.AUDIT, raw, {"limit": int(rest)})
            return _invalid(raw, "Usage: audit [number of entries, 1-500]")
        return Command(Intent.UNKNOWN, raw)

    def _open(self, raw: str, target: str) -> Command:
        if not target:
            return _invalid(raw, "Usage: open <application | website>")
        if self._is_site(target):
            return Command(Intent.OPEN_WEBSITE, raw, {"site": target.lower()})
        if looks_like_web_address(target):
            return Command(Intent.OPEN_WEBSITE, raw, {"url": target})
        # Anything else is treated as an application name; the launcher's
        # allowlist decides whether it may run.
        return Command(Intent.OPEN_APP, raw, {"app": target})

    def _draft(self, raw: str, rest: str) -> Command:
        match = _DRAFT_EMAIL.match(rest)
        if not match:
            return _invalid(raw, DRAFT_USAGE)
        segments = [s.strip() for s in match.group(1).split("|", 2)]
        if len(segments) != 3:
            return _invalid(raw, DRAFT_USAGE)
        to, subject_part, body = segments
        subject = _SUBJECT.match(subject_part)
        if not subject:
            return _invalid(raw, DRAFT_USAGE)
        # The CLI is single-line, so a literal "\n" in the body means a line break.
        body = body.replace("\\n", "\n")
        return Command(Intent.DRAFT_EMAIL, raw, {"to": to, "subject": subject.group(1).strip(), "body": body})

    @staticmethod
    def _edit(raw: str, rest: str) -> Command:
        parts = rest.split(None, 2)
        if len(parts) < 3 or not _ID.match(parts[0]) or parts[1].lower() not in {"to", "subject", "body"}:
            return _invalid(raw, EDIT_USAGE)
        value = parts[2].strip()
        if parts[1].lower() == "body":
            value = value.replace("\\n", "\n")
        return Command(Intent.EDIT_DRAFT, raw,
                       {"id": int(_ID.match(parts[0]).group(1)), "field": parts[1].lower(), "value": value})

    @staticmethod
    def _with_id(intent: Intent, raw: str, rest: str, usage: str) -> Command:
        match = _ID.match(rest)
        if not match:
            return _invalid(raw, usage)
        return Command(intent, raw, {"id": int(match.group(1))})


def _invalid(raw: str, error: str) -> Command:
    return Command(Intent.INVALID, raw, {"error": error})
