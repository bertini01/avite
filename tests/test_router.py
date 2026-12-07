import pytest

from avite.core.commands import Intent
from avite.core.router import Router

SITES = {"youtube", "whatsapp", "gmail", "google"}


@pytest.fixture
def router() -> Router:
    return Router(is_site=lambda name: name.lower().strip() in SITES)


@pytest.mark.parametrize(
    "text, intent, args",
    [
        ("help", Intent.HELP, {}),
        ("  HELP  ", Intent.HELP, {}),
        ("exit", Intent.EXIT, {}),
        ("quit", Intent.EXIT, {}),
        ("", Intent.EMPTY, {}),
        ("   ", Intent.EMPTY, {}),
        ("open youtube", Intent.OPEN_WEBSITE, {"site": "youtube"}),
        ("Open WhatsApp", Intent.OPEN_WEBSITE, {"site": "whatsapp"}),
        ("open notepad", Intent.OPEN_APP, {"app": "notepad"}),
        ("open calculator", Intent.OPEN_APP, {"app": "calculator"}),
        ("launch calc", Intent.OPEN_APP, {"app": "calc"}),
        ("open example.com", Intent.OPEN_WEBSITE, {"url": "example.com"}),
        ("open https://docs.python.org/3/", Intent.OPEN_WEBSITE, {"url": "https://docs.python.org/3/"}),
        ("open javascript:alert(1)", Intent.OPEN_WEBSITE, {"url": "javascript:alert(1)"}),
        ("open notepad.exe", Intent.OPEN_APP, {"app": "notepad.exe"}),
        (r"open C:\Windows\System32\cmd.exe", Intent.OPEN_APP, {"app": r"C:\Windows\System32\cmd.exe"}),
        ("remember I prefer concise email drafts", Intent.REMEMBER, {"content": "I prefer concise email drafts", "category": None, "temporary": False}),
        ("remember goal: become a staff engineer", Intent.REMEMBER, {"content": "become a staff engineer", "category": "goal", "temporary": False}),
        ("remember temporarily: in Kigali until Friday", Intent.REMEMBER, {"content": "in Kigali until Friday", "category": None, "temporary": True}),
        ("remember note: ratio is 3:1", Intent.REMEMBER, {"content": "note: ratio is 3:1", "category": None, "temporary": False}),
        ("memory", Intent.LIST_MEMORY, {"query": None, "category": None}),
        ("memory goals", Intent.LIST_MEMORY, {"query": None, "category": "goal"}),
        ("memory edit 2 New text", Intent.MEMORY_EDIT, {"id": 2, "content": "New text"}),
        ("memory move 2 communication", Intent.MEMORY_MOVE, {"id": 2, "category": "communication_preference"}),
        ("memory confirm 4", Intent.MEMORY_CONFIRM, {"id": 4}),
        ("memory email", Intent.LIST_MEMORY, {"query": "email", "category": None}),
        ("forget 3", Intent.FORGET, {"id": 3}),
        ("queue", Intent.QUEUE, {"all": False}),
        ("queue all", Intent.QUEUE, {"all": True}),
        ("show 2", Intent.SHOW, {"id": 2}),
        ("approve 1", Intent.APPROVE, {"id": 1}),
        ("approve #1", Intent.APPROVE, {"id": 1}),
        ("reject 1", Intent.REJECT, {"id": 1}),
        ("audit", Intent.AUDIT, {"limit": 20}),
        ("audit 5", Intent.AUDIT, {"limit": 5}),
        ("backup", Intent.BACKUP_CREATE, {}),
        ("backups", Intent.BACKUP_LIST, {}),
        ("restore avite-manual-20261130T202500Z-1234abcd.db", Intent.BACKUP_RESTORE,
         {"backup_id": "avite-manual-20261130T202500Z-1234abcd.db"}),
        ("send email 1", Intent.UNKNOWN, {}),
        ("rm -rf /", Intent.UNKNOWN, {}),
        ("delete everything", Intent.UNKNOWN, {}),
    ],
)
def test_classification(router, text, intent, args):
    command = router.parse(text)
    assert command.intent is intent
    assert dict(command.args) == args


