"""The ONLY module in Avite that may use the network (enforced by tests/test_cli.py).

Polite, bounded HTTP(S) GET for pages the user explicitly asked to add:

* http/https only, no embedded credentials, ASCII hostnames (security.validation);
* private, loopback, link-local and other non-public addresses are refused (SSRF);
* robots.txt is fetched and honoured for the "Avite" user agent, including
  Crawl-delay; 401/403 -> disallow all; 404 -> allow all; 5xx/unreachable -> do NOT fetch;
* every redirect hop is re-validated (scheme, address, robots) and limited;
* per-host spacing between requests, per-request timeouts and an overall deadline;
* responses are streamed with a hard byte cap; only HTML and plain text are accepted;
* no cookies, no auth headers, no JavaScript, no CAPTCHA or paywall handling: a
  restriction is recorded, never worked around.

Retrieved content is returned as data. Nothing here interprets it.
"""

from __future__ import annotations

import email.message
from email.utils import parsedate_to_datetime
import http.client
import ipaddress
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
import urllib.robotparser
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Callable
from urllib.parse import urljoin, urlsplit

from avite import __version__
from avite.errors import AviteError
from avite.security.validation import normalize_web_url

USER_AGENT = (f"Avite/{__version__} (personal local research assistant; fetches only pages its user "
              "explicitly adds; respects robots.txt)")
ROBOTS_TOKEN = "Avite"
ACCEPTED_TYPES = {"text/html", "application/xhtml+xml", "text/plain"}
API_TYPES = {"application/json", "application/atom+xml", "application/xml", "text/xml"}
REDIRECT_CODES = {301, 302, 303, 307, 308}
MAX_CRAWL_DELAY = 60.0


class FetchOutcome(StrEnum):
    OK = "ok"
    INVALID_URL = "invalid_url"
    BLOCKED_ADDRESS = "blocked_address"
    ROBOTS_DISALLOWED = "robots_disallowed"
    ROBOTS_UNAVAILABLE = "robots_unavailable"
    AUTH_REQUIRED = "auth_required"
    HTTP_ERROR = "http_error"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    TOO_LARGE = "too_large"
    UNSUPPORTED_TYPE = "unsupported_type"
    TOO_MANY_REDIRECTS = "too_many_redirects"
    RATE_LIMITED = "rate_limited"  # discovery APIs only (fetch_api); never stored as a page status


@dataclass(frozen=True)
class FetchLimits:
    timeout: float = 10.0  # per socket operation
    total_deadline: float = 30.0  # whole fetch, including robots.txt and redirects
    max_bytes: int = 2_000_000
    robots_max_bytes: int = 500_000
    max_redirects: int = 5
    per_host_interval: float = 3.0
    robots_cache_seconds: float = 3600.0


@dataclass
class FetchResult:
    original_url: str
    final_url: str
    outcome: FetchOutcome
    fetched_at: str
    http_status: int | None = None
    content_type: str | None = None
    charset: str | None = None
    text: str | None = None
    bytes_read: int = 0
    detail: str = ""
    redirects: list[str] = field(default_factory=list)
    retry_after: float | None = None  # seconds, when a provider asked us to slow down
    rate_headers: dict = field(default_factory=dict)  # fetch_api only: lower-cased x-ratelimit-* headers

    @property
    def ok(self) -> bool:
        return self.outcome is FetchOutcome.OK


class _Stop(Exception):
    """Internal: end the fetch with a specific outcome."""

    def __init__(self, outcome: FetchOutcome, detail: str = "", status: int | None = None) -> None:
        super().__init__(detail)
        self.outcome, self.detail, self.status = outcome, detail, status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirects are handled by Fetcher so every hop is re-validated."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def tls_context() -> ssl.SSLContext:
    """Certificate verification is always on. With ``truststore`` installed, chains are
    verified by Windows itself (like a browser: on-demand root updates, organisation
    roots). Python's own store can miss roots Windows has not exported yet; measured
    2026-11-27: github.com failed with the stdlib context and passed with truststore."""
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return ssl.create_default_context()


def _build_opener() -> urllib.request.OpenerDirector:
    # No HTTPCookieProcessor: cookies are never stored or sent.
    return urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=tls_context()))


