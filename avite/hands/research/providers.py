"""Discovery providers (research R2): free, keyless, documented APIs only.

Each provider only BUILDS request URLs and PARSES responses; it never touches the
network. Requests go through ``Fetcher.fetch_api`` (the research and discovery network module),
which allows only the hosts listed here.

Metadata is copied from the provider's response, never invented. Missing fields
stay ``None``. Dates keep their real meaning ("published", "created" or
"last edited"), and are kept separate from Avite's own retrieval time.
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import quote, urlencode

from avite.errors import AviteError
from avite.security.validation import normalize_web_url

MAX_ABSTRACT = 600
_TAGS = re.compile(r"<[^>]+>")


@dataclass
class Candidate:
    provider: str
    title: str
    url: str | None  # None: nothing safe to fetch (shown, not selectable)
    query: str
    rank: int  # position in that provider's results (1 = first)
    authors: tuple[str, ...] = ()
    published: str | None = None  # as given by the provider (YYYY, YYYY-MM or YYYY-MM-DD)
    date_kind: str | None = None  # "published" | "created" | "last edited"
    abstract: str | None = None
    identifier: str | None = None  # e.g. "doi:10.1/x", "arXiv:2101.00001", "github:owner/repo"
    signal: str | None = None  # provider relevance signal, e.g. "score 12", "340 points"
    also_found_in: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    host: str
    min_interval: float  # seconds between requests (provider's published limit, with margin)
    max_requests_per_plan: int
    policy: str  # one line: the access condition this adapter follows
    attribution: str  # shown with results from this provider
    build: Callable[[str, int], str]
    parse: Callable[[str, str], list[Candidate]]


def _clean(text: str | None, limit: int | None = None) -> str | None:
    if not text:
        return None
    text = " ".join(html.unescape(_TAGS.sub(" ", text)).split())
    if not text:
        return None
    if limit and len(text) > limit:
        text = text[:limit - 3].rsplit(" ", 1)[0] + "..."
    return text


def safe_url(url: str | None) -> str | None:
    """A result URL is only kept if it passes the same validation as typed URLs."""
    if not url:
        return None
    try:
        return normalize_web_url(url)
    except AviteError:
        return None


def _date(value: str | None) -> str | None:
    if not value:
        return None
    match = re.match(r"^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?", value.strip())
    return "-".join(g for g in match.groups() if g) if match else None


# -- Wikipedia (MediaWiki Action API) -----------------------------------------------------------
def _wikipedia_build(query: str, limit: int) -> str:
    return "https://en.wikipedia.org/w/api.php?" + urlencode({
        "action": "query", "list": "search", "srsearch": query, "srlimit": limit, "format": "json",
        "formatversion": 2, "srprop": "snippet|timestamp", "maxlag": 5})


def _wikipedia_parse(body: str, query: str) -> list[Candidate]:
    data = json.loads(body)
    out = []
    for rank, hit in enumerate(data.get("query", {}).get("search", []), 1):
        title = _clean(hit.get("title"))
        if not title:
            continue
        out.append(Candidate(
            "wikipedia", title, safe_url("https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))), query, rank,
            published=_date(hit.get("timestamp")), date_kind="last edited" if hit.get("timestamp") else None,
            abstract=_clean(hit.get("snippet"), MAX_ABSTRACT), identifier=f"wikipedia:{hit['pageid']}" if hit.get("pageid") else None))
    return out


# -- arXiv (Atom) ------------------------------------------------------------------------------------
_ATOM = "{http://www.w3.org/2005/Atom}"


def _arxiv_build(query: str, limit: int) -> str:
    terms = " AND ".join(f"all:{t}" for t in query.split()[:6])
    return "https://export.arxiv.org/api/query?" + urlencode({"search_query": terms, "start": 0, "max_results": limit})


def _arxiv_parse(body: str, query: str) -> list[Candidate]:
    root = ET.fromstring(body)  # stdlib parser: no external entities are resolved
    out = []
    for rank, entry in enumerate(root.findall(f"{_ATOM}entry"), 1):
        raw_id = (entry.findtext(f"{_ATOM}id") or "").strip()
        match = re.search(r"arxiv\.org/abs/([^\s?#]+?)(v\d+)?$", raw_id)
        title = _clean(entry.findtext(f"{_ATOM}title"))
        if not title or not match:
            continue
        arxiv_id = match.group(1)
        out.append(Candidate(
            "arxiv", title, safe_url(f"https://arxiv.org/abs/{arxiv_id}"), query, rank,
            authors=tuple(a for a in (_clean(n.findtext(f"{_ATOM}name")) for n in entry.findall(f"{_ATOM}author")) if a),
            published=_date(entry.findtext(f"{_ATOM}published")), date_kind="published",
            abstract=_clean(entry.findtext(f"{_ATOM}summary"), MAX_ABSTRACT), identifier=f"arXiv:{arxiv_id}"))
    return out


# -- OpenAlex ------------------------------------------------------------------------------------------
def _openalex_build(query: str, limit: int) -> str:
    return "https://api.openalex.org/works?" + urlencode({"search": query, "per-page": limit})


def _inverted_abstract(index: dict | None) -> str | None:
    if not index:
        return None
    positions = sorted((pos, word) for word, places in index.items() for pos in places)
    return " ".join(word for _pos, word in positions)


def _openalex_parse(body: str, query: str) -> list[Candidate]:
    data = json.loads(body)
    out = []
    for rank, work in enumerate(data.get("results", []), 1):
        title = _clean(work.get("display_name") or work.get("title"))
        if not title:
            continue
        doi = (work.get("doi") or "").replace("https://doi.org/", "") or None
        landing = (work.get("primary_location") or {}).get("landing_page_url")
        score = work.get("relevance_score")
        out.append(Candidate(
            "openalex", title, safe_url(landing) or (safe_url(f"https://doi.org/{doi}") if doi else None), query, rank,
            authors=tuple(a for a in ((x.get("author") or {}).get("display_name") for x in work.get("authorships", []))
                          if a)[:10],
            published=_date(work.get("publication_date")) or (str(work["publication_year"]) if work.get("publication_year") else None),
            date_kind="published" if (work.get("publication_date") or work.get("publication_year")) else None,
            abstract=_clean(_inverted_abstract(work.get("abstract_inverted_index")), MAX_ABSTRACT),
            identifier=f"doi:{doi.lower()}" if doi else (f"openalex:{work['id'].rsplit('/', 1)[-1]}" if work.get("id") else None),
            signal=f"relevance {score:.0f}" if isinstance(score, (int, float)) else None))
    return out


# -- Crossref -------------------------------------------------------------------------------------------
def _crossref_build(query: str, limit: int) -> str:
    return "https://api.crossref.org/works?" + urlencode({
        "query": query, "rows": limit, "select": "DOI,title,author,issued,abstract,URL,score,type"})


def _crossref_parse(body: str, query: str) -> list[Candidate]:
    data = json.loads(body)
    out = []
    for rank, item in enumerate(data.get("message", {}).get("items", []), 1):
        title = _clean((item.get("title") or [None])[0])
        if not title:
            continue
        parts = ((item.get("issued") or {}).get("date-parts") or [[None]])[0]
        published = "-".join(f"{p:02d}" if i else str(p) for i, p in enumerate(parts) if isinstance(p, int)) or None
        doi = item.get("DOI")
        names = tuple(" ".join(x for x in (a.get("given"), a.get("family")) if x) or a.get("name", "")
                      for a in item.get("author", []))
        score = item.get("score")
        out.append(Candidate(
            "crossref", title, safe_url(item.get("URL")) or (safe_url(f"https://doi.org/{doi}") if doi else None), query,
            rank, authors=tuple(n for n in names if n)[:10], published=published, date_kind="published" if published else None,
            abstract=_clean(item.get("abstract"), MAX_ABSTRACT), identifier=f"doi:{doi.lower()}" if doi else None,
            signal=f"score {score:.0f}" if isinstance(score, (int, float)) else None))
    return out


# -- Hacker News (Algolia) ---------------------------------------------------------------------------------
def _hn_build(query: str, limit: int) -> str:
    return "https://hn.algolia.com/api/v1/search?" + urlencode({"query": query, "tags": "story", "hitsPerPage": limit})


def _hn_parse(body: str, query: str) -> list[Candidate]:
    data = json.loads(body)
    out = []
    for rank, hit in enumerate(data.get("hits", []), 1):
        title = _clean(hit.get("title"))
        object_id = hit.get("objectID")
        if not title or not object_id:
            continue
        discussion = f"https://news.ycombinator.com/item?id={object_id}"
        points = hit.get("points")
        out.append(Candidate(
            "hackernews", title, safe_url(hit.get("url")) or safe_url(discussion), query, rank,
            authors=(hit["author"],) if hit.get("author") else (), published=_date(hit.get("created_at")),
            date_kind="published" if hit.get("created_at") else None,
            abstract=f"Hacker News discussion: {discussion}", identifier=f"hn:{object_id}",
            signal=f"{points} points" if isinstance(points, int) else None))
    return out


# -- Stack Exchange (Stack Overflow) -------------------------------------------------------------------------
def _se_build(query: str, limit: int) -> str:
    return "https://api.stackexchange.com/2.3/search/advanced?" + urlencode({
        "order": "desc", "sort": "relevance", "q": query, "site": "stackoverflow", "pagesize": limit})


def _se_parse(body: str, query: str) -> list[Candidate]:
    data = json.loads(body)
    out = []
    for rank, item in enumerate(data.get("items", []), 1):
        title = _clean(item.get("title"))
        if not title or not item.get("question_id"):
            continue
        created = item.get("creation_date")
        when = datetime.fromtimestamp(created, timezone.utc).date().isoformat() if isinstance(created, int) else None
        owner = (item.get("owner") or {}).get("display_name")
        answered = "answered" if item.get("is_answered") else "unanswered"
        out.append(Candidate(
            "stackexchange", title, safe_url(item.get("link")), query, rank,
            authors=(_clean(owner),) if owner else (), published=when, date_kind="published" if when else None,
            abstract=f"Stack Overflow question ({answered}); tags: {', '.join(item.get('tags', [])[:6]) or 'none'}",
            identifier=f"stackoverflow:{item['question_id']}",
            signal=f"score {item['score']}" if isinstance(item.get("score"), int) else None))
    return out


def se_backoff(body: str) -> float | None:
    """Stack Exchange asks clients to wait 'backoff' seconds before the next call."""
    try:
        value = json.loads(body).get("backoff")
    except ValueError:
        return None
    return float(value) if isinstance(value, (int, float)) else None


# -- GitHub repository search --------------------------------------------------------------------------------
def _github_build(query: str, limit: int) -> str:
    return "https://api.github.com/search/repositories?" + urlencode({"q": query, "per_page": limit})


def _github_parse(body: str, query: str) -> list[Candidate]:
    data = json.loads(body)
    out = []
    for rank, repo in enumerate(data.get("items", []), 1):
        name = repo.get("full_name")
        if not name:
            continue
        stars = repo.get("stargazers_count")
        lang = repo.get("language")
        out.append(Candidate(
            "github", name, safe_url(repo.get("html_url")), query, rank,
            authors=((repo.get("owner") or {}).get("login"),) if (repo.get("owner") or {}).get("login") else (),
            published=_date(repo.get("created_at")), date_kind="created" if repo.get("created_at") else None,
            abstract=_clean(repo.get("description"), MAX_ABSTRACT), identifier=f"github:{name}",
            signal=", ".join(x for x in (f"{stars} stars" if isinstance(stars, int) else None, lang) if x) or None))
    return out


# Access conditions verified from the providers' official documentation on 2026-11-27
# (see docs/design-notes.md, "R2 provider policies"). Spacing includes a safety margin.
PROVIDERS: dict[str, Provider] = {p.key: p for p in (
    Provider("wikipedia", "Wikipedia", "en.wikipedia.org", 6.0, 2,
             "MediaWiki Action API: no key; sequential; maxlag; without contact info in the User-Agent a client "
             "is 'unidentified' (10 requests/min), so Avite waits 6 s between requests",
             "Wikipedia (CC BY-SA 4.0)", _wikipedia_build, _wikipedia_parse),
    Provider("arxiv", "arXiv", "export.arxiv.org", 3.5, 2,
             "arXiv API terms: no more than one request every 3 seconds, one connection at a time",
             "Thank you to arXiv for use of its open access interoperability.", _arxiv_build, _arxiv_parse),
    Provider("openalex", "OpenAlex", "api.openalex.org", 1.0, 2,
             "OpenAlex: basic queries need no key; keyless budget is about 100 searches per day per IP "
             "(shared), so Avite caps itself at 20 per session",
             "OpenAlex (CC0)", _openalex_build, _openalex_parse),
    Provider("crossref", "Crossref", "api.crossref.org", 1.1, 2,
             "Crossref public pool: 1 query per second, one request at a time",
             "Crossref metadata (abstracts may be copyrighted by their publishers)", _crossref_build, _crossref_parse),
    Provider("hackernews", "Hacker News", "hn.algolia.com", 1.0, 2,
             "HN Search API (Algolia): at most 10,000 requests per hour per IP",
             "Hacker News via Algolia", _hn_build, _hn_parse),
    Provider("stackexchange", "Stack Overflow", "api.stackexchange.com", 1.0, 2,
             "Stack Exchange API v2.3 without a key: 300 requests/day per IP (shared); 'backoff' honoured; "
             "no identical request twice within a minute",
             "Stack Overflow (CC BY-SA; see each question for its author)", _se_build, _se_parse),
    Provider("github", "GitHub", "api.github.com", 6.0, 2,
             "GitHub REST search without authentication: 10 requests per minute per IP; User-Agent required; "
             "retry-after / X-RateLimit-Reset honoured",
             "GitHub", _github_build, _github_parse),
)}

API_HOSTS = frozenset(p.host for p in PROVIDERS.values())
