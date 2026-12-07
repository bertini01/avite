"""Durable productivity integration and workflow service."""

from __future__ import annotations

import json
import secrets
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from avite.errors import AviteError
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
from avite.memory.database import Database, utc_now
from avite.security.audit import AuditLog
from avite.core.commands import Origin
from avite.security.approvals import ApprovalService


class ProductivityError(AviteError):
    pass


class ProductivityService:
    def __init__(
        self,
        db: Database,
        data_dir: Path,
        audit: AuditLog,
        *,
        google_client_id: str | None = None,
        google_client_secret: str | None = None,
        environ: Mapping[str, str] | None = None,
        browser_open=None,
        approvals: ApprovalService | None = None,
        browser_port: int | None = None,
    ) -> None:
        self.db = db
        self.audit = audit
        self.credentials = CredentialStore(data_dir)
        self.google = GoogleCalendarClient(
            self.credentials,
            client_id=google_client_id,
            client_secret=google_client_secret,
        )
        self.toggl = TogglClient(self.credentials)
        self.notion = NotionClient(self.credentials)
        self._browser_open = browser_open or webbrowser.open
        self.browser_bridge: BrowserSessionBridge | None = None
        self.browser_bridge_error: str | None = None
        if browser_port is not None:
            bridge_token = self.credentials.read("browser_session").get("bridge_token")
            if not bridge_token:
                bridge_token = secrets.token_urlsafe(32)
                self.credentials.write("browser_session", {"bridge_token": bridge_token})
            self.browser_bridge = BrowserSessionBridge(bridge_token, port=browser_port)
            try:
                self.browser_bridge.start()
            except BrowserBridgeError as exc:
                self.browser_bridge_error = str(exc)
        self.approvals = approvals
        if approvals is not None:
            approvals.register_action(
                "calendar.event.create",
                lambda payload: payload,
            )
            approvals.register_action(
                "toggl.timer.start",
                lambda payload: payload,
            )
            approvals.register_action(
                "toggl.timer.stop",
                lambda payload: payload,
            )
            approvals.register_action(
                "notion.page.create",
                lambda payload: payload,
            )

        env = environ or {}
        toggl_token = env.get("AVITE_TOGGL_API_TOKEN", "").strip()
        notion_token = env.get("AVITE_NOTION_INTEGRATION_TOKEN", "").strip()
        if toggl_token:
            self.toggl.configure(toggl_token)
        if notion_token:
            self.notion.configure(notion_token)
        self._sync_account_status("toggl", self.toggl.status())
        self._sync_account_status("notion", self.notion.status())
        self._sync_account_status("google_calendar", self.google.status())

    def status(self) -> dict[str, Any]:
        return {
            "providers": [
                self.google.status(),
                self.toggl.status(),
                self.notion.status(),
            ],
            "browser": self.browser_status(),
            "google_calendar": GOOGLE_CREDENTIAL_HELP,
            "active_workflows": self.active_workflows(),
        }

    def browser_status(self) -> dict[str, Any]:
        if self.browser_bridge_error:
            return {"available": False, "connected": False, "error": self.browser_bridge_error}
        if self.browser_bridge is None:
            return {"available": False, "connected": False}
        return {"available": True, **self.browser_bridge.status()}

    def browser_setup(self) -> dict[str, str]:
        if self.browser_bridge_error:
            raise ProductivityError(self.browser_bridge_error)
        if self.browser_bridge is None:
            raise ProductivityError("The browser bridge is not enabled in this application.")
        token = self.credentials.read("browser_session").get("bridge_token")
        if not token:
            raise ProductivityError("The local browser bridge token is unavailable.")
        extension_dir = Path(__file__).resolve().parents[1] / "browser" / "edge_extension"
        return {
            "endpoint": self.browser_bridge.endpoint,
            "token": token,
            "extension_dir": str(extension_dir),
        }

    def browser_open_provider(self, provider: str) -> dict[str, Any]:
        bridge = self._browser_bridge()
        try:
            return bridge.open_provider(provider)
        except BrowserBridgeError as exc:
            raise ProductivityError(str(exc)) from exc

    def browser_read_active_tab(self) -> dict[str, Any]:
        bridge = self._browser_bridge()
        try:
            result = bridge.read_active_tab()
        except BrowserBridgeError as exc:
            raise ProductivityError(str(exc)) from exc
        url = result.get("url")
        try:
            parsed_url = urlparse(url) if isinstance(url, str) else None
        except ValueError:
            parsed_url = None
        if (
            parsed_url is None
            or parsed_url.scheme != "https"
            or parsed_url.hostname not in {"calendar.google.com", "track.toggl.com", "www.notion.so"}
        ):
            raise ProductivityError("The browser returned a page outside the supported providers.")
        text = result.get("text")
        if not isinstance(text, str):
            raise ProductivityError("The shared tab did not return readable page text.")
        return {
            "title": str(result.get("title", ""))[:500],
            "url": url,
            "text": text[:12000],
            "truncated": bool(result.get("truncated")) or len(text) > 12000,
        }

    def _browser_bridge(self) -> BrowserSessionBridge:
        if self.browser_bridge_error:
            raise ProductivityError(self.browser_bridge_error)
        if self.browser_bridge is None:
            raise ProductivityError("The browser bridge is not enabled in this application.")
        return self.browser_bridge

    def close(self) -> None:
        if self.browser_bridge is not None:
            self.browser_bridge.close()

    def prepare_calendar_event(
        self,
        *,
        summary: str,
        start: str,
        end: str,
        description: str = "",
        time_zone: str = "UTC",
    ) -> dict[str, Any]:
        if not summary.strip() or not start.strip() or not end.strip():
            raise ProductivityError("Calendar event summary, start and end are required.")
        payload = {
            "summary": summary.strip(),
            "start": {"dateTime": start, "timeZone": time_zone},
            "end": {"dateTime": end, "timeZone": time_zone},
            "description": description.strip(),
        }
        if self.approvals is None:
            raise ProductivityError("Approval service is unavailable.")
        request = self.approvals.submit(
            "calendar.event.create", payload, Origin.USER,
        )
        workflow = self.create_workflow("calendar_change", {
            "provider": "google_calendar",
            "operation": "create_event",
            "approval_id": request.id,
        })
        self.add_workflow_step(
            workflow["id"], 1, "google_calendar", "create_event", payload,
        )
        return {"approval_id": request.id, "payload": payload, "workflow_id": workflow["id"]}

    def execute_calendar_event(self, approval_id: int) -> dict[str, Any]:
        request = self.approvals.get(approval_id) if self.approvals else None
        if request is None:
            raise ProductivityError("Approval request is unavailable.")
        payload = json.loads(request.payload_json)
        approved = self.approvals.consume_for_execution(
            approval_id, "calendar.event.create", payload,
        )
        token = self.google._access_token()
        value = self.google.http.request(
            "POST",
            "https://www.googleapis.com/calendar/v3/calendars/primary/events",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            body=payload,
        )
        event_id = value.get("id", "")
        self.audit.record(
            "productivity.calendar_event_created", origin=Origin.SYSTEM, outcome="ok",
            details={"approval_id": approval_id, "event_id": event_id},
        )
        return {"event_id": event_id, "html_link": value.get("htmlLink", ""), "approval_id": approved.id}

    def prepare_toggl_timer(
        self,
        *,
        description: str,
        project_id: int | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        if not description.strip():
            raise ProductivityError("A timer description is required.")
        payload: dict[str, Any] = {
            "description": description.strip(),
            "project_id": project_id,
            "tags": list(tags or []),
        }
        if self.approvals is None:
            raise ProductivityError("Approval service is unavailable.")
        request = self.approvals.submit("toggl.timer.start", payload, Origin.USER)
        workflow = self.create_workflow("toggl_timer", {
            "provider": "toggl",
            "operation": "start_timer",
            "approval_id": request.id,
        })
        self.add_workflow_step(
            workflow["id"], 1, "toggl", "start_timer", payload,
        )
        return {"approval_id": request.id, "payload": payload, "workflow_id": workflow["id"]}

    def execute_toggl_timer(self, approval_id: int) -> dict[str, Any]:
        request = self.approvals.get(approval_id) if self.approvals else None
        if request is None:
            raise ProductivityError("Approval request is unavailable.")
        payload = json.loads(request.payload_json)
        approved = self.approvals.consume_for_execution(
            approval_id, "toggl.timer.start", payload,
        )
        body: dict[str, Any] = {
            "description": payload["description"],
            "tags": payload.get("tags", []),
            "created_with": "Avite",
            "duration": -1,
            "start": datetime.now(timezone.utc).isoformat(),
        }
        if payload.get("project_id") is not None:
            body["project_id"] = payload["project_id"]
        value = self.toggl.http.request(
            "POST",
            "https://api.track.toggl.com/api/v9/me/time_entries",
            headers=self.toggl._auth_header(),
            body=body,
        )
        if not isinstance(value, dict):
            raise ProductivityError("Toggl returned an unexpected timer response.")
        self.audit.record(
            "productivity.toggl_timer_started", origin=Origin.SYSTEM, outcome="ok",
            details={"approval_id": approval_id, "entry_id": value.get("id")},
        )
        return {"entry_id": value.get("id"), "approval_id": approved.id}

    def prepare_notion_page(
        self,
        *,
        parent_page_id: str,
        title: str,
        blocks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if not parent_page_id.strip() or not title.strip():
            raise ProductivityError("A Notion parent page and title are required.")
        payload = {
            "parent_page_id": parent_page_id.strip(),
            "title": title.strip(),
            "blocks": blocks or [],
        }
        if self.approvals is None:
            raise ProductivityError("Approval service is unavailable.")
        request = self.approvals.submit("notion.page.create", payload, Origin.USER)
        workflow = self.create_workflow("notion_page", {
            "provider": "notion",
            "operation": "create_page",
            "approval_id": request.id,
        })
        self.add_workflow_step(
            workflow["id"], 1, "notion", "create_page", payload,
        )
        return {"approval_id": request.id, "payload": payload, "workflow_id": workflow["id"]}

    def execute_notion_page(self, approval_id: int) -> dict[str, Any]:
        request = self.approvals.get(approval_id) if self.approvals else None
        if request is None:
            raise ProductivityError("Approval request is unavailable.")
        payload = json.loads(request.payload_json)
        approved = self.approvals.consume_for_execution(
            approval_id, "notion.page.create", payload,
        )
        value = self.notion.create_page(
            parent_page_id=payload["parent_page_id"],
            title=payload["title"],
            blocks=payload["blocks"],
        )
        self.audit.record(
            "productivity.notion_page_created", origin=Origin.SYSTEM, outcome="ok",
            details={"approval_id": approval_id, "page_id": value.get("id")},
        )
        return {"page_id": value.get("id"), "url": value.get("url", ""), "approval_id": approved.id}

    def active_workflows(self) -> list[dict[str, Any]]:
        rows = self.db.conn.execute(
            "SELECT id, kind, state, payload_json, created_at, updated_at "
            "FROM productivity_workflows "
            "WHERE state IN ('planned', 'awaiting_approval', 'running', 'partially_completed') "
            "ORDER BY id DESC LIMIT 20"
        ).fetchall()
        return [{
            "id": row["id"],
            "kind": row["kind"],
            "state": row["state"],
            "payload": json.loads(row["payload_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        } for row in rows]

    def google_events(self, *, days: int = 7) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        end = now + timedelta(days=max(1, min(days, 31)))
        try:
            events = self.google.list_events(now.isoformat(), end.isoformat())
        except IntegrationError as exc:
            raise ProductivityError(str(exc)) from exc
        return [
            {
                "id": event.get("id", ""),
                "summary": event.get("summary") or "(untitled)",
                "start": event.get("start", {}),
                "end": event.get("end", {}),
                "status": event.get("status", ""),
                "html_link": event.get("htmlLink", ""),
            }
            for event in events
        ]

    def toggl_projects(self) -> list[dict[str, Any]]:
        try:
            projects = self.toggl.list_projects()
        except IntegrationError as exc:
            raise ProductivityError(str(exc)) from exc
        return [{
            "id": item.get("id"),
            "name": item.get("name", ""),
            "active": item.get("active", True),
        } for item in projects]

    def toggl_entries(self, *, days: int = 7) -> list[dict[str, Any]]:
        end = datetime.now(timezone.utc).date()
        start = end - timedelta(days=max(1, min(days, 31)))
        try:
            entries = self.toggl.list_entries(start.isoformat(), end.isoformat())
        except IntegrationError as exc:
            raise ProductivityError(str(exc)) from exc
        return [item for item in entries if isinstance(item, dict)]

    def notion_search(self, query: str | None = None) -> list[dict[str, Any]]:
        try:
            return self.notion.search(query)
        except IntegrationError as exc:
            raise ProductivityError(str(exc)) from exc

    def create_workflow(self, kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        if kind not in {"daily_plan", "calendar_change", "toggl_timer", "notion_page"}:
            raise ProductivityError("Unsupported productivity workflow.")
        now = utc_now()
        body = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"))
        with self.db.transaction():
            cursor = self.db.conn.execute(
                "INSERT INTO productivity_workflows "
                "(kind, state, payload_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (kind, "planned", body, now, now),
            )
            workflow_id = int(cursor.lastrowid)
        self.audit.record(
            "productivity.workflow_created", origin="system", outcome="ok",
            details={"workflow_id": workflow_id, "kind": kind},
        )
        return {"id": workflow_id, "kind": kind, "state": "planned", "payload": dict(payload)}

    def add_workflow_step(
        self,
        workflow_id: int,
        sequence: int,
        provider: str,
        operation: str,
        payload: Mapping[str, Any],
    ) -> None:
        if provider not in PROVIDERS:
            raise ProductivityError("Unknown productivity provider.")
        now = utc_now()
        body = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"))
        with self.db.transaction():
            self.db.conn.execute(
                "INSERT OR REPLACE INTO productivity_workflow_steps "
                "(workflow_id, sequence, provider, operation, state, payload_json, result_json, attempts, updated_at) "
                "VALUES (?, ?, ?, ?, 'pending', ?, NULL, 0, ?)",
                (workflow_id, sequence, provider, operation, body, now),
            )

    def cancel_workflow(self, workflow_id: int) -> None:
        now = utc_now()
        with self.db.transaction():
            cursor = self.db.conn.execute(
                "UPDATE productivity_workflows SET state='cancelled', updated_at=? "
                "WHERE id=? AND state IN ('planned', 'awaiting_approval', 'running')",
                (now, workflow_id),
            )
            if cursor.rowcount != 1:
                raise ProductivityError("The workflow cannot be cancelled.")
            self.db.conn.execute(
                "UPDATE productivity_workflow_steps SET state='cancelled', updated_at=? "
                "WHERE workflow_id=? AND state IN ('pending', 'running')",
                (now, workflow_id),
            )

    def authorize_google(self, redirect_uri: str = "http://127.0.0.1:8765/callback") -> dict[str, Any]:
        state = secrets.token_urlsafe(24)
        try:
            url = self.google.authorization_url(redirect_uri, state)
        except IntegrationError as exc:
            raise ProductivityError(str(exc)) from exc
        if not self._browser_open(url):
            raise ProductivityError("Could not open the Google authorization page.")
        return {
            "authorization_required": True,
            "redirect_uri": redirect_uri,
            "state": state,
            "message": "Complete Google authorization in the browser. Then use the provided callback code.",
        }

    def google_exchange_code(self, code: str, redirect_uri: str = "http://127.0.0.1:8765/callback") -> dict[str, Any]:
        try:
            value = self.google.exchange_code(code, redirect_uri)
        except IntegrationError as exc:
            raise ProductivityError(str(exc)) from exc
        self._sync_account_status("google_calendar", self.google.status())
        return {"connected": True, "account_id": value.get("account_id", "")}

    def disconnect(self, provider: str) -> None:
        if provider not in PROVIDERS:
            raise ProductivityError("Unknown productivity provider.")
        self.credentials.forget(provider)
        self._sync_account_status(provider, {
            "provider": provider,
            "connected": False,
            "account_id": "",
        })

    def _sync_account_status(self, provider: str, status: Mapping[str, Any]) -> None:
        now = utc_now()
        connected = "connected" if status.get("connected") else "disconnected"
        metadata = json.dumps({"account_id": status.get("account_id", "")}, sort_keys=True)
        with self.db.transaction():
            self.db.conn.execute(
                "INSERT INTO integration_accounts "
                "(provider, account_id, status, scopes_json, metadata_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(provider) DO UPDATE SET "
                "account_id=excluded.account_id, status=excluded.status, "
                "scopes_json=excluded.scopes_json, metadata_json=excluded.metadata_json, "
                "updated_at=excluded.updated_at",
                (
                    provider,
                    str(status.get("account_id", "")),
                    connected,
                    json.dumps(list(PROVIDERS[provider].read_scopes + PROVIDERS[provider].write_scopes)),
                    metadata,
                    now,
                ),
            )


GOOGLE_CREDENTIAL_HELP = (
    "Set AVITE_GOOGLE_CLIENT_ID and AVITE_GOOGLE_CLIENT_SECRET before starting Avite, "
    "then run `productivity google authorize`."
)