_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9_.:-]+)""", re.I)


def _decode(body: bytes, header_charset: str | None) -> tuple[str, str]:
    candidates = [header_charset]
    match = _META_CHARSET.search(body[:4096])
    if match:
        candidates.append(match.group(1).decode("ascii", "ignore"))
    candidates.append("utf-8")
    for charset in candidates:
        if not charset:
            continue
        try:
            return body.decode(charset, errors="replace"), charset.lower()
        except LookupError:
            continue
    return body.decode("utf-8", errors="replace"), "utf-8"


def _gunzip(body: bytes, limit: int, status: int) -> bytes:
    """Decompress with a hard cap on the OUTPUT size (protects against compression bombs)."""
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = inflater.decompress(body, limit)
    except zlib.error as exc:
        raise _Stop(FetchOutcome.HTTP_ERROR, f"invalid compressed response: {exc}", status) from None
    if inflater.unconsumed_tail:
        raise _Stop(FetchOutcome.TOO_LARGE, f"decompressed response exceeds {limit:,} bytes", status)
    return out


def _retry_after(headers, now: float) -> float | None:
    """Seconds to wait, from Retry-After or X-RateLimit-Reset (epoch seconds)."""
    value = headers.get("Retry-After")
    if value:
        value = value.strip()
        if value.isdigit():
            return float(value)
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            retry_at = None
        if retry_at is not None:
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(0.0, (retry_at.astimezone(timezone.utc) - datetime.fromtimestamp(now, timezone.utc)).total_seconds())
    reset = headers.get("X-RateLimit-Reset")
    if reset and reset.strip().isdigit():
        return max(0.0, float(reset.strip()) - now)
    return None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Fetcher:
    def __init__(
        self,
        limits: FetchLimits = FetchLimits(),
        *,
        allow_private: bool = False,  # tests only (local http.server)
        resolver: Callable = socket.getaddrinfo,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        opener: urllib.request.OpenerDirector | None = None,
        contact: str | None = None,  # opt-in (AVITE_RESEARCH_CONTACT); appended to the User-Agent
    ) -> None:
        self.limits = limits
        self.user_agent = f"{USER_AGENT} contact: {contact}" if contact else USER_AGENT
        self.allow_private = allow_private
        self._resolve = resolver
        self._clock = clock
        self._sleep = sleep
        self._wall_clock = time.time
        self._opener = opener or _build_opener()
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, tuple[float, object]] = {}  # origin -> (expires, parser | "allow" | "deny")
        self._crawl_delay: dict[str, float] = {}  # host -> seconds requested by robots.txt
        self._waited = 0.0  # polite waiting in the current fetch (not counted as network time)
        self._host_interval: dict[str, float] = {}  # per-host minimum spacing set by fetch_api callers
        self.requests_made: list[str] = []  # every URL actually requested (for transparency and tests)

    # -- public ---------------------------------------------------------------------
    def fetch(self, url: str) -> FetchResult:
        started = self._clock()
        self._waited = 0.0
        try:
            current = normalize_web_url(url)
        except AviteError as exc:
            return FetchResult(url, url, FetchOutcome.INVALID_URL, _utc_now(), detail=str(exc))
        result = FetchResult(current, current, FetchOutcome.OK, _utc_now())
        try:
            for _hop in range(self.limits.max_redirects + 1):
                self._check_address(current)
                self._check_robots(current, started)
                status, headers, body = self._get(current, started, self.limits.max_bytes, accept_types=True)
                if status in REDIRECT_CODES:
                    location = headers.get("Location")
                    if not location:
                        raise _Stop(FetchOutcome.HTTP_ERROR, "redirect without a Location header", status)
                    try:
                        current = normalize_web_url(urljoin(current, location))
                    except AviteError as exc:
                        raise _Stop(FetchOutcome.INVALID_URL, f"redirect to a refused address: {exc}", status) from None
                    result.redirects.append(current)
                    continue
                content_type, _, params = (headers.get("Content-Type") or "").partition(";")
                charset = None
                match = re.search(r"charset\s*=\s*\"?([^\s;\"]+)", params, re.I)
                if match:
                    charset = match.group(1)
                result.text, result.charset = _decode(body, charset)
                result.final_url, result.http_status = current, status
                result.content_type, result.bytes_read = content_type.strip().lower(), len(body)
                result.fetched_at = _utc_now()
                return result
            raise _Stop(FetchOutcome.TOO_MANY_REDIRECTS, f"more than {self.limits.max_redirects} redirects")
        except _Stop as stop:
            result.final_url = current
            result.outcome, result.detail = stop.outcome, stop.detail
            result.http_status = stop.status
            result.fetched_at = _utc_now()
            return result

    def fetch_api(self, url: str, *, allowed_hosts: frozenset[str] | set[str], min_interval: float,
                  max_bytes: int = 1_000_000, user_agent: str | None = None) -> FetchResult:
        """GET a documented discovery API (research R2). A controlled extension of this module:

        * only hosts in ``allowed_hosts`` (the approved providers), never anything else;
        * no redirects followed, JSON/XML only, size cap, same address checks and timeouts;
        * ``min_interval`` seconds between requests to that host (the provider's published
          limit); HTTP 429 or a GitHub "403 + X-RateLimit-Remaining: 0" -> RATE_LIMITED
          with ``retry_after`` when the provider says how long to wait;
        * robots.txt is not consulted: these are documented APIs governed by their own
          API terms (arXiv and Wikipedia publish APIs on paths their robots.txt disallows).
        """
        started = self._clock()
        self._waited = 0.0
        try:
            current = normalize_web_url(url)
        except AviteError as exc:
            return FetchResult(url, url, FetchOutcome.INVALID_URL, _utc_now(), detail=str(exc))
        result = FetchResult(current, current, FetchOutcome.OK, _utc_now())
        host = urlsplit(current).netloc
        if urlsplit(current).hostname not in allowed_hosts or urlsplit(current).scheme != "https":
            result.outcome, result.detail = FetchOutcome.INVALID_URL, f"{host} is not an approved discovery API"
            return result
        self._host_interval[host] = max(min_interval, self._host_interval.get(host, 0.0))
        try:
            self._check_address(current)
            status, headers, body = self._get(current, started, max_bytes, accept_types=API_TYPES,
                                              user_agent=user_agent)
            if status in REDIRECT_CODES:
                raise _Stop(FetchOutcome.HTTP_ERROR, "discovery API answered with a redirect; not followed", status)
            if (headers.get("Content-Encoding") or "").strip().lower() == "gzip":  # Stack Exchange always compresses
                body = _gunzip(body, max_bytes * 4, status)
            result.rate_headers = {k.lower(): v for k, v in headers.items() if k.lower().startswith("x-ratelimit")}
            content_type, _, params = (headers.get("Content-Type") or "").partition(";")
            match = re.search(r"charset\s*=\s*\"?([^\s;\"]+)", params, re.I)
            result.text, result.charset = _decode(body, match.group(1) if match else "utf-8")
            result.http_status, result.content_type, result.bytes_read = status, content_type.strip().lower(), len(body)
        except _Stop as stop:
            result.outcome, result.detail, result.http_status = stop.outcome, stop.detail, stop.status
            result.retry_after = getattr(stop, "retry_after", None)
        result.fetched_at = _utc_now()
        return result

    # -- checks -------------------------------------------------------------------------
    def _check_address(self, url: str) -> None:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "https" else 80)
        try:
            infos = self._resolve(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError, OSError) as exc:
            raise _Stop(FetchOutcome.UNREACHABLE, f"could not resolve {host}: {exc}") from None
        for info in infos:
            ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
            if not ip.is_global and not self.allow_private:
                raise _Stop(FetchOutcome.BLOCKED_ADDRESS,
                            f"{host} resolves to a non-public address ({ip}); local and private networks are refused")

    def _check_robots(self, url: str, started: float) -> None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        now = self._clock()
        cached = self._robots.get(origin)
        if cached is None or cached[0] < now:
            rules = self._load_robots(origin, started)
            self._robots[origin] = (now + self.limits.robots_cache_seconds, rules)
        else:
            rules = cached[1]
        if rules == "deny":
            raise _Stop(FetchOutcome.ROBOTS_DISALLOWED, f"{origin}/robots.txt denies access (401/403)")
        if rules == "allow":
            return
        if not rules.can_fetch(ROBOTS_TOKEN, url):
            raise _Stop(FetchOutcome.ROBOTS_DISALLOWED, f"{origin}/robots.txt disallows this page for automated agents")

    def _load_robots(self, origin: str, started: float):
        robots_url = origin + "/robots.txt"
        try:
            for _hop in range(self.limits.max_redirects + 1):
                status, headers, body = self._get(robots_url, started, self.limits.robots_max_bytes, accept_types=False)
                if status in REDIRECT_CODES and headers.get("Location"):
                    robots_url = normalize_web_url(urljoin(robots_url, headers["Location"]))
                    self._check_address(robots_url)
                    continue
                break
        except _Stop as stop:
            if stop.outcome in (FetchOutcome.HTTP_ERROR, FetchOutcome.AUTH_REQUIRED) and stop.status:
                status, body = stop.status, b""
            else:
                raise _Stop(FetchOutcome.ROBOTS_UNAVAILABLE,
                            f"robots.txt could not be read ({stop.outcome}: {stop.detail}); not fetching") from None
        except AviteError:
            raise _Stop(FetchOutcome.ROBOTS_UNAVAILABLE, "robots.txt redirected to a refused address") from None
        if status in (401, 403):
            return "deny"
        if 400 <= status < 500:
            return "allow"  # no robots.txt: everything allowed (standard behaviour)
        if status >= 500:
            raise _Stop(FetchOutcome.ROBOTS_UNAVAILABLE, f"robots.txt returned HTTP {status}; not fetching")
        parser = urllib.robotparser.RobotFileParser()
        parser.parse(body.decode("utf-8", errors="replace").splitlines())
        delay = parser.crawl_delay(ROBOTS_TOKEN)
        if delay:
            host = urlsplit(origin).netloc
            self._crawl_delay[host] = float(delay)  # honoured exactly; longer than MAX_CRAWL_DELAY -> decline
        return parser

    # -- transport ------------------------------------------------------------------------
    def _polite_wait(self, host: str, started: float) -> None:
        interval = max(self.limits.per_host_interval, self._crawl_delay.get(host, 0.0),
                       self._host_interval.get(host, 0.0))
        last = self._last_request.get(host)
        if last is not None:
            wait = interval - (self._clock() - last)
            if wait > 0:
                if self._waited + wait > MAX_CRAWL_DELAY:
                    # Never request faster than a site asks; if that means a long wait, decline instead.
                    raise _Stop(FetchOutcome.TIMEOUT, f"{host} asks for {interval:.0f}s between requests; try again later")
                self._sleep(wait)
                self._waited += wait
        self._last_request[host] = self._clock()

    def _get(self, url: str, started: float, max_bytes: int, *, accept_types,
             user_agent: str | None = None) -> tuple[int, object, bytes]:
        host = urlsplit(url).netloc
        self._polite_wait(host, started)
        if self._clock() - started - self._waited > self.limits.total_deadline:
            raise _Stop(FetchOutcome.TIMEOUT, "overall time limit reached")
        request = urllib.request.Request(url, headers={
            "User-Agent": user_agent or self.user_agent,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
            "Accept-Language": "en;q=1.0, fr;q=0.8, *;q=0.5",
            "Accept-Encoding": "identity",
        })
        self.requests_made.append(url)
        try:
            response = self._opener.open(request, timeout=self.limits.timeout)
        except urllib.error.HTTPError as exc:
            headers = exc.headers if exc.headers is not None else email.message.Message()
            exc.close()
            if exc.code in REDIRECT_CODES:
                return exc.code, headers, b""
            if exc.code in (401, 407):
                raise _Stop(FetchOutcome.AUTH_REQUIRED, "the page requires a login; Avite does not log in", exc.code) from None
            if accept_types is API_TYPES and (exc.code == 429 or (
                    exc.code == 403 and headers.get("X-RateLimit-Remaining") == "0")):
                stop = _Stop(FetchOutcome.RATE_LIMITED, "the provider asked Avite to slow down", exc.code)
                stop.retry_after = _retry_after(headers, self._wall_clock())
                raise stop from None
            raise _Stop(FetchOutcome.HTTP_ERROR, f"HTTP {exc.code}", exc.code) from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise _Stop(FetchOutcome.TIMEOUT, "the server did not respond in time") from None
            if isinstance(reason, ssl.SSLError):
                raise _Stop(FetchOutcome.UNREACHABLE, f"secure connection failed: {reason}") from None
            raise _Stop(FetchOutcome.UNREACHABLE, f"could not connect: {reason}") from None
        except (socket.timeout, TimeoutError):
            raise _Stop(FetchOutcome.TIMEOUT, "the server did not respond in time") from None
        except (http.client.HTTPException, ConnectionError, OSError) as exc:
            raise _Stop(FetchOutcome.UNREACHABLE, f"connection failed: {exc}") from None

        with response:
            status = response.status
            headers = response.headers  # case-insensitive lookups ("content-type" == "Content-Type")
            if accept_types:
                allowed = API_TYPES if accept_types is API_TYPES else ACCEPTED_TYPES
                content_type = (headers.get("Content-Type") or "").partition(";")[0].strip().lower()
                if content_type not in allowed:
                    raise _Stop(FetchOutcome.UNSUPPORTED_TYPE,
                                f"content type '{content_type or 'unknown'}' is not supported "
                                f"({'JSON/XML' if allowed is API_TYPES else 'HTML or text'} only)", status)
            declared = headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise _Stop(FetchOutcome.TOO_LARGE, f"page is {int(declared):,} bytes (limit {max_bytes:,})", status)
            chunks, total = [], 0
            try:
                while True:
                    if self._clock() - started - self._waited > self.limits.total_deadline:
                        raise _Stop(FetchOutcome.TIMEOUT, "overall time limit reached while downloading", status)
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise _Stop(FetchOutcome.TOO_LARGE, f"page exceeds {max_bytes:,} bytes", status)
                    chunks.append(chunk)
            except (socket.timeout, TimeoutError):
                raise _Stop(FetchOutcome.TIMEOUT, "the server stopped sending data", status) from None
            except (http.client.HTTPException, ConnectionError, OSError) as exc:
                raise _Stop(FetchOutcome.UNREACHABLE, f"download interrupted: {exc}", status) from None
        return status, headers, b"".join(chunks)
