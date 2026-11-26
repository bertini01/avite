"""Dispatcher: route -> policy check -> handler -> audit.

Every command passes the policy engine before any handler runs. Handled
errors (AviteError) become a failed result with a clear message; anything else
is a defect: it is logged with a traceback, audited, and reported, never
swallowed.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

from avite.core.commands import Command, CommandResult, Intent, Origin
from avite.core.router import Router
from avite.errors import AviteError
from avite.hands.browser.web import WebsiteOpener
from avite.hands.communications.email_drafts import EmailDraftService
from avite.hands.desktop.launcher import AppLauncher
from avite.memory.models import ApprovalRequest, ApprovalStatus
from avite.memory.models import MemoryCategory
from avite.memory.personal import CATEGORY_LABELS, DEFAULT_TEMPORARY, PersonalMemory, describe
from avite.security.approvals import ApprovalService
from avite.security.audit import AuditLog
from avite.security.policies import PolicyEngine

log = logging.getLogger(__name__)

# Shows the user the request and returns True only on an explicit "yes".
Confirm = Callable[[str], bool]


def deny_all(_prompt: str) -> bool:
    return False


# Intents not written to the audit log (pure UI, no data access).
_UNAUDITED = {Intent.EMPTY, Intent.HELP, Intent.EXIT}

HELP_TEXT = """\
Avite commands
  open <app>                 Launch an allowlisted app: {apps}
  open <site | url>          Open a website: {sites}, or any http(s) URL/domain
  remember [goal:|project:|preference:|communication:|fact:|temporarily:] <text>
                             Save something about you (category guessed if omitted)
  memory [category | search text]
                             List memories by category, or search them
  memory edit|move|confirm <id> ...
                             Correct, recategorise, or accept an AI-suggested memory
  forget <id>                Delete a memory
  draft email to <address> | Subject: <subject> | <body>
                             Save a local email draft and queue it for approval
                             (use \\n in the body for a line break)
  edit <id> to|subject|body <new value>
                             Change a pending/approved draft; creates a new
                             request that needs approval again
  queue [all]                Pending approval requests (or the full history)
  show <id>                  Full content of an approval request
  approve <id>               Review and approve one request (asks to confirm)
  reject <id>                Reject one request
  audit [n]                  Last n audit-log entries (default 20)
  model [status] | model unload
                             Local AI model state / free its memory now
  help                       This list
  exit                       Quit

