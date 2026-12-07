"""Provider-neutral integration contracts and local OAuth/API adapters.

Tokens are kept outside SQLite. On Windows, refresh and personal access tokens
are protected with DPAPI; source code and audit logs never receive token values.
"""

from __future__ import annotations

import base64
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlencode
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class ProviderSpec:
    identity: str
    operations: tuple[str, ...]
    read_scopes: tuple[str, ...]
    write_scopes: tuple[str, ...]
    timeout_seconds: float = 20.0
    max_attempts: int = 3


GOOGLE_CALENDAR = ProviderSpec(
    "google_calendar",
    ("list_events", "create_event", "update_event", "delete_event"),
    ("https://www.googleapis.com/auth/calendar.readonly",),
    ("https://www.googleapis.com/auth/calendar.events",),
)
TOGGL = ProviderSpec("toggl", ("list_projects", "list_entries", "start_timer", "stop_timer"), (), (),)
NOTION = ProviderSpec("notion", ("search", "get_page", "create_page", "update_page"), (), (),)
PROVIDERS = {"google_calendar": GOOGLE_CALENDAR, "toggl": TOGGL, "notion": NOTION}


class CredentialStore:
    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / "security" / "integrations.dat"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def read(self, provider: str) -> dict[str, str]:
        if not self.path.is_file():
            return {}
        blob = self.path.read_bytes()
        try:
            clear = self._unprotect(blob)
            value = json.loads(clear)
            return value.get(provider, {}) if isinstance(value, dict) else {}
        except (OSError, ValueError, json.JSONDecodeError):
            return {}

    def write(self, provider: str, secrets: Mapping[str, str]) -> None:
        value: dict[str, Any] = {}
        if self.path.is_file():
            try:
                value = json.loads(self._unprotect(self.path.read_bytes()))
            except (OSError, ValueError, json.JSONDecodeError):
                value = {}
        value[provider] = dict(secrets)
        clear = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
        protected = self._protect(clear)
        temp = self.path.with_suffix(".tmp")
        temp.write_bytes(protected)
        temp.replace(self.path)

    def forget(self, provider: str) -> None:
        value: dict[str, Any] = {}
        if self.path.is_file():
            try:
                value = json.loads(self._unprotect(self.path.read_bytes()))
            except (OSError, ValueError, json.JSONDecodeError):
                value = {}
        value.pop(provider, None)
        clear = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
        protected = self._protect(clear)
        temp = self.path.with_suffix(".tmp")
        temp.write_bytes(protected)
        temp.replace(self.path)

    @staticmethod
    def _protect(clear: bytes) -> bytes:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class Blob(ctypes.Structure):
                _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

            in_blob = ctypes.create_string_buffer(clear)
            out = Blob()
            provider = ctypes.windll.crypt32.CryptProtectData
            provider.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p,
                                 ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                 ctypes.POINTER(Blob)]
            provider.restype = wintypes.BOOL
            if not provider(ctypes.pointer(Blob(len(clear), ctypes.cast(in_blob, ctypes.POINTER(ctypes.c_ubyte)))),
                            None, None, None, None, 0, ctypes.pointer(out)):
                raise OSError("Windows credential protection is unavailable.")
            try:
                return ctypes.string_at(out.pbData, out.cbData)
            finally:
                ctypes.windll.kernel32.LocalFree(out.pbData)
        return clear

    @staticmethod
    def _unprotect(protected: bytes) -> bytes:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class Blob(ctypes.Structure):
                _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

            in_buffer = ctypes.create_string_buffer(protected)
            in_blob = Blob(len(protected), ctypes.cast(in_buffer, ctypes.POINTER(ctypes.c_ubyte)))
            out = Blob()
            provider = ctypes.windll.crypt32.CryptUnprotectData
            provider.argtypes = [ctypes.POINTER(Blob), ctypes.POINTER(wintypes.LPWSTR), ctypes.c_void_p,
                                 ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                 ctypes.POINTER(Blob)]
            provider.restype = wintypes.BOOL
            if not provider(ctypes.pointer(in_blob), None, None, None, None, 0, ctypes.pointer(out)):
                raise OSError("Protected integration credentials could not be read.")
            try:
                return ctypes.string_at(out.pbData, out.cbData)
            finally:
                ctypes.windll.kernel32.LocalFree(out.pbData)
        return protected


class IntegrationError(RuntimeError):
    pass


