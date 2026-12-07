"""Composition root: builds and tears down the application object graph.

Interfaces (CLI now, desktop UI later) call ``build_app`` and talk only to the
dispatcher. Side-effecting backends (process spawner, URL opener, confirmation
prompt) are injected so tests never touch the real desktop.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from avite.config import Settings
from avite.core.assistant import Assistant
from avite.core.dispatcher import Confirm, Dispatcher, deny_all
from avite.core.router import Router
from avite.hands.browser.web import UrlOpener, WebsiteOpener, default_opener
from avite.hands.communications.email_drafts import EmailDraftService
from avite.hands.desktop.launcher import AppLauncher, Spawner, default_spawner
from avite.hands.desktop.protocol_apps import ProtocolApps
from avite.memory.backups import BackupError, BackupService
from avite.memory.database import Database
from avite.memory.personal import PersonalMemory
from avite.hands.communications.message_drafts import MessageDraftService
from avite.hands.research.fetch import Fetcher
from avite.hands.research.discovery import DiscoveryService, Planner
from avite.hands.research.sources import ResearchLibrary, SourceRepository
from avite.hands.research.evidence import EvidenceExtractor, EvidenceStore
from avite.hands.research.usage import UsageLedger
from avite.hands.desktop.clipboard import Clipboard
from avite.memory.contacts import ContactBook
from avite.memory.repositories import ApprovalRepository, ContactRepository, DraftRepository, MemoryRepository
from avite.security.approvals import ApprovalService
from avite.security.audit import AuditLog
from avite.security.policies import PolicyEngine
from avite.hands.employment.service import EmploymentService
from avite.hands.employment.sources import JobicySource, RemotiveSource
from avite.hands.productivity.service import ProductivityService

log = logging.getLogger(__name__)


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
    assistant: Assistant
    backups: BackupService
    employment: EmploymentService | None = None
    backup_warning: str | None = None
    model_manager: object | None = None  # ModelManager when local AI is enabled
    embedding_manager: object | None = None  # embedding ModelManager for semantic memory
    contacts: ContactBook | None = None
    message_drafts: MessageDraftService | None = None
    productivity: ProductivityService | None = None

    def close(self) -> None:
        for manager in (self.model_manager, self.embedding_manager):
            if manager is not None:
                manager.close()
        if self.productivity is not None:
            self.productivity.close()
        self.db.close()


def build_app(
    settings: Settings,
    *,
    spawner: Spawner = default_spawner,
    url_opener: UrlOpener = default_opener,
    confirm: Confirm = deny_all,
    platform: str | None = None,
    model_manager=None,
    protocol_apps=None,
    embedding_manager=None,
    clipboard=None,
    fetcher=None,
    browser_bridge_port: int | None = None,
) -> Avite:
    """Build the app. With ``settings.model`` set (or a ``model_manager``
    injected), natural-language input is interpreted by the local model;
    otherwise Avite is purely deterministic and no AI code is imported."""
    settings.ensure_dirs()
    db = Database(settings.db_path)
    backups = BackupService(db, settings.backups_dir)
    backup_warning = None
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
    if model_manager is None and settings.model:
        from avite.intelligence.model_manager import ModelManager
        from avite.intelligence.model_registry import get_model

        model_manager = ModelManager(get_model(settings.model), settings.models_dir,
                                     idle_unload_seconds=settings.model_idle_seconds,
                                     memory_check=settings.model_memory_check)
    if (embedding_manager is None and settings.model and settings.semantic_memory != "off"):
        from avite.intelligence.model_manager import ModelManager
        from avite.intelligence.model_registry import get_model

        spec = get_model(settings.embedding_model)
        if spec.path(settings.models_dir).is_file():  # optional: keyword search otherwise
            embedding_manager = ModelManager(spec, settings.models_dir, idle_unload_seconds=120,
                                             memory_check=settings.model_memory_check)
    if embedding_manager is not None:
        from avite.intelligence.embeddings import EmbeddingIndex

        memory.semantic = EmbeddingIndex(embedding_manager, memory.repo)
    contacts = ContactBook(ContactRepository(db), memory)
    message_drafts = MessageDraftService(db, drafts, approvals)
    message_assistant = None
    if model_manager is not None:
        from avite.intelligence.message_assistant import MessageAssistant

        message_assistant = MessageAssistant(model_manager, memory)
    research_fetcher = fetcher if fetcher is not None else Fetcher(contact=settings.research_contact)  # R1 + R2
    research_library = ResearchLibrary(SourceRepository(db), research_fetcher)
    employment = EmploymentService(
        db, settings.employment_dir, memory.repo,
        (RemotiveSource(research_fetcher), JobicySource(research_fetcher)),
    )
    productivity = ProductivityService(
        db,
        settings.data_dir,
        audit,
        google_client_id=settings.google_client_id,
        google_client_secret=settings.google_client_secret,
        environ={
            "AVITE_TOGGL_API_TOKEN": settings.toggl_api_token or "",
            "AVITE_NOTION_INTEGRATION_TOKEN": settings.notion_integration_token or "",
        },
        approvals=approvals,
        browser_port=browser_bridge_port,
    )
    try:
        backups.ensure_daily_backup()
    except BackupError as exc:
        backup_warning = f"Automatic daily backup unavailable: {exc}"
        log.warning("%s", backup_warning)
    research_model = evidence_classifier = None
    evidence_store = EvidenceStore(db)
    if model_manager is not None:
        from avite.intelligence.evidence_classifier import LLMEvidenceClassifier

        evidence_classifier = LLMEvidenceClassifier(model_manager)
        from avite.intelligence.research_planner import LLMResearchPlanner

        research_model = LLMResearchPlanner(model_manager)
    router = Router(is_site=web.has_site)
    dispatcher = Dispatcher(
        router=router,
        policy=PolicyEngine(),
        audit=audit,
        memory=memory,
        approvals=approvals,
        email_drafts=email_drafts,
        launcher=launcher,
        web=web,
        confirm=confirm,
        model_manager=model_manager,
        protocol_apps=protocol_apps if protocol_apps is not None else ProtocolApps(),
        embedding_manager=embedding_manager,
        contacts=contacts,
        message_drafts=message_drafts,
        message_assistant=message_assistant,
        clipboard=clipboard if clipboard is not None else Clipboard(),
        research=research_library,
        discovery=(Planner(model=research_model), DiscoveryService(research_fetcher, usage=UsageLedger(db))),
        evidence=(evidence_store, EvidenceExtractor(evidence_store, research_library, embedder=embedding_manager,
                                                    classifier=evidence_classifier)),
        backups=backups,
        employment=employment,
        productivity=productivity,
    )
    interpreter = composer = None
    if model_manager is not None:
        from avite.intelligence.composer import EmailComposer
        from avite.intelligence.interpreter import Interpreter

        interpreter = Interpreter(model_manager, router, apps=launcher.apps, sites=web.sites)
        composer = EmailComposer(model_manager)
    assistant = Assistant(dispatcher, interpreter, confirm=confirm, composer=composer)
    return Avite(
        settings=settings, db=db, audit=audit, memory=memory, drafts=drafts, approvals=approvals,
        email_drafts=email_drafts, launcher=launcher, web=web, dispatcher=dispatcher, assistant=assistant,
        backups=backups, employment=employment, backup_warning=backup_warning, model_manager=model_manager,
        embedding_manager=embedding_manager, contacts=contacts, message_drafts=message_drafts,
        productivity=productivity,
    )
