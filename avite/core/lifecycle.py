"""Composition root: builds and tears down the application object graph.

Interfaces (CLI now, desktop UI later) call ``build_app`` and talk only to the
dispatcher. Side-effecting backends (process spawner, URL opener, confirmation
prompt) are injected so tests never touch the real desktop.
"""

from __future__ import annotations

from dataclasses import dataclass

from avite.config import Settings
from avite.core.dispatcher import Confirm, Dispatcher, deny_all
from avite.core.router import Router
from avite.hands.browser.web import UrlOpener, WebsiteOpener, default_opener
from avite.hands.communications.email_drafts import EmailDraftService
from avite.hands.desktop.launcher import AppLauncher, Spawner, default_spawner
from avite.memory.database import Database
from avite.memory.personal import PersonalMemory
from avite.memory.repositories import ApprovalRepository, DraftRepository, MemoryRepository
from avite.security.approvals import ApprovalService
from avite.security.audit import AuditLog
from avite.security.policies import PolicyEngine


@dataclass
class Avite:
    settings: Settings
    db: Database
    audit: AuditLog
    memory: PersonalMemory
    drafts: DraftRepository
    approvals: ApprovalService
    email_drafts: EmailDraftService
    launcher: AppLauncher
    web: WebsiteOpener
    dispatcher: Dispatcher

    def close(self) -> None:
        self.db.close()


def build_app(
    settings: Settings,
    *,
    spawner: Spawner = default_spawner,
    url_opener: UrlOpener = default_opener,
    confirm: Confirm = deny_all,
    platform: str | None = None,
) -> Avite:
    settings.ensure_dirs()
    db = Database(settings.db_path)
    audit = AuditLog(db)
    memory = PersonalMemory(MemoryRepository(db))
    drafts = DraftRepository(db)
    approvals = ApprovalService(ApprovalRepository(db), audit)
    email_drafts = EmailDraftService(db, drafts, approvals)
    launcher_kwargs = {"spawner": spawner}
    if platform is not None:
        launcher_kwargs["platform"] = platform
    launcher = AppLauncher(settings.apps, settings.app_aliases, settings.system_root, **launcher_kwargs)
    web = WebsiteOpener(settings.sites, opener=url_opener)
    dispatcher = Dispatcher(
        router=Router(is_site=web.has_site),
        policy=PolicyEngine(),
        audit=audit,
        memory=memory,
        approvals=approvals,
        email_drafts=email_drafts,
        launcher=launcher,
        web=web,
        confirm=confirm,
    )
    return Avite(settings, db, audit, memory, drafts, approvals, email_drafts, launcher, web, dispatcher)