Phase 1: approving a draft records your decision only. Avite cannot send email
or any other message yet."""


class Dispatcher:
    def __init__(
        self,
        *,
        router: Router,
        policy: PolicyEngine,
        audit: AuditLog,
        memory: PersonalMemory,
        approvals: ApprovalService,
        email_drafts: EmailDraftService,
        launcher: AppLauncher,
        web: WebsiteOpener,
        confirm: Confirm = deny_all,
        model_manager=None,
        protocol_apps=None,
        embedding_manager=None,
    ) -> None:
        self.router = router
        self.policy = policy
        self.audit = audit
        self.memory = memory
        self.approvals = approvals
        self.email_drafts = email_drafts
        self.launcher = launcher
        self.web = web
        self.confirm = confirm
        self.model_manager = model_manager  # optional; None when local AI is disabled
        self.embedding_manager = embedding_manager  # optional: semantic memory search
        self.protocol_apps = protocol_apps  # desktop apps preferred over a catalog site (WhatsApp)
        self._handlers: dict[Intent, Callable[[Command, Origin], CommandResult]] = {
            Intent.EMPTY: lambda c, o: CommandResult(True, ""),
            Intent.HELP: self._help,
            Intent.EXIT: lambda c, o: CommandResult(True, "Goodbye.", should_exit=True),
            Intent.OPEN_APP: self._open_app,
            Intent.OPEN_WEBSITE: self._open_website,
            Intent.REMEMBER: self._remember,
            Intent.LIST_MEMORY: self._list_memory,
            Intent.FORGET: self._forget,
            Intent.MEMORY_EDIT: self._memory_edit,
            Intent.MEMORY_MOVE: self._memory_move,
            Intent.MEMORY_CONFIRM: self._memory_confirm,
            Intent.DRAFT_EMAIL: self._draft_email,
            Intent.EDIT_DRAFT: self._edit_draft,
            Intent.QUEUE: self._queue,
            Intent.SHOW: self._show,
            Intent.APPROVE: self._approve,
            Intent.REJECT: self._reject,
            Intent.AUDIT: self._audit,
            Intent.MODEL_STATUS: self._model_status,
            Intent.MODEL_UNLOAD: self._model_unload,
        }

    def handle(self, text: str, origin: Origin = Origin.USER) -> CommandResult:
        command = self.router.parse(text)
        decision = self.policy.evaluate(command, origin)
        if not decision.allowed:
            self.audit.record(
                f"command.{command.intent}", origin=origin, outcome="blocked",
                # Privacy: record only the command word and length, never the
                # text itself; blocked input may be a pasted personal message.
                details={"reason": decision.reason, "verb": _verb(command.raw), "input_chars": len(command.raw)},
            )
            return CommandResult(False, f"Blocked: {decision.reason}")

        handler = self._handlers.get(command.intent)
        if handler is None:  # policy allowed an intent with no handler: fail closed
            self.audit.record(f"command.{command.intent}", origin=origin, outcome="blocked",
                              details={"reason": "no handler"})
            return CommandResult(False, "Blocked: this command is not implemented.")

        try:
            result = handler(command, origin)
        except AviteError as exc:
            result = CommandResult(False, str(exc), audit_details={"error": type(exc).__name__, "message": str(exc)})
        except Exception as exc:  # a defect: record it fully, report it honestly
            log.exception("Unhandled error while handling %s", command.intent)
            self.audit.record(f"command.{command.intent}", origin=origin, outcome="error",
                              details={"error": type(exc).__name__, "message": str(exc)})
            return CommandResult(False, f"Internal error ({type(exc).__name__}: {exc}). Details were written to the log.")

        if command.intent not in _UNAUDITED:
            self.audit.record(
                f"command.{command.intent}", origin=origin, outcome="ok" if result.ok else "failed",
                details=dict(result.audit_details),
            )
        return result

    # -- handlers ------------------------------------------------------------
    def _help(self, command: Command, origin: Origin) -> CommandResult:
        text = HELP_TEXT.replace("{apps}", ", ".join(sorted(self.launcher.apps))).replace(
            "{sites}", ", ".join(sorted(self.web.sites))
        )
        return CommandResult(True, text.rstrip())

    def _open_app(self, command: Command, origin: Origin) -> CommandResult:
        name = self.launcher.launch(command.args["app"])
        return CommandResult(True, f"Opening {name}.", audit_details={"app": name})

    def _open_website(self, command: Command, origin: Origin) -> CommandResult:
        site = command.args.get("site")
        note = ""
        if site and self.protocol_apps is not None and self.protocol_apps.handles(site):
            if self.protocol_apps.available(site):
                self.protocol_apps.launch(site)
                return CommandResult(True, f"Opening the {site} desktop app.",
                                     audit_details={"app": f"{site} desktop", "via": "protocol"})
            note = f" ({site} desktop app not found; using the web version.)"
        if site:
            url = self.web.open_site(site)
            return CommandResult(True, f"Opening {url}{note}", audit_details={"url": url})
        if "site" in command.args:
            url = self.web.open_site(command.args["site"])
        else:
            url = self.web.open_url(command.args["url"])
        return CommandResult(True, f"Opening {url}", audit_details={"url": url})

    def _remember(self, command: Command, origin: Origin) -> CommandResult:
        a = command.args
        category = MemoryCategory(a["category"]) if a.get("category") else None
        result = self.memory.remember(a["content"], category=category,
                                      temporary=DEFAULT_TEMPORARY if a.get("temporary") else None,
                                      source_ref=f"{origin}:command")
        m = result.memory
        details = {"memory_id": m.id, "category": m.category, "source_type": m.source_type}
        if result.outcome == "duplicate":
            return CommandResult(True, f"Already remembered as #{m.id}.", data=m, audit_details={**details, "duplicate": True})
        if result.outcome == "similar":
            return CommandResult(True, f"Not saved: this is very similar to #{m.id} ({m.content}). "
                                       f"Use 'memory edit {m.id} <text>' to change it.", data=m,
                                 audit_details={**details, "similar": True})
        label = CATEGORY_LABELS[m.category].lower().rstrip("s")
        expiry = f", expires {m.expires_at[:16].replace('T', ' ')} UTC" if m.expires_at else ""
        return CommandResult(True, f"Remembered (#{m.id}) as {label}{expiry}. "
                                   f"Change with 'memory move {m.id} <category>'.", data=m, audit_details=details)

    def _list_memory(self, command: Command, origin: Origin) -> CommandResult:
        query, category = command.args.get("query"), command.args.get("category")
        self.memory.purge_expired()
        if query:
            hits = self.memory.search(query)
            if not hits:
                return CommandResult(True, "No matching memories.", data=[])
            method = hits[0].method
            lines = [f"Memories matching '{query}' ({method} search):"]
            lines += [f"  {describe(h.memory)}" + (f"  ({h.score:.2f})" if method != "keyword" else "") for h in hits]
            return CommandResult(True, "\n".join(lines), data=[h.memory for h in hits],
                                 audit_details={"count": len(hits), "method": method})
        memories = self.memory.recall(category=MemoryCategory(category) if category else None)
        if not memories:
            return CommandResult(True, "No memories saved yet." if not category else "No memories in that category.", data=[])
        lines = []
        for cat in MemoryCategory:
            group = [m for m in memories if m.category is cat]
            if group:
                lines.append(f"{CATEGORY_LABELS[cat]}:")
                lines += [f"  {describe(m)}" for m in group]
        return CommandResult(True, "\n".join(lines), data=memories, audit_details={"count": len(memories)})

    def _forget(self, command: Command, origin: Origin) -> CommandResult:
        self.memory.forget(command.args["id"])
        return CommandResult(True, f"Forgot memory #{command.args['id']}.", audit_details={"memory_id": command.args["id"]})

    def _memory_edit(self, command: Command, origin: Origin) -> CommandResult:
        m = self.memory.edit(command.args["id"], command.args["content"])
        return CommandResult(True, f"Updated: {describe(m)}", data=m, audit_details={"memory_id": m.id})

    def _memory_move(self, command: Command, origin: Origin) -> CommandResult:
        m = self.memory.move(command.args["id"], MemoryCategory(command.args["category"]))
        return CommandResult(True, f"Moved to {CATEGORY_LABELS[m.category].lower()}: {describe(m)}", data=m,
                             audit_details={"memory_id": m.id, "category": m.category})

    def _memory_confirm(self, command: Command, origin: Origin) -> CommandResult:
        m = self.memory.confirm(command.args["id"])
        return CommandResult(True, f"Confirmed: {describe(m)}", data=m, audit_details={"memory_id": m.id})

    def _draft_email(self, command: Command, origin: Origin) -> CommandResult:
        a = command.args
        draft, req = self.email_drafts.create(a["to"], a["subject"], a["body"], origin=origin)
        text = (
            f"Draft #{draft.id} saved locally. Approval request #{req.id} queued (pending).\n"
            f"{render_request(req, self.approvals)}\n"
            f"Nothing has been sent. Review with 'queue', then 'approve {req.id}' or 'reject {req.id}'."
        )
        return CommandResult(True, text, data=req,
                             audit_details={"draft_id": draft.id, "request_id": req.id, "payload_hash": req.payload_hash})

    def _edit_draft(self, command: Command, origin: Origin) -> CommandResult:
        a = command.args
        old_status = self.approvals.get(a["id"]).status
        new = self.email_drafts.revise(a["id"], a["field"], a["value"], origin=origin)
        revoked = " Its approval was revoked." if old_status is ApprovalStatus.APPROVED else ""
        text = (
            f"Request #{a['id']} superseded by #{new.id} (pending).{revoked}\n"
            f"{render_request(new, self.approvals)}\n"
            f"Nothing has been sent. Review with 'approve {new.id}' or 'reject {new.id}'."
        )
        return CommandResult(True, text, data=new, audit_details={
            "request_id": a["id"], "new_request_id": new.id, "field": a["field"], "payload_hash": new.payload_hash,
        })

    def _queue(self, command: Command, origin: Origin) -> CommandResult:
        show_all = command.args.get("all", False)
        requests = self.approvals.all() if show_all else self.approvals.pending()
        if not requests:
            return CommandResult(True, "No approval requests." if show_all else "No pending approval requests.", data=[])
        blocks = [render_request(r, self.approvals, compact=True) for r in requests]
        title = "All approval requests:" if show_all else f"Pending approval requests ({len(requests)}):"
        return CommandResult(True, "\n".join([title, *blocks]), data=requests, audit_details={"count": len(requests)})

    def _show(self, command: Command, origin: Origin) -> CommandResult:
        req = self.approvals.get(command.args["id"])
        return CommandResult(True, render_request(req, self.approvals), data=req, audit_details={"request_id": req.id})

    def _approve(self, command: Command, origin: Origin) -> CommandResult:
        req = self.approvals.verify(command.args["id"])  # integrity check before showing it
        prompt = (
            f"{render_request(req, self.approvals)}\n"
            f"Approve request #{req.id} exactly as shown above?"
        )
        if not self.confirm(prompt):
            return CommandResult(False, f"Not approved. Request #{req.id} is still pending.",
                                 audit_details={"request_id": req.id, "confirmed": False})
        req = self.approvals.approve(req.id, expected_hash=req.payload_hash, origin=origin)
        return CommandResult(
            True,
            f"Approved request #{req.id}. Sending is not implemented in Phase 1: nothing was sent.",
            data=req, audit_details={"request_id": req.id, "payload_hash": req.payload_hash},
        )

    def _reject(self, command: Command, origin: Origin) -> CommandResult:
        req = self.approvals.reject(command.args["id"], origin=origin)
        return CommandResult(True, f"Rejected request #{req.id}.", data=req, audit_details={"request_id": req.id})

    def _model_status(self, command: Command, origin: Origin) -> CommandResult:
        if self.model_manager is None:
            return CommandResult(True, "Local AI is disabled. Start Avite with --ai to enable it.")
        lines = []
        for label, manager in (("Model", self.model_manager), ("Embeddings", self.embedding_manager)):
            if manager is None:
                lines.append(f"{label}: off (keyword memory search)")
                continue
            s = manager.status()
            lines.append(f"{label}: {s.model}  state: {s.state}  loads this session: {s.loads}")
            if s.pid:
                ram = f"{s.working_set / 1e6:.0f} MB" if s.working_set else "unknown"
                lines.append(f"  worker pid {s.pid}, memory {ram}, loaded in {s.load_seconds or 0:.1f}s, "
                             f"idle {s.idle_seconds or 0:.0f}s (auto-unload after {manager.idle_unload_seconds:.0f}s)")
            if s.last_error:
                lines.append(f"  last error: {s.last_error}")
        return CommandResult(True, "\n".join(lines), data=self.model_manager.status())

    def _model_unload(self, command: Command, origin: Origin) -> CommandResult:
        if self.model_manager is None:
            return CommandResult(True, "Local AI is disabled; nothing to unload.")
        unloaded = [m for m in (self.model_manager, self.embedding_manager) if m is not None and m.unload("user request")]
        return CommandResult(True, "Models unloaded; their memory has been released." if unloaded else "No model was loaded.")

    def _audit(self, command: Command, origin: Origin) -> CommandResult:
        entries = self.audit.recent(command.args["limit"])
        if not entries:
            return CommandResult(True, "Audit log is empty.", data=[])
        lines = [
            f"  {_local_time(e.ts)}  {e.origin:<6} {e.outcome:<7} {e.event}  {_brief(e.details)}" for e in entries
        ]
        return CommandResult(True, "\n".join(["Audit log (oldest first):", *lines]), data=entries)


def render_request(req: ApprovalRequest, approvals: ApprovalService, *, compact: bool = False) -> str:
    """Human-readable view of exactly what would be executed."""
    payload = approvals.payload_of(req)
    head = f"[#{req.id}] {req.action_type}  status={req.status}  created={_local_time(req.created_at)}"
    if req.replaces_id:
        head += f"  replaces=#{req.replaces_id}"
    if req.action_type == "email.send":
        body = payload.get("body", "")
        if compact and len(body) > 120:
            body = body[:117] + "..."
        lines = [
            head,
            f"    To:      {payload.get('to')}",
            f"    Subject: {payload.get('subject')}",
            "    Body:",
            *[f"      {line}" for line in str(body).splitlines() or [""]],
        ]
    else:
        lines = [head, f"    Payload: {req.payload_json}"]
    if not compact:
        lines.append(f"    Payload SHA-256: {req.payload_hash}")
    if req.status is not ApprovalStatus.PENDING and req.status_reason:
        lines.append(f"    Reason: {req.status_reason}")
    return "\n".join(lines)


def _local_time(iso_utc: str) -> str:
    try:
        return datetime.fromisoformat(iso_utc).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso_utc


def _verb(raw: str) -> str:
    parts = raw.split(None, 1)
    return parts[0][:20].lower() if parts else ""


def _brief(details: dict) -> str:
    text = ", ".join(f"{k}={v}" for k, v in details.items())
    return text if len(text) <= 100 else text[:97] + "..."
