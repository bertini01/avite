from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from avite.hands.browser.session_bridge import (
    BrowserBridgeError,
    BrowserSessionBridge,
)
from avite.hands.productivity.integrations import (
    CredentialStore,
    GoogleCalendarClient,
    IntegrationError,
    NotionClient,
    PROVIDERS,
    TogglClient,
)
from avite.hands.productivity.service import ProductivityError, ProductivityService
from avite.memory.database import MIGRATIONS, SCHEMA_VERSION, Database
from avite.security.audit import AuditLog
from avite.core.commands import Origin


class FakeHttp:
    def __init__(self, value):
        self.value = value
        self.calls = []

    def request(self, method, url, *, headers=None, body=None):
        self.calls.append((method, url, headers, body))
        return self.value


def test_productivity_migration_is_append_only(tmp_path: Path) -> None:
    assert MIGRATIONS[-1][0] == SCHEMA_VERSION == 14
    db = Database(tmp_path / "avite.db")
    assert db.schema_version == 14
    tables = {
        row[0]
        for row in db.conn.execute(
            "SELECT name FROM sqlite_schema WHERE type='table'"
        )
    }
    assert {"integration_accounts", "productivity_workflows",
            "productivity_workflow_steps"} <= tables
    db.close() if hasattr(db, "close") else None


def test_google_calendar_read_is_structured(tmp_path: Path) -> None:
    store = CredentialStore(tmp_path)
    store.write("google_calendar", {"access_token": "test-token"})
    http = FakeHttp({
        "items": [
            {"id": "1", "summary": "Lecture", "start": {"dateTime": "2026-12-07T10:00:00Z"},
             "end": {"dateTime": "2026-12-07T11:00:00Z"}, "status": "confirmed"},
        ]
    })
    client = GoogleCalendarClient(store, http=http)
    events = client.list_events("2026-12-07T00:00:00Z", "2026-12-08T00:00:00Z")
    assert events[0]["summary"] == "Lecture"
    assert http.calls[0][2]["Authorization"] == "Bearer test-token"


def test_toggl_and_notion_status_and_read(tmp_path: Path) -> None:
    store = CredentialStore(tmp_path)
    toggl = TogglClient(store, http=FakeHttp([{"id": 9, "name": "Avite"}]))
    toggl.configure("secret")
    assert toggl.status()["connected"] is True

    notion_http = FakeHttp({"results": [{"id": "page-1", "url": "https://notion.so/page-1"}]})
    notion = NotionClient(store, http=notion_http)
    notion.configure("secret")
    assert notion.status()["connected"] is True
    assert notion.search("lecture")[0]["id"] == "page-1"


def test_calendar_change_requires_and_consumes_approval(tmp_path: Path) -> None:
    db = Database(tmp_path / "calendar.db")
    audit = AuditLog(db)
    from avite.security.approvals import ApprovalService
    from avite.memory.repositories import ApprovalRepository
    approvals = ApprovalService(ApprovalRepository(db), audit)
    store = CredentialStore(tmp_path)
    store.write("google_calendar", {"access_token": "test-token"})
    http = FakeHttp({"id": "event-1", "htmlLink": "https://calendar.example/event-1"})
    service = ProductivityService(db, tmp_path, audit, approvals=approvals)
    service.google.http = http
    prepared = service.prepare_calendar_event(
        summary="Numerical methods revision",
        start="2026-12-07T10:00:00+02:00",
        end="2026-12-07T11:30:00+02:00",
    )
    request = approvals.get(prepared["approval_id"])
    assert request.status.value == "pending"
    approvals.approve(
        request.id,
        expected_hash=request.payload_hash,
        origin=Origin.USER,
    )
    result = service.execute_calendar_event(request.id)
    assert result["event_id"] == "event-1"
    db.close()