@pytest.mark.parametrize(
    "text",
    [
        "open", "remember", "remember   ", "forget", "forget x", "forget 0", "forget -1",
        "approve", "approve all", "approve 1 2", "approve 0", "approve 1;reject 2",
        "reject", "show", "queue everything", "audit 0", "audit 9999", "audit x",
        "draft", "draft sms to x", "draft email to a@b.com", "draft email to a@b.com | Hello",
        "draft email to a@b.com | Hello | body",  # missing "Subject:"
        "backup now", "backups all", "restore", "restore one two",
    ],
)
def test_malformed_commands_are_invalid(router, text):
    assert router.parse(text).intent is Intent.INVALID


@pytest.mark.parametrize(
    "text, action, provider",
    [
        ("productivity browser setup", "browser_setup", None),
        ("productivity browser status", "browser_status", None),
        ("productivity browser read", "browser_read", None),
        ("productivity browser open calendar", "browser_open", "calendar"),
        ("productivity browser open toggl", "browser_open", "toggl"),
        ("productivity browser open notion", "browser_open", "notion"),
    ],
)
def test_productivity_browser_commands(router, text, action, provider):
    command = router.parse(text)
    assert command.intent is Intent.PRODUCTIVITY
    assert command.args["action"] == action
    if provider:
        assert command.args["provider"] == provider


def test_draft_email_parsing(router):
    cmd = router.parse("draft email to example@gmail.com | Subject: Follow-up | Hello...")
    assert cmd.intent is Intent.DRAFT_EMAIL
    assert dict(cmd.args) == {"to": "example@gmail.com", "subject": "Follow-up", "body": "Hello..."}


def test_draft_body_keeps_pipes_and_converts_newline_escapes(router):
    cmd = router.parse(r"DRAFT Email TO a@b.com | subject:  Hi there | Line 1\nA | B")
    assert cmd.args["subject"] == "Hi there"
    assert cmd.args["body"] == "Line 1\nA | B"


@pytest.mark.parametrize("text, args", [
    ("revise make it warmer", {"n": 1, "instruction": "make it warmer"}),
    ("revise 2 shorter please", {"n": 2, "instruction": "shorter please"}),
])
def test_revise_parsing(router, text, args):
    cmd = router.parse(text)
    assert cmd.intent is Intent.MESSAGE_REVISE and dict(cmd.args) == args


@pytest.mark.parametrize("text, intent, args", [
    ("reply", Intent.MESSAGE_REPLY, {"name": None, "instruction": "", "message": None}),
    ("reply to Sam | say sorry", Intent.MESSAGE_REPLY, {"name": "Sam", "instruction": "say sorry", "message": None}),
    ("reply to Sam | warm | Are you coming?", Intent.MESSAGE_REPLY,
     {"name": "Sam", "instruction": "warm", "message": "Are you coming?"}),
    ("explain from Sam", Intent.MESSAGE_EXPLAIN, {"name": "Sam", "message": None}),
    ("use 2", Intent.MESSAGE_USE, {"n": 2}),
    ("copy 1", Intent.MESSAGE_COPY, {"n": 1}),
    ("contacts", Intent.CONTACT_LIST, {}),
    ("contact Sam", Intent.CONTACT_SHOW, {"name": "Sam"}),
    ("contact add Sam | relationship: partner | tone: warm", Intent.CONTACT_ADD,
     {"name": "Sam", "fields": {"relationship": "partner", "tone": "warm"}}),
    # Natural phrasings are no longer saved by the router (they ran without confirmation); core/phrases.py
    # recognizes them and the Assistant confirms first (M1; see tests/test_phrases.py).
    ("please keep in mind that I prefer short replies", Intent.UNKNOWN, {}),
])
def test_message_and_contact_parsing(router, text, intent, args):
    cmd = router.parse(text)
    assert cmd.intent is intent and dict(cmd.args) == args


@pytest.mark.parametrize("text", ["revise", "revise 2", "use x", "explain Sam", "contact add",
                                  "contact note Sam", "contact set Sam"])
def test_message_and_contact_malformed(router, text):
    assert router.parse(text).intent is Intent.INVALID
