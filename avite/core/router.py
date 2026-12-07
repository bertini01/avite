"""Deterministic command router: text -> Command.

The router only classifies and extracts arguments. It never performs actions
or decides permissions. Phase 2 can put a learned classifier in front of it;
this router remains the authoritative fallback.
"""

from __future__ import annotations

import re
from typing import Callable

from avite.core.commands import Command, Intent
from avite.memory.personal import CATEGORY_ALIASES, MEMORY_ATTRIBUTES
from avite.security.validation import looks_like_web_address

_ID = re.compile(r"^#?([1-9]\d{0,8})$")
_DRAFT_EMAIL = re.compile(r"^email\s+to\s+(.*)$", re.IGNORECASE | re.DOTALL)
_SUBJECT = re.compile(r"^subject\s*:\s*(.*)$", re.IGNORECASE | re.DOTALL)

DRAFT_USAGE = "Usage: draft email to <address> | Subject: <subject> | <body>"
EDIT_USAGE = "Usage: edit <request id> to|subject|body <new value>"
_EVIDENCE_CLASSES = {"supports", "contradicts", "context", "insufficient", "unrelated"}
RESEARCH_USAGE = ("Usage: research plan <question> | research run | research results | research select <n,...> | "
                  "research add <url> | research paste | research sources | research show|refresh|forget <id>")
CONTACT_USAGE = ("Usage: contact add <name> | relationship: partner | tone: warm, short | language: English"
                 "  or  contact set <name> | tone: ...")