class HttpJsonClient:
    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    def request(self, method: str, url: str, *, headers: Mapping[str, str] | None = None,
                body: Mapping[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
        request = Request(url, data=data, method=method, headers=dict(headers or {}))
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except Exception as exc:
            raise IntegrationError(f"{method} request failed: {exc}") from exc
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise IntegrationError("The provider returned invalid JSON.") from exc
        return value


class GoogleCalendarClient:
    def __init__(self, credential_store: CredentialStore, *,
                 client_id: str | None = None, client_secret: str | None = None,
                 http: HttpJsonClient | None = None) -> None:
        self.credentials = credential_store
        self.client_id = client_id
        self.client_secret = client_secret
        self.http = http or HttpJsonClient(GOOGLE_CALENDAR.timeout_seconds)

    def status(self) -> dict[str, Any]:
        secrets = self.credentials.read("google_calendar")
        return {
            "provider": "google_calendar",
            "connected": bool(secrets.get("refresh_token") or secrets.get("access_token")),
            "account_id": secrets.get("account_id", ""),
        }

    def authorization_url(self, redirect_uri: str, state: str) -> str:
        if not self.client_id:
            raise IntegrationError("Google OAuth client credentials are not configured.")
        query = urlencode({
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(GOOGLE_CALENDAR.read_scopes + GOOGLE_CALENDAR.write_scopes),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        })
        return "https://accounts.google.com/o/oauth2/v2/auth?" + query

    def exchange_code(self, code: str, redirect_uri: str) -> dict[str, Any]:
        if not self.client_id or not self.client_secret:
            raise IntegrationError("Google OAuth client credentials are not configured.")
        value = self.http.request("POST", "https://oauth2.googleapis.com/token", body={
            "code": code,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        })
        if not value.get("access_token"):
            raise IntegrationError("Google did not return an access token.")
        secrets = {"access_token": value["access_token"]}
        if value.get("refresh_token"):
            secrets["refresh_token"] = value["refresh_token"]
        self.credentials.write("google_calendar", secrets)
        return value

    def _access_token(self) -> str:
        secrets = self.credentials.read("google_calendar")
        token = secrets.get("access_token")
        refresh = secrets.get("refresh_token")
        if token:
            return token
        if refresh and self.client_id and self.client_secret:
            value = self.http.request("POST", "https://oauth2.googleapis.com/token", body={
                "refresh_token": refresh,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "refresh_token",
            })
            token = value.get("access_token")
            if not token:
                raise IntegrationError("Google could not refresh its access token.")
            secrets["access_token"] = token
            self.credentials.write("google_calendar", secrets)
            return token
        raise IntegrationError("Google Calendar is not connected.")

    def list_events(self, time_min: str, time_max: str) -> list[dict[str, Any]]:
        token = self._access_token()
        query = urlencode({
            "timeMin": time_min,
            "timeMax": time_max,
            "singleEvents": "true",
            "orderBy": "startTime",
        })
        value = self.http.request(
            "GET",
            "https://www.googleapis.com/calendar/v3/calendars/primary/events?" + query,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        items = value.get("items", [])
        return [item for item in items if isinstance(item, dict)]


class TogglClient:
    def __init__(self, credential_store: CredentialStore,
                 http: HttpJsonClient | None = None) -> None:
        self.credentials = credential_store
        self.http = http or HttpJsonClient(TOGGL.timeout_seconds)

    def status(self) -> dict[str, Any]:
        secrets = self.credentials.read("toggl")
        return {"provider": "toggl", "connected": bool(secrets.get("api_token"))}

    def configure(self, api_token: str) -> None:
        token = api_token.strip()
        if not token:
            raise IntegrationError("A Toggl API token is required.")
        self.credentials.write("toggl", {"api_token": token})

    def _auth_header(self) -> dict[str, str]:
        token = self.credentials.read("toggl").get("api_token")
        if not token:
            raise IntegrationError("Toggl is not connected.")
        encoded = base64.b64encode(f"{token}:api_token".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {encoded}", "Accept": "application/json"}

    def list_projects(self) -> list[dict[str, Any]]:
        value = self.http.request(
            "GET", "https://api.track.toggl.com/api/v9/me/projects",
            headers=self._auth_header(),
        )
        items = value.get("data", value if isinstance(value, dict) else [])
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []

    def list_entries(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        query = urlencode({"start_date": start_date, "end_date": end_date})
        value = self.http.request(
            "GET", "https://api.track.toggl.com/api/v9/me/time_entries?" + query,
            headers=self._auth_header(),
        )
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            items = value.get("data", [])
            return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
        return []


class NotionClient:
    def __init__(self, credential_store: CredentialStore,
                 http: HttpJsonClient | None = None) -> None:
        self.credentials = credential_store
        self.http = http or HttpJsonClient(NOTION.timeout_seconds)

    def status(self) -> dict[str, Any]:
        secrets = self.credentials.read("notion")
        return {"provider": "notion", "connected": bool(secrets.get("integration_token"))}

    def configure(self, integration_token: str) -> None:
        token = integration_token.strip()
        if not token:
            raise IntegrationError("A Notion integration token is required.")
        self.credentials.write("notion", {"integration_token": token})

    def _headers(self) -> dict[str, str]:
        token = self.credentials.read("notion").get("integration_token")
        if not token:
            raise IntegrationError("Notion is not connected.")
        return {
            "Authorization": f"Bearer {token}",
            "Notion-Version": "2022-06-28",
            "Accept": "application/json",
        }

    def search(self, query: str | None = None) -> list[dict[str, Any]]:
        body = {"query": query} if query else {}
        value = self.http.request(
            "POST", "https://api.notion.com/v1/search",
            headers=self._headers(), body=body,
        )
        results = value.get("results", [])
        return [item for item in results if isinstance(item, dict)]

    def create_page(self, *, parent_page_id: str | None, title: str,
                    blocks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        if not parent_page_id:
            raise IntegrationError("A parent Notion page or database must be selected.")
        body: dict[str, Any] = {
            "parent": {"type": "page_id", "page_id": parent_page_id},
            "properties": {"title": {"title": [{"text": {"content": title}}]}},
        }
        if blocks:
            body["children"] = blocks
        return self.http.request(
            "POST", "https://api.notion.com/v1/pages",
            headers=self._headers(), body=body,
        )
