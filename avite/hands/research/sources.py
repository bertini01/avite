"""Research sources (R1): add a page by URL, fetch it politely, extract its text, store it.

* Identity: one record per canonical URL (scheme/host lower-cased, default port,
  fragment and common tracking parameters removed). Adding the same page again, or
  a URL that redirects to a page already stored, does not create a second record.
* Failures (robots disallow, unreachable, too large, ...) are stored with their
  status so the user can see them and retry with ``research refresh``.
* A refresh that fails never overwrites previously retrieved text.
* Retrieved text is stored as data only. It is never routed to the command
  interpreter and never becomes a personal memory.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from avite.errors import NotFoundError
from avite.hands.research.extract import extract
from avite.hands.research.fetch import Fetcher, FetchOutcome, FetchResult
from avite.memory.database import Database, utc_now
from avite.security.validation import normalize_web_url

_TRACKING = {"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "yclid", "_ga", "ref_src"}


def canonical_url(url: str) -> str:
    """Canonical identity of a page (raises ValidationError/NotAllowedError for unsafe URLs)."""
    parts = urlsplit(normalize_web_url(url))
    host = parts.hostname or ""
    port = parts.port
    default = {"http": 80, "https": 443}[parts.scheme]
    netloc = host if port in (None, default) else f"{host}:{port}"
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not (k.lower().startswith("utm_") or k.lower() in _TRACKING)]
    return urlunsplit((parts.scheme, netloc, parts.path or "/", urlencode(query, doseq=True), ""))


@dataclass(frozen=True)
class Source:
    id: int
    url: str
    final_url: str | None
    title: str | None
    status: str
    extraction: str
    http_status: int | None
    content_type: str | None
    bytes: int
    content_sha256: str | None
    detail: str | None
    added_by: str
    created_at: str
    retrieved_at: str


@dataclass(frozen=True)
class Document:
    source_id: int
    text: str
    chars: int
    author: str | None
    published: str | None
    language: str | None
    extractor: str


@dataclass(frozen=True)
class AddResult:
    source: Source
    outcome: str  # "added" | "duplicate" | "duplicate_redirect" | "refreshed" | "refresh_failed"
    fetch: FetchResult | None = None
    same_content_as: int | None = None


class SourceRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, source_id: int) -> Source | None:
        row = self.db.execute("SELECT * FROM research_sources WHERE id = ?", (source_id,)).fetchone()
        return _source(row) if row else None

    def find(self, canonical: str) -> Source | None:
        row = self.db.execute(
            "SELECT * FROM research_sources WHERE url = ? OR final_url = ? ORDER BY id LIMIT 1", (canonical, canonical)
        ).fetchone()
        return _source(row) if row else None

    def find_by_hash(self, sha256: str, exclude_id: int) -> Source | None:
        row = self.db.execute(
            "SELECT * FROM research_sources WHERE content_sha256 = ? AND id != ? ORDER BY id LIMIT 1", (sha256, exclude_id)
        ).fetchone()
        return _source(row) if row else None

    def list(self) -> list[Source]:
        return [_source(r) for r in self.db.execute("SELECT * FROM research_sources ORDER BY id")]

    def document(self, source_id: int) -> Document | None:
        row = self.db.execute("SELECT * FROM research_documents WHERE source_id = ?", (source_id,)).fetchone()
        return Document(row["source_id"], row["text"], row["chars"], row["author"], row["published"],
                        row["language"], row["extractor"]) if row else None

    def save(self, source_id: int | None, canonical: str, final: str | None, fetch: FetchResult, added_by: str,
             extraction=None) -> int:
        """Insert or update a source and (on success) its document, atomically."""
        status = str(fetch.outcome)
        sha = hashlib.sha256(fetch.text.encode("utf-8")).hexdigest() if fetch.ok and fetch.text is not None else None
        extraction_status = extraction.status if extraction else "not_attempted"
        values = (final, extraction.title if extraction else None, status, extraction_status, fetch.http_status,
                  fetch.content_type, fetch.bytes_read, sha, fetch.detail or None, fetch.fetched_at)
        with self.db.transaction():
            if source_id is None:
                cur = self.db.execute(
                    "INSERT INTO research_sources (final_url, title, status, extraction, http_status, content_type,"
                    " bytes, content_sha256, detail, retrieved_at, url, added_by, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*values, canonical, added_by, utc_now()),
                )
                source_id = int(cur.lastrowid)
            else:
                self.db.execute(
                    "UPDATE research_sources SET final_url = ?, title = ?, status = ?, extraction = ?, http_status = ?,"
                    " content_type = ?, bytes = ?, content_sha256 = ?, detail = ?, retrieved_at = ? WHERE id = ?",
                    (*values, source_id),
                )
            if extraction is not None:
                self.db.execute(
                    "INSERT OR REPLACE INTO research_documents (source_id, text, chars, author, published, language,"
                    " extractor) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (source_id, extraction.text, len(extraction.text), extraction.author, extraction.published,
                     extraction.language, extraction.method),
                )
        return source_id

    def link_discovery(self, source_id: int, candidate) -> None:
        import json

        with self.db.transaction():
            self.db.execute(
                "INSERT OR IGNORE INTO research_discovery (source_id, provider, identifier, title, authors, published,"
                " date_kind, abstract, query, discovered_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (source_id, candidate.provider, candidate.identifier, candidate.title,
                 json.dumps(list(candidate.authors), ensure_ascii=False), candidate.published, candidate.date_kind,
                 candidate.abstract, candidate.query, utc_now()),
            )

    def discovery(self, source_id: int) -> list[dict]:
        rows = self.db.execute("SELECT * FROM research_discovery WHERE source_id = ? ORDER BY provider", (source_id,))
        return [dict(r) for r in rows]

    def delete(self, source_id: int) -> bool:
        with self.db.transaction():
            cur = self.db.execute("DELETE FROM research_sources WHERE id = ?", (source_id,))
        return cur.rowcount == 1


class ResearchLibrary:
    def __init__(self, repo: SourceRepository, fetcher: Fetcher) -> None:
        self.repo = repo
        self.fetcher = fetcher

    def add(self, url: str, *, added_by: str) -> AddResult:
        canonical = canonical_url(url)
        existing = self.repo.find(canonical)
        if existing is not None:  # no network request at all
            return AddResult(existing, "duplicate")
        fetch = self.fetcher.fetch(canonical)
        final = canonical_url(fetch.final_url) if fetch.final_url else None
        if final and final != canonical:
            same_page = self.repo.find(final)
            if same_page is not None:
                return AddResult(same_page, "duplicate_redirect", fetch)
        extraction = extract(fetch.text, fetch.content_type) if fetch.ok and fetch.text is not None else None
        source_id = self.repo.save(None, canonical, final, fetch, added_by, extraction)
        return self._result(source_id, "added", fetch)

    def refresh(self, source_id: int) -> AddResult:
        source = self.get(source_id)
        fetch = self.fetcher.fetch(source.url)
        if not fetch.ok and source.status == "ok":
            return AddResult(source, "refresh_failed", fetch)  # keep the good copy untouched
        final = canonical_url(fetch.final_url) if fetch.final_url else None
        extraction = extract(fetch.text, fetch.content_type) if fetch.ok and fetch.text is not None else None
        self.repo.save(source_id, source.url, final, fetch, source.added_by, extraction)
        return self._result(source_id, "refreshed" if fetch.ok else "refresh_failed", fetch)

    def get(self, source_id: int) -> Source:
        source = self.repo.get(source_id)
        if source is None:
            raise NotFoundError(f"Research source #{source_id} does not exist.")
        return source

    def document(self, source_id: int) -> Document | None:
        self.get(source_id)
        return self.repo.document(source_id)

    def list(self) -> list[Source]:
        return self.repo.list()

    def forget(self, source_id: int) -> None:
        if not self.repo.delete(source_id):
            raise NotFoundError(f"Research source #{source_id} does not exist.")

    def _result(self, source_id: int, outcome: str, fetch: FetchResult) -> AddResult:
        source = self.repo.get(source_id)
        twin = self.repo.find_by_hash(source.content_sha256, source_id) if source.content_sha256 else None
        return AddResult(source, outcome, fetch, twin.id if twin else None)


def _source(row: sqlite3.Row) -> Source:
    return Source(
        id=row["id"], url=row["url"], final_url=row["final_url"], title=row["title"], status=row["status"],
        extraction=row["extraction"], http_status=row["http_status"], content_type=row["content_type"],
        bytes=row["bytes"], content_sha256=row["content_sha256"], detail=row["detail"], added_by=row["added_by"],
        created_at=row["created_at"], retrieved_at=row["retrieved_at"],
    )


STATUS_TEXT = {
    FetchOutcome.OK: "retrieved",
    FetchOutcome.INVALID_URL: "not retrieved: redirected to a refused address",
    FetchOutcome.BLOCKED_ADDRESS: "refused: local or private network address",
    FetchOutcome.ROBOTS_DISALLOWED: "not retrieved: the site's robots.txt disallows it",
    FetchOutcome.ROBOTS_UNAVAILABLE: "not retrieved: the site's robots.txt could not be read",
    FetchOutcome.AUTH_REQUIRED: "not retrieved: login required (Avite does not log in)",
    FetchOutcome.HTTP_ERROR: "not retrieved: the server returned an error",
    FetchOutcome.UNREACHABLE: "not retrieved: the site could not be reached",
    FetchOutcome.TIMEOUT: "not retrieved: timed out",
    FetchOutcome.TOO_LARGE: "not retrieved: page too large",
    FetchOutcome.UNSUPPORTED_TYPE: "not retrieved: not an HTML or text page",
    FetchOutcome.TOO_MANY_REDIRECTS: "not retrieved: too many redirects",
}
