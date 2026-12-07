"""Data contracts shared by the router, policy engine and dispatcher."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping


class Intent(StrEnum):
    EMPTY = "empty"
    HELP = "help"
    EXIT = "exit"
    OPEN_APP = "open_app"
    OPEN_WEBSITE = "open_website"
    REMEMBER = "remember"
    LIST_MEMORY = "list_memory"
    FORGET = "forget"
    DRAFT_EMAIL = "draft_email"
    EDIT_DRAFT = "edit_draft"
    QUEUE = "queue"
    SHOW = "show"
    APPROVE = "approve"
    REJECT = "reject"
    AUDIT = "audit"
    MODEL_STATUS = "model_status"
    MODEL_UNLOAD = "model_unload"
    MEMORY_EDIT = "memory_edit"
    MEMORY_MOVE = "memory_move"
    MEMORY_CONFIRM = "memory_confirm"
    MEMORY_PROPOSE = "memory_propose"
    MEMORY_REVISE = "memory_revise"
    BACKUP_CREATE = "backup_create"
    BACKUP_LIST = "backup_list"
    BACKUP_RESTORE = "backup_restore"
    CONTACT_ADD = "contact_add"
    CONTACT_SET = "contact_set"
    CONTACT_NOTE = "contact_note"
    CONTACT_FORGET = "contact_forget"
    CONTACT_LIST = "contact_list"
    CONTACT_SHOW = "contact_show"
    MESSAGE_REPLY = "message_reply"
    MESSAGE_EXPLAIN = "message_explain"
    MESSAGE_REVISE = "message_revise"
    MESSAGE_USE = "message_use"
    MESSAGE_COPY = "message_copy"
    RESEARCH_ADD = "research_add"
    RESEARCH_PASTE = "research_paste"
    RESEARCH_LIST = "research_list"
    RESEARCH_SHOW = "research_show"
    RESEARCH_REFRESH = "research_refresh"
    RESEARCH_FORGET = "research_forget"
    RESEARCH_PLAN = "research_plan"
    RESEARCH_PLAN_EDIT = "research_plan_edit"
    RESEARCH_RUN = "research_run"
    RESEARCH_CANCEL = "research_cancel"
    RESEARCH_RESULTS = "research_results"
    RESEARCH_SELECT = "research_select"
    RESEARCH_CLAIM = "research_claim"
    RESEARCH_CLAIMS = "research_claims"
    RESEARCH_EXTRACT = "research_extract"
    RESEARCH_EVIDENCE = "research_evidence"
    RESEARCH_MARK = "research_mark"
    RESEARCH_REJECT = "research_reject"
    EMPLOYMENT = "employment"
    PRODUCTIVITY = "productivity"
    INVALID = "invalid"  # recognised verb, malformed arguments
    UNKNOWN = "unknown"  # not a supported command


class Origin(StrEnum):
    """Who issued a command. Permissions depend on it."""

    USER = "user"  # typed by the human at a local interface
    MODEL = "model"  # proposed by a language model (Phase 2+); never trusted to approve
    SYSTEM = "system"  # background/scheduled task (Phase 4+)


@dataclass(frozen=True)
class Command:
    intent: Intent
    raw: str
    args: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CommandResult:
    ok: bool
    message: str
    should_exit: bool = False
    data: Any = None  # structured result for non-text interfaces
    audit_details: Mapping[str, Any] = field(default_factory=dict)