REMEMBER_USAGE = "Usage: remember [goal|project|preference|communication|fact|temporary:] <something about you>"
_PREFIX = re.compile(r"^([A-Za-z_ ]{2,30}):\s*(.*)$", re.DOTALL)
_TEMPORARY_PREFIXES = {"temporarily", "temporary", "temp", "for today", "today", "for now"}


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
            return self._remember(raw, rest)
        if verb in {"memory", "memories"}:
            return self._memory(raw, rest)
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
        if verb == "sources" and not rest:
            return Command(Intent.RESEARCH_LIST, raw)
        if verb == "research":
            return self._research(raw, rest)
        if verb in {"employment", "jobs"}:
            return self._employment(raw, rest)
        if verb == "productivity":
            return self._productivity(raw, rest)
        if verb == "contacts" and not rest:
            return Command(Intent.CONTACT_LIST, raw)
        if verb == "contact":
            return self._contact(raw, rest)
        if verb == "reply":
            return self._reply(raw, rest)
        if verb == "explain":
            return self._explain(raw, rest)
        if verb == "revise":
            return self._revise(raw, rest)
        if verb in {"use", "copy"}:
            match = _ID.match(rest)
            if not match:
                return _invalid(raw, f"Usage: {verb} <suggestion number>")
            return Command(Intent.MESSAGE_USE if verb == "use" else Intent.MESSAGE_COPY, raw, {"n": int(match.group(1))})
        # Natural phrasings such as "keep in mind that ..." are recognized by core/phrases.py, which
        # shows the interpretation and asks before saving (PO decision, M1). The router stays exact.
        if verb == "audit":
            if not rest:
                return Command(Intent.AUDIT, raw, {"limit": 20})
            if rest.isdigit() and 1 <= int(rest) <= 500:
                return Command(Intent.AUDIT, raw, {"limit": int(rest)})
            return _invalid(raw, "Usage: audit [number of entries, 1-500]")
        if verb == "backup":
            if not rest:
                return Command(Intent.BACKUP_CREATE, raw)
            return _invalid(raw, "Usage: backup")
        if verb == "backups":
            if not rest:
                return Command(Intent.BACKUP_LIST, raw)
            return _invalid(raw, "Usage: backups")
        if verb == "restore":
            if rest and len(rest.split()) == 1:
                return Command(Intent.BACKUP_RESTORE, raw, {"backup_id": rest})
            return _invalid(raw, "Usage: restore <backup ID shown by 'backups'>")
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
    def _research(raw: str, rest: str) -> Command:
        parts = rest.split(None, 1)
        sub = parts[0].lower() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""
        if sub == "add" and arg and len(arg.split()) == 1:
            return Command(Intent.RESEARCH_ADD, raw, {"url": arg})
        if sub == "paste" and not arg:
            return Command(Intent.RESEARCH_PASTE, raw)
        if sub in {"sources", "list"} and not arg:
            return Command(Intent.RESEARCH_LIST, raw)
        if sub == "plan":
            return Command(Intent.RESEARCH_PLAN, raw, {"question": arg or None})
        if sub == "query":
            pieces = arg.split(None, 1)
            if len(pieces) == 2 and _ID.match(pieces[0]):
                return Command(Intent.RESEARCH_PLAN_EDIT, raw, {"op": "query", "n": int(_ID.match(pieces[0]).group(1)),
                                                                 "text": pieces[1]})
            return _invalid(raw, "Usage: research query <n> <new search words>")
        if sub == "drop":
            if _ID.match(arg):
                return Command(Intent.RESEARCH_PLAN_EDIT, raw, {"op": "drop", "n": int(_ID.match(arg).group(1))})
            return _invalid(raw, "Usage: research drop <query number>")
        if sub == "providers":
            names = [n.strip().lower() for n in re.split(r"[,\s]+", arg) if n.strip()]
            if names:
                return Command(Intent.RESEARCH_PLAN_EDIT, raw, {"op": "providers", "names": names})
            return _invalid(raw, "Usage: research providers wikipedia,openalex,...")
        if sub == "run" and not arg:
            return Command(Intent.RESEARCH_RUN, raw)
        if sub == "cancel" and not arg:
            return Command(Intent.RESEARCH_CANCEL, raw)
        if sub == "results" and not arg:
            return Command(Intent.RESEARCH_RESULTS, raw)
        if sub == "select":
            numbers = _parse_numbers(arg)
            if numbers:
                return Command(Intent.RESEARCH_SELECT, raw, {"numbers": numbers})
            return _invalid(raw, "Usage: research select 1,3,5  or  research select 2-4")
        if sub == "claim":
            if len(arg) >= 3:
                return Command(Intent.RESEARCH_CLAIM, raw, {"text": arg})
            return _invalid(raw, "Usage: research claim <a statement to check against your sources>")
        if sub == "claims" and not arg:
            return Command(Intent.RESEARCH_CLAIMS, raw)
        if sub in {"extract", "evidence"}:
            pieces = arg.split(None, 1)
            if pieces and _ID.match(pieces[0]):
                claim_id = int(_ID.match(pieces[0]).group(1))
                if sub == "evidence" and len(pieces) == 1:
                    return Command(Intent.RESEARCH_EVIDENCE, raw, {"claim_id": claim_id})
                if sub == "extract":
                    ids = _parse_numbers(pieces[1]) if len(pieces) > 1 else []
                    if ids is not None:
                        return Command(Intent.RESEARCH_EXTRACT, raw, {"claim_id": claim_id, "source_ids": ids})
            return _invalid(raw, "Usage: research extract <claim id> [source ids]  |  research evidence <claim id>")
        if sub == "mark":
            pieces = arg.split()
            if len(pieces) == 2 and _ID.match(pieces[0]) and pieces[1].lower() in _EVIDENCE_CLASSES:
                return Command(Intent.RESEARCH_MARK, raw, {"id": int(_ID.match(pieces[0]).group(1)),
                                                           "classification": pieces[1].lower()})
            return _invalid(raw, "Usage: research mark <evidence id> supports|contradicts|context|insufficient|unrelated")
        if sub == "reject":
            if _ID.match(arg):
                return Command(Intent.RESEARCH_REJECT, raw, {"id": int(_ID.match(arg).group(1))})
            return _invalid(raw, "Usage: research reject <evidence id>")
        if sub in {"show", "refresh", "forget"} and _ID.match(arg):
            intent = {"show": Intent.RESEARCH_SHOW, "refresh": Intent.RESEARCH_REFRESH,
                      "forget": Intent.RESEARCH_FORGET}[sub]
            return Command(intent, raw, {"id": int(_ID.match(arg).group(1))})
        return _invalid(raw, RESEARCH_USAGE)

    @staticmethod
    def _productivity(raw: str, rest: str) -> Command:
        parts = rest.split(None, 1)
        sub = parts[0].lower() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""
        if sub in {"", "status"} and not arg:
            return Command(Intent.PRODUCTIVITY, raw, {"action": "status"})
        if sub == "google" and arg in {"authorize", "status", "events"}:
            return Command(Intent.PRODUCTIVITY, raw, {"action": "google_" + arg})
        if sub == "google" and arg.startswith("exchange ") :
            code = arg.split(None, 1)[1].strip()
            if code:
                return Command(Intent.PRODUCTIVITY, raw, {"action": "google_exchange", "code": code})
        if sub == "calendar" and arg.startswith("prepare"):
            parts = arg[len("prepare"):].strip().split("|", 2)
            if len(parts) == 3:
                return Command(Intent.PRODUCTIVITY, raw, {
                    "action": "calendar_prepare",
                    "summary": parts[0].strip(),
                    "start": parts[1].strip(),
                    "end": parts[2].strip(),
                })
        if sub == "execute" and arg.isdigit():
            return Command(Intent.PRODUCTIVITY, raw, {"action": "execute", "id": int(arg)})
        if sub == "toggl" and arg.startswith("prepare"):
            text = arg[len("prepare"):].strip()
            if text:
                return Command(Intent.PRODUCTIVITY, raw, {
                    "action": "toggl_prepare",
                    "description": text,
                })
        if sub == "notion" and arg.startswith("prepare"):
            parts = arg[len("prepare"):].strip().split("|", 1)
            if len(parts) == 2:
                return Command(Intent.PRODUCTIVITY, raw, {
                    "action": "notion_prepare",
                    "parent_page_id": parts[0].strip(),
                    "title": parts[1].strip(),
                })
        if sub == "toggl" and arg in {"projects", "status", "entries"}:
            return Command(Intent.PRODUCTIVITY, raw, {"action": "toggl_" + arg})
        if sub == "notion" and (arg == "status" or arg.startswith("search")):
            if arg == "status":
                return Command(Intent.PRODUCTIVITY, raw, {"action": "notion_status"})
            query = arg.split(None, 1)[1].strip() if arg.startswith("search ") else ""
            return Command(Intent.PRODUCTIVITY, raw, {"action": "notion_search", "query": query or None})
        if sub == "browser":
            if arg in {"status", "setup", "read"}:
                return Command(Intent.PRODUCTIVITY, raw, {"action": "browser_" + arg})
            if arg.startswith("open "):
                provider = arg.split(None, 1)[1].strip().lower()
                if provider in {"calendar", "toggl", "notion"}:
                    return Command(Intent.PRODUCTIVITY, raw, {
                        "action": "browser_open",
                        "provider": provider,
                    })
        if sub in {"cancel", "workflow"}:
            if sub == "cancel" and arg.isdigit():
                return Command(Intent.PRODUCTIVITY, raw, {"action": "workflow_cancel", "id": int(arg)})
            if sub == "workflow" and arg in {"list", "status"}:
                return Command(Intent.PRODUCTIVITY, raw, {"action": "workflow_status"})
        return _invalid(
            raw,
            "Usage: productivity [status] | productivity google authorize|status|events "
            "| productivity google exchange <code> | productivity toggl projects|entries|status "
            "| productivity notion search [text]|status "
            "| productivity browser setup|status|open calendar|toggl|notion|read "
            "| productivity workflow status "
            "| productivity cancel <workflow id>",
        )

    @staticmethod
    def _employment(raw: str, rest: str) -> Command:
        parts = rest.split(None, 1)
        sub = parts[0].lower() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""
        if sub in {"setup", "discover", "refresh", "list", "saved", "show", "save", "dismiss", "interesting",
                   "history", "handoff",
                   "evaluate", "verify", "docs", "profile", "filters", "note", "deadline", "application"}:
            if sub in {"setup", "discover", "refresh", "list", "saved", "docs", "profile", "filters"}:
                if sub not in {"docs", "profile", "filters"} and arg:
                    return _invalid(raw, "Usage: employment setup|discover|refresh|list|saved")
                if sub == "refresh":
                    sub = "discover"
                if sub in {"docs", "profile", "filters"} and not arg:
                    return _invalid(raw, f"Usage: employment {sub} <action>")
                if sub in {"setup", "discover", "list", "saved"}:
                    return Command(Intent.EMPLOYMENT, raw, {"action": sub})
            if sub in {"show", "save", "dismiss", "interesting", "evaluate", "history", "verify"}:
                match = _ID.fullmatch(arg)
                if match:
                    return Command(Intent.EMPLOYMENT, raw, {"action": sub, "id": int(match.group(1))})
                return _invalid(raw, f"Usage: employment {sub} <opportunity id>")
            if sub == "note":
                match = re.match(r"^([#]?[1-9]\d{0,8})\s*\|\s*(.*)$", arg, re.DOTALL)
                if match:
                    return Command(Intent.EMPLOYMENT, raw, {
                        "action": sub, "id": int(_ID.fullmatch(match.group(1)).group(1)), "text": match.group(2),
                    })
                return _invalid(raw, "Usage: employment note <id> | <private note>")
            if sub == "deadline":
                pieces = arg.split(None, 1)
                if len(pieces) == 2 and _ID.fullmatch(pieces[0]):
                    return Command(Intent.EMPLOYMENT, raw, {
                        "action": sub, "id": int(_ID.fullmatch(pieces[0]).group(1)), "date": pieces[1],
                    })
                return _invalid(raw, "Usage: employment deadline <id> YYYY-MM-DD")
            if sub == "application":
                pieces = arg.split(None, 1)
                if len(pieces) == 2 and _ID.fullmatch(pieces[0]):
                    return Command(Intent.EMPLOYMENT, raw, {
                        "action": sub, "id": int(_ID.fullmatch(pieces[0]).group(1)), "status": pieces[1].lower(),
                    })
                return _invalid(raw, "Usage: employment application <id> <manual status>")
            if sub == "handoff":
                handoff_parts = arg.split(None, 1)
                handoff_action = handoff_parts[0].lower() if handoff_parts else ""
                handoff_arg = handoff_parts[1].strip() if len(handoff_parts) > 1 else ""
                if handoff_action in {"prepare", "show", "open", "history"} and _ID.fullmatch(handoff_arg):
                    return Command(Intent.EMPLOYMENT, raw, {
                        "action": "handoff_" + handoff_action,
                        "id": int(_ID.fullmatch(handoff_arg).group(1)),
                    })
                if handoff_action == "check":
                    pieces = handoff_arg.split()
                    if len(pieces) == 3 and _ID.fullmatch(pieces[0]) and pieces[1].isdigit() \
                            and pieces[2].lower() in {"done", "pending"}:
                        return Command(Intent.EMPLOYMENT, raw, {
                            "action": "handoff_check",
                            "id": int(_ID.fullmatch(pieces[0]).group(1)),
                            "step": int(pieces[1]),
                            "complete": pieces[2].lower() == "done",
                        })
                if handoff_action == "documents":
                    pieces = handoff_arg.split(None, 1)
                    if len(pieces) == 2 and _ID.fullmatch(pieces[0]):
                        ids_text = pieces[1].strip()
                        if ids_text.lower() == "none":
                            document_ids = ()
                        elif re.fullmatch(r"[#]?[1-9]\d{0,8}(?:\s*,\s*#?[1-9]\d{0,8})*", ids_text):
                            document_ids = tuple(
                                int(_ID.fullmatch(value.strip()).group(1))
                                for value in ids_text.split(",")
                            )
                        else:
                            document_ids = None
                        if document_ids is not None:
                            return Command(Intent.EMPLOYMENT, raw, {
                                "action": "handoff_documents",
                                "id": int(_ID.fullmatch(pieces[0]).group(1)),
                                "document_ids": document_ids,
                            })
                if handoff_action == "outcome":
                    pieces = handoff_arg.split()
                    if len(pieces) == 2 and _ID.fullmatch(pieces[0]) and pieces[1].lower() in {
                        "submitted", "uncertain", "failed", "interviewing", "rejected", "withdrawn",
                    }:
                        return Command(Intent.EMPLOYMENT, raw, {
                            "action": "handoff_outcome",
                            "id": int(_ID.fullmatch(pieces[0]).group(1)),
                            "status": pieces[1].lower(),
                        })
                return _invalid(
                    raw,
                    "Usage: employment handoff prepare|show|open|history <id> | "
                    "check <id> <step> done|pending | documents <id> <none|id,id> | "
                    "outcome <id> <submitted|uncertain|failed|interviewing|rejected|withdrawn>",
                )
            if sub == "docs":
                doc_parts = arg.split(None, 1)
                doc_action = doc_parts[0].lower() if doc_parts else ""
                doc_arg = doc_parts[1].strip() if len(doc_parts) > 1 else ""
                if doc_action in {"list", "use", "none"} and not doc_arg:
                    return Command(Intent.EMPLOYMENT, raw, {
                        "action": "documents_" + ("without" if doc_action == "none" else doc_action),
                    })
                if doc_action == "add":
                    match = re.fullmatch(
                        r"(cv|academic_certificate|professional_certificate|project|other)\s+"
                        r"(?:\"([^\"]+)\"|'([^']+)'|(.+))",
                        doc_arg,
                        re.IGNORECASE | re.DOTALL,
                    )
                    if match:
                        path = next(value for value in match.groups()[1:] if value is not None).strip()
                        return Command(Intent.EMPLOYMENT, raw, {
                            "action": "document_add", "category": match.group(1).lower(), "path": path,
                        })
                return _invalid(raw, 'Usage: employment docs list|use|none | employment docs add <type> "<path>"')
            if sub == "profile":
                profile_parts = arg.split(None, 1)
                profile_action = profile_parts[0].lower() if profile_parts else ""
                profile_arg = profile_parts[1].strip() if len(profile_parts) > 1 else ""
                if profile_action == "show" and not profile_arg:
                    return Command(Intent.EMPLOYMENT, raw, {"action": "profile_show"})
                if profile_action == "memories" and not profile_arg:
                    return Command(Intent.EMPLOYMENT, raw, {"action": "profile_memories"})
                if profile_action in {"remove", "use-memory"} and _ID.fullmatch(profile_arg):
                    return Command(Intent.EMPLOYMENT, raw, {
                        "action": "profile_" + profile_action.replace("-", "_"),
                        "id": int(_ID.fullmatch(profile_arg).group(1)),
                    })
                if profile_action == "add":
                    match = re.match(r"^([a-z_]+)\s*\|\s*(.*)$", profile_arg, re.DOTALL)
                    if match:
                        return Command(Intent.EMPLOYMENT, raw, {
                            "action": "profile_add", "field": match.group(1).lower(), "text": match.group(2),
                        })
                return _invalid(
                    raw,
                    "Usage: employment profile show|memories|remove <entry id>|use-memory <memory id>|"
                    "add <field> | <user-confirmed fact>",
                )
            if sub == "filters":
                filter_parts = arg.split(None, 2)
                if len(filter_parts) == 1 and filter_parts[0].lower() == "show":
                    return Command(Intent.EMPLOYMENT, raw, {"action": "filters_show"})
                if len(filter_parts) == 3 and filter_parts[0].lower() == "set":
                    return Command(Intent.EMPLOYMENT, raw, {
                        "action": "filters_set", "key": filter_parts[1].lower(), "value": filter_parts[2],
                    })
                return _invalid(raw, "Usage: employment filters show|set <filter> <value>")
        return _invalid(
            raw,
            "Usage: employment setup|discover|list|saved|show|save|dismiss|interesting <id>|"
            "history|verify|docs|profile|filters|note|deadline|application",
        )

    @staticmethod
    def _contact(raw: str, rest: str) -> Command:
        if not rest:
            return Command(Intent.CONTACT_LIST, raw)
        segments = [s.strip() for s in rest.split("|")]
        head = segments[0].split(None, 1)
        sub = head[0].lower()
        name = head[1].strip() if len(head) > 1 else ""
        if sub in {"add", "set"}:
            if not name:
                return _invalid(raw, CONTACT_USAGE)
            fields = {}
            for seg in segments[1:]:
                key, sep, value = seg.partition(":")
                if not sep or not key.strip():
                    return _invalid(raw, CONTACT_USAGE)
                fields[key.strip().lower()] = value.strip()
            if sub == "set" and not fields:
                return _invalid(raw, CONTACT_USAGE)
            return Command(Intent.CONTACT_ADD if sub == "add" else Intent.CONTACT_SET, raw,
                           {"name": name, "fields": fields})
        if sub == "note":
            if not name or len(segments) != 2 or not segments[1]:
                return _invalid(raw, "Usage: contact note <name> | <something to remember about them>")
            return Command(Intent.CONTACT_NOTE, raw, {"name": name, "text": segments[1]})
        if sub == "forget":
            if not name or len(segments) != 1:
                return _invalid(raw, "Usage: contact forget <name>")
            return Command(Intent.CONTACT_FORGET, raw, {"name": name})
        if len(segments) != 1:
            return _invalid(raw, CONTACT_USAGE)
        return Command(Intent.CONTACT_SHOW, raw, {"name": rest.strip()})

    @staticmethod
    def _reply(raw: str, rest: str) -> Command:
        segments = [s.strip() for s in rest.split("|", 2)] if rest else [""]
        head = segments[0]
        name = None
        instruction = ""
        if head.lower().startswith("to "):
            name = head[3:].strip() or None
        elif head:
            instruction = head
        if len(segments) > 1:
            instruction = segments[1]
        message = segments[2] if len(segments) > 2 and segments[2] else None
        return Command(Intent.MESSAGE_REPLY, raw, {"name": name, "instruction": instruction, "message": message})

    @staticmethod
    def _explain(raw: str, rest: str) -> Command:
        segments = [s.strip() for s in rest.split("|", 1)] if rest else [""]
        head = segments[0]
        name = head[5:].strip() if head.lower().startswith("from ") else None
        if head and name is None:
            return _invalid(raw, "Usage: explain [from <name>] [| <message text>]  (default: the clipboard)")
        message = segments[1] if len(segments) > 1 and segments[1] else None
        return Command(Intent.MESSAGE_EXPLAIN, raw, {"name": name or None, "message": message})

    @staticmethod
    def _revise(raw: str, rest: str) -> Command:
        parts = rest.split(None, 1)
        n = 1
        instruction = rest.strip()
        if parts and _ID.match(parts[0]):
            n = int(_ID.match(parts[0]).group(1))
            instruction = parts[1].strip() if len(parts) > 1 else ""
        if not instruction:
            return _invalid(raw, "Usage: revise [n] <how>, e.g. revise make it warmer")
        return Command(Intent.MESSAGE_REVISE, raw, {"n": n, "instruction": instruction})

    @staticmethod
    def _remember(raw: str, rest: str) -> Command:
        if not rest:
            return _invalid(raw, REMEMBER_USAGE)
        args = {"content": rest, "category": None, "temporary": False}
        match = _PREFIX.match(rest)
        if match:
            prefix = match.group(1).strip().lower()
            if prefix in _TEMPORARY_PREFIXES:
                args.update(content=match.group(2).strip(), temporary=True)
            elif prefix in CATEGORY_ALIASES:
                args.update(content=match.group(2).strip(), category=CATEGORY_ALIASES[prefix].value)
        if not args["content"]:
            return _invalid(raw, REMEMBER_USAGE)
        return Command(Intent.REMEMBER, raw, args)

    @staticmethod
    def _memory(raw: str, rest: str) -> Command:
        parts = rest.split(None, 2)
        sub = parts[0].lower() if parts else ""
        if sub == "propose":
            proposal = rest[len(parts[0]):].strip()
            specification, sep, content = proposal.partition("|")
            spec_parts = specification.split()
            topic = spec_parts[0].lower() if spec_parts else ""
            if topic not in MEMORY_ATTRIBUTES | {"unknown"}:
                return _invalid(raw, "Usage: memory propose <supported field> [memory id] | <new memory text>")
            target_id = None
            if len(spec_parts) == 2 and _ID.match(spec_parts[1]):
                target_id = int(_ID.match(spec_parts[1]).group(1))
            elif len(spec_parts) != 1:
                return _invalid(raw, "Usage: memory propose <field> [memory id] | <new memory text>")
            content = content.strip()
            if not sep or not topic or not content or len(content) > 2000:
                return _invalid(raw, "Usage: memory propose <field> | <new memory text>")
            return Command(Intent.MEMORY_PROPOSE, raw, {"field": topic, "target_id": target_id, "content": content})
        if sub == "revise":
            revised = rest.split(None, 3)
            if (len(revised) != 4 or not _ID.match(revised[1])
                    or not re.fullmatch(r"[a-f0-9]{64}", revised[2]) or not revised[3].strip()):
                return _invalid(raw, "Usage: memory revise <id> <fingerprint> <new text>")
            return Command(Intent.MEMORY_REVISE, raw, {
                "id": int(_ID.match(revised[1]).group(1)), "fingerprint": revised[2], "content": revised[3].strip(),
            })
        if sub == "edit":
            if len(parts) < 3 or not _ID.match(parts[1]):
                return _invalid(raw, "Usage: memory edit <id> <new text>")
            return Command(Intent.MEMORY_EDIT, raw, {"id": int(_ID.match(parts[1]).group(1)), "content": parts[2]})
        if sub == "move":
            if len(parts) < 3 or not _ID.match(parts[1]) or parts[2].strip().lower() not in CATEGORY_ALIASES:
                return _invalid(raw, "Usage: memory move <id> preference|communication|contact|project|goal|fact|temporary")
            return Command(Intent.MEMORY_MOVE, raw, {"id": int(_ID.match(parts[1]).group(1)),
                                                     "category": CATEGORY_ALIASES[parts[2].strip().lower()].value})
        if sub == "confirm":
            if len(parts) != 2 or not _ID.match(parts[1]):
                return _invalid(raw, "Usage: memory confirm <id>")
            return Command(Intent.MEMORY_CONFIRM, raw, {"id": int(_ID.match(parts[1]).group(1))})
        if rest.lower() in CATEGORY_ALIASES:
            return Command(Intent.LIST_MEMORY, raw, {"query": None, "category": CATEGORY_ALIASES[rest.lower()].value})
        return Command(Intent.LIST_MEMORY, raw, {"query": rest or None, "category": None})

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


def _parse_numbers(text: str) -> list[int] | None:
    """'1,3, 5' or '2-4' or '1 2' -> sorted unique numbers (at most 20); None if malformed."""
    numbers: set[int] = set()
    for part in re.split(r"[,\s]+", text.strip()):
        if not part:
            continue
        match = re.fullmatch(r"(\d{1,3})(?:-(\d{1,3}))?", part)
        if not match:
            return None
        low, high = int(match.group(1)), int(match.group(2) or match.group(1))
        if low < 1 or high < low or high - low > 20:
            return None
        numbers.update(range(low, high + 1))
    return sorted(numbers)[:20] if numbers else None


def _invalid(raw: str, error: str) -> Command:
    return Command(Intent.INVALID, raw, {"error": error})