def test_productivity_workflow_is_durable_and_cancellable(tmp_path: Path) -> None:
    db = Database(tmp_path / "normal.db")
    audit = AuditLog(db)
    service = ProductivityService(db, tmp_path, audit)
    workflow = service.create_workflow("daily_plan", {"timezone": "Africa/Kigali"})
    service.add_workflow_step(
        workflow["id"], 1, "google_calendar", "list_events",
        {"days": 7},
    )
    assert len(service.active_workflows()) == 1
    service.cancel_workflow(workflow["id"])
    assert service.active_workflows() == []
    row = db.conn.execute(
        "SELECT state FROM productivity_workflows WHERE id=?", (workflow["id"],)
    ).fetchone()
    assert row["state"] == "cancelled"
    db.close()


def test_browser_bridge_setup_uses_local_persistent_token(tmp_path: Path) -> None:
    db = Database(tmp_path / "browser.db")
    service = ProductivityService(
        db, tmp_path, AuditLog(db), browser_port=0,
    )
    try:
        setup = service.browser_setup()
        assert setup["endpoint"].startswith("http://127.0.0.1:")
        assert setup["token"]
        assert setup["extension_dir"].endswith("edge_extension")
        assert service.browser_status()["available"] is True
        assert service.browser_status()["connected"] is False
    finally:
        service.close()
        db.close()


def test_browser_page_read_is_limited_to_https_provider_tabs(tmp_path: Path) -> None:
    db = Database(tmp_path / "browser-read.db")
    service = ProductivityService(db, tmp_path, AuditLog(db))

    class FakeBridge:
        result = {
            "title": "Calendar",
            "url": "https://calendar.google.com/calendar/u/0/r/week",
            "text": "Visible event title",
            "truncated": False,
        }

        def read_active_tab(self):
            return self.result

    fake = FakeBridge()
    service._browser_bridge = lambda: fake
    try:
        assert service.browser_read_active_tab()["text"] == "Visible event title"
        fake.result = {
            "title": "Outside provider",
            "url": "https://example.com/",
            "text": "not allowed",
            "truncated": False,
        }
        with pytest.raises(ProductivityError, match="outside the supported providers"):
            service.browser_read_active_tab()
    finally:
        db.close()


def test_browser_bridge_requires_extension_origin_and_round_trips_open_request() -> None:
    bridge = BrowserSessionBridge("test-token", port=0)
    bridge.start()
    origin = "chrome-extension://" + ("a" * 32)
    headers = {"Authorization": "Bearer test-token", "Origin": origin}
    try:
        preflight = urllib.request.Request(
            bridge.endpoint + "/v1/next",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
            method="OPTIONS",
        )
        with urllib.request.urlopen(preflight, timeout=2) as response:
            assert response.status == 204
            assert response.headers["Access-Control-Allow-Origin"] == origin

        bad_origin = urllib.request.Request(
            bridge.endpoint + "/v1/next",
            headers={**headers, "Origin": "https://example.com"},
        )
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(bad_origin, timeout=2)
        assert error.value.code == 403

        heartbeat = urllib.request.Request(bridge.endpoint + "/v1/next", headers=headers)
        with urllib.request.urlopen(heartbeat, timeout=2) as response:
            assert response.status == 204

        result_box: list[dict] = []

        def fake_extension() -> None:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                poll = urllib.request.Request(bridge.endpoint + "/v1/next", headers=headers)
                with urllib.request.urlopen(poll, timeout=2) as response:
                    if response.status == 200:
                        job = json.loads(response.read())
                        result_box.append(job)
                        completion = urllib.request.Request(
                            bridge.endpoint + "/v1/complete",
                            data=json.dumps({
                                "id": job["id"],
                                "result": {"opened": True},
                            }).encode(),
                            headers={**headers, "Content-Type": "application/json"},
                            method="POST",
                        )
                        urllib.request.urlopen(completion, timeout=2).close()
                        return
                time.sleep(0.02)

        worker = threading.Thread(target=fake_extension)
        worker.start()
        result = bridge.open_provider("calendar", timeout=3)
        worker.join(timeout=3)

        assert result == {"opened": True}
        assert result_box[0]["action"] == "open_provider"
        assert result_box[0]["payload"]["url"] == "https://calendar.google.com/"
        with pytest.raises(BrowserBridgeError, match="Unsupported browser provider"):
            bridge.open_provider("unknown")
    finally:
        bridge.close()
