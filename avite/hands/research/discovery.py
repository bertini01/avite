"""Research R2: plan -> user approval -> discovery -> candidates -> user selection -> R1 fetch.

* Source selection is deterministic (keyword rules with stated reasons) and replaceable.
* Plans are built by rules; the local model may optionally propose sub-questions and
  queries, which are validated and labelled as model-suggested in the plan.
* Nothing is sent until the user approves the exact outgoing queries. Email addresses,
  phone numbers and links are removed from queries; contact names are flagged.
* Discovery uses only ``Fetcher.fetch_api`` (approved API hosts), respects each
  provider's spacing, quota and backoff, and runs one task at a time.
* Candidates are deduplicated across providers; metadata is never invented.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Protocol, Sequence

from avite.errors import AviteError, ValidationError
from avite.hands.research.fetch import Fetcher, FetchOutcome
from avite.hands.research.providers import API_HOSTS, PROVIDERS, Candidate, se_backoff
from avite.hands.research.sources import canonical_url
from avite.hands.research.usage import openalex_allowance_left

MAX_QUESTION = 500
MAX_QUERY_WORDS = 8
MAX_QUERIES = 8
RESULTS_PER_QUERY = 5
# Per-session request caps, well under each provider's anonymous quota (verified 2026-11-27).
SESSION_CAPS = {"openalex": 20, "stackexchange": 40, "github": 20}
DEFAULT_BACKOFF = 60.0  # seconds, when a provider rate-limits without saying how long (arXiv does this)

_STOP = set("""a an and are as at be been being but by can could did do does doing for from had has have how i if in
into is it its me my of on or our please research find investigate look up search tell about what which who whom why
when where will with would you your us we the this that these those there their them they than then to vs versus
some any more most best good current currently latest new recent available exist existing between should
say says said tell know does did""".split())

# Topic-only providers do full-text or AND-matching search: research jargon ("evidence", "fix",
# "error") and long queries return nothing or noise (measured 2026-11-27: GitHub 0 results for a
# 6-word query; Wikipedia returned "Google", "Africa"). They get short topic queries.
_META = set("""evidence research researchers study studies paper papers impact effect effects analysis review
data fix fixing error errors issue issues problem problems solve solution solutions help""".split())
_TOPIC_LIMIT = {"wikipedia": 4, "github": 3, "hackernews": 3}  # AND-matching search: fewer words


def shape_query(terms: Sequence[str], provider: str) -> str:
    """Meta-words are dropped for every provider except Stack Overflow, where "error" or "fix"
    describe the question; topic-only providers also get a short query."""
    if provider == "stackexchange":
        return " ".join(terms)
    topical = [t for t in terms if t.strip('"').lower() not in _META] or list(terms)
    limit = _TOPIC_LIMIT.get(provider)
    return " ".join(topical[:limit] if limit else topical)

_RULES: Sequence[tuple[str, re.Pattern, str]] = (
    ("academic", re.compile(r"\b(research(ers)?|stud(y|ies)|papers?|evidence|clinical|trials?|meta-?analysis|journals?|"
                            r"peer[- ]reviewed|literature|dataset|scientific|theory|hypothesis|survey of|citations?|doi|"
                            r"epidemiolog\w*|disease|medic\w+|health|climate|economics|policy|impact of)\b", re.I),
     "the question mentions research, studies or evidence"),
    ("arxiv_topics", re.compile(r"\b(machine learning|deep learning|neural|transformers?|llms?|language models?|"
                                r"algorithms?|quantum|physics|mathematic\w*|statistic\w*|computer vision|"
                                r"reinforcement learning|cryptograph\w*|robotics?)\b", re.I),
     "the topic is covered by arXiv (CS, physics, maths, statistics)"),
    ("programming", re.compile(r"\b(python|javascript|typescript|java|c\+\+|c#|rust|golang|sql|sqlite|postgres\w*|docker|"
                               r"kubernetes|apis?|librar(y|ies)|frameworks?|packages?|npm|pip|errors?|exceptions?|"
                               r"stack ?trace|bugs?|compil\w+|functions?|regex|git|django|flask|react|node\.?js|linux|"
                               r"powershell|code|coding|programming|software|open[- ]source|repositor(y|ies)|sdk)\b", re.I),
     "the question is about software or programming"),
    ("tech_discussion", re.compile(r"\b(startups?|saas|founders?|venture|vc|tech industry|product launch|"
                                   r"developer tools|silicon valley|hacker news|tech companies|fintech|edtech)\b", re.I),
     "the question is about technology business or tech community discussion"),
)

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{7,}\d)(?!\w)")
_LINK = re.compile(r"https?://\S+|www\.\S+", re.I)


@dataclass(frozen=True)
class Selection:
    providers: tuple[str, ...]
    reasons: dict[str, str]


class SourceSelector(Protocol):
    def select(self, question: str) -> Selection: ...


class RuleSelector:
    """Deterministic, explainable provider choice. Replace with any SourceSelector."""

    def select(self, question: str) -> Selection:
        hits = {name: reason for name, pattern, reason in _RULES if pattern.search(question)}
        chosen: dict[str, str] = {}
        if "programming" in hits:
            chosen["stackexchange"] = hits["programming"]
            chosen["github"] = hits["programming"]
        if "academic" in hits or "arxiv_topics" in hits:
            reason = hits.get("academic") or hits["arxiv_topics"]
            chosen["openalex"] = reason
            if "arxiv_topics" in hits:
                chosen["arxiv"] = hits["arxiv_topics"]
            if "academic" in hits:
                chosen["crossref"] = hits["academic"]
        if "tech_discussion" in hits:
            chosen["hackernews"] = hits["tech_discussion"]
        if not chosen or not ("programming" in hits and len(hits) == 1):
            chosen = {"wikipedia": "background and definitions for the topic", **chosen}
        ordered = tuple(k for k in PROVIDERS if k in chosen)[:4]  # stable order, at most four providers
        return Selection(ordered, {k: chosen[k] for k in ordered})


@dataclass
class PlannedQuery:
    provider: str
    query: str
    url: str
    origin: str = "rules"  # "rules" | "model" | "user"


@dataclass
class ResearchPlan:
    question: str
    objective: str
    subquestions: list[str]
    queries: list[PlannedQuery]
    reasons: dict[str, str]
    privacy_notes: list[str] = field(default_factory=list)
    status: str = "draft"  # draft | approved | done | cancelled

    @property
    def providers(self) -> list[str]:
        return list(dict.fromkeys(q.provider for q in self.queries))


def keywords(text: str) -> list[str]:
    phrases = re.findall(r'"([^"]{2,60})"', text)
    rest = re.sub(r'"[^"]*"', " ", text)
    words = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9+#.'-]*", rest) if w.lower() not in _STOP and len(w) > 1]
    seen, out = set(), []
    for term in [f'"{p}"' for p in phrases] + [w.strip(".'") for w in words]:
        if term and term.lower() not in seen:
            seen.add(term.lower())
            out.append(term)
    return out[:MAX_QUERY_WORDS]


def screen_privacy(text: str, contact_names: Iterable[str] = ()) -> tuple[str, list[str]]:
    """Remove emails, phone numbers and links from text that will leave the PC; flag contact names."""
    notes = []
    for pattern, label in ((_EMAIL, "an email address"), (_LINK, "a link"), (_PHONE, "a phone number")):
        if pattern.search(text):
            text = pattern.sub(" ", text)
            notes.append(f"removed {label} from the outgoing queries")
    lowered = f" {text.lower()} "
    for name in contact_names:
        if name and re.search(rf"(?<!\w){re.escape(name.lower())}(?!\w)", lowered):
            notes.append(f"the question mentions your contact '{name}'; that name WOULD be sent. Edit the "
                         "queries if you don't want that")
    return " ".join(text.split()), notes


class ModelPlanner(Protocol):
    def propose(self, question: str) -> tuple[str, list[str], list[str]] | None:
        """(objective, subquestions, short keyword queries) or None."""


class Planner:
    def __init__(self, selector: SourceSelector | None = None, model: ModelPlanner | None = None) -> None:
        self.selector = selector or RuleSelector()
        self.model = model

    def plan(self, question: str, *, contact_names: Iterable[str] = (), providers: Sequence[str] | None = None) -> ResearchPlan:
        question = " ".join(question.split())
        if not question:
            raise ValidationError("Usage: research plan <your research question>")
        if len(question) > MAX_QUESTION:
            raise ValidationError(f"The question is too long (maximum {MAX_QUESTION} characters).")
        screened, notes = screen_privacy(question, contact_names)
        selection = self.selector.select(screened)
        chosen = list(providers) if providers else list(selection.providers)
        reasons = {p: selection.reasons.get(p, "chosen by you") for p in chosen}
        base_terms = keywords(screened)
        base = " ".join(base_terms)
        if not base:
            raise ValidationError("The question has no searchable words left (after removing personal details).")
        objective = f"Find sources about: {screened.rstrip('?.! ')}"
        subquestions = [s.strip().rstrip("?") + "?" for s in re.split(r"\?\s+|;\s+|\band also\b", screened) if s.strip()][:3]
        extra: list[tuple[str, str]] = []
        if self.model is not None:
            try:
                proposed = self.model.propose(screened)
            except AviteError:
                proposed = None
            if proposed:
                objective, model_subs, model_queries = proposed
                subquestions = model_subs or subquestions
                for q in model_queries:
                    cleaned, extra_notes = screen_privacy(q, contact_names)
                    words = keywords(cleaned)
                    if words and not extra_notes:
                        extra.append((words, "model"))
        queries: list[PlannedQuery] = []
        for provider in chosen:
            for terms, origin in [(base_terms, "rules")] + extra:
                if sum(1 for q in queries if q.provider == provider) >= PROVIDERS[provider].max_requests_per_plan:
                    break
                text = shape_query(terms, provider)
                if any(q.provider == provider and q.query.lower() == text.lower() for q in queries):
                    continue
                queries.append(PlannedQuery(provider, text, PROVIDERS[provider].build(text, RESULTS_PER_QUERY), origin))
        return ResearchPlan(question, objective, subquestions, queries[:MAX_QUERIES], reasons, notes)


def set_query(plan: ResearchPlan, index: int, text: str, contact_names: Iterable[str] = ()) -> None:
    if not 1 <= index <= len(plan.queries):
        raise ValidationError(f"There is no query {index}.")
    cleaned, notes = screen_privacy(text, contact_names)
    words = keywords(cleaned)
    if not words:
        raise ValidationError("That query has no searchable words.")
    q = plan.queries[index - 1]
    text = " ".join(words)
    plan.queries[index - 1] = PlannedQuery(q.provider, text, PROVIDERS[q.provider].build(text, RESULTS_PER_QUERY), "user")
    plan.privacy_notes = [n for n in plan.privacy_notes if "contact" not in n] + notes
    plan.status = "draft"


def drop_query(plan: ResearchPlan, index: int) -> None:
    if not 1 <= index <= len(plan.queries):
        raise ValidationError(f"There is no query {index}.")
    del plan.queries[index - 1]
    plan.status = "draft"


# -- discovery ------------------------------------------------------------------------------------
@dataclass
class RequestReport:
    provider: str
    query: str
    outcome: str
    count: int = 0
    detail: str = ""


@dataclass
class DiscoveryResult:
    candidates: list[Candidate]
    reports: list[RequestReport]
    duplicates_merged: int


def candidate_key(c: Candidate) -> str:
    if c.identifier and c.identifier.startswith(("doi:", "arXiv:")):
        return c.identifier.lower()
    if c.url:
        try:
            return "url:" + canonical_url(c.url)
        except AviteError:
            pass
    return "title:" + re.sub(r"[^a-z0-9]", "", c.title.lower()) + ":" + (c.published or "")[:4]


def deduplicate(candidates: Sequence[Candidate]) -> tuple[list[Candidate], int]:
    """Merge the same work found by several providers. DOI/arXiv ids first, then URL, then title+year."""
    kept: dict[str, Candidate] = {}
    titles: dict[str, Candidate] = {}
    merged = 0
    for c in candidates:
        key = candidate_key(c)
        title_key = re.sub(r"[^a-z0-9]", "", c.title.lower())
        twin = kept.get(key) or (titles.get(title_key) if len(title_key) >= 25 else None)
        if twin is not None:
            if c.provider != twin.provider and c.provider not in twin.also_found_in:
                twin.also_found_in.append(c.provider)
            for attr in ("abstract", "published", "url", "identifier"):  # fill gaps only from real data
                if getattr(twin, attr) is None and getattr(c, attr) is not None:
                    setattr(twin, attr, getattr(c, attr))
            if not twin.authors and c.authors:
                twin.authors = c.authors
            merged += 1
            continue
        kept[key] = c
        if len(title_key) >= 25:
            titles[title_key] = c
    return list(kept.values()), merged


def term_overlap(question: str, c: Candidate) -> tuple[int, int]:
    terms = {t.strip('"').lower() for t in keywords(question)}
    text = f"{c.title} {c.abstract or ''}".lower()
    return sum(1 for t in terms if t in text), len(terms)


class DiscoveryService:
    def __init__(self, fetcher: Fetcher, *, clock: Callable[[], float] = time.monotonic, usage=None) -> None:
        self.fetcher = fetcher
        self.usage = usage  # UsageLedger: persistent daily caps (OpenAlex, Stack Exchange)
        self._clock = clock
        self._running = threading.Lock()
        self._backoff_until: dict[str, float] = {}
        self._used: dict[str, int] = {}

    def run(self, plan: ResearchPlan) -> DiscoveryResult:
        if plan.status != "approved":
            raise ValidationError("The plan has not been approved. Review it and type 'research run'.")
        if not self._running.acquire(blocking=False):
            raise ValidationError("A discovery task is already running. Wait for it to finish.")
        try:
            found: list[Candidate] = []
            reports: list[RequestReport] = []
            for pq in plan.queries:
                reports.append(self._one(pq, found))
            candidates, merged = deduplicate(found)
            plan.status = "done"
            return DiscoveryResult(candidates, reports, merged)
        finally:
            self._running.release()

    def _one(self, pq: PlannedQuery, found: list[Candidate]) -> RequestReport:
        provider = PROVIDERS[pq.provider]
        if self._backoff_until.get(provider.key, 0) > self._clock():
            wait = self._backoff_until[provider.key] - self._clock()
            return RequestReport(provider.key, pq.query, "skipped", detail=f"provider asked to wait {wait:.0f}s more")
        cap = SESSION_CAPS.get(provider.key)
        if cap is not None and self._used.get(provider.key, 0) >= cap:
            return RequestReport(provider.key, pq.query, "skipped", detail="session quota reached; try again later")
        if self.usage is not None:
            reason = self.usage.blocked(provider.key)
            if reason:
                return RequestReport(provider.key, pq.query, "skipped", detail=reason)
        result = None
        for attempt in range(2):
            self._used[provider.key] = self._used.get(provider.key, 0) + 1
            result = self.fetcher.fetch_api(pq.url, allowed_hosts=API_HOSTS, min_interval=provider.min_interval)
            if self.usage is not None:
                self.usage.record(provider.key)  # every request made counts, whatever its outcome
            transient = result.outcome in (FetchOutcome.TIMEOUT, FetchOutcome.UNREACHABLE) or (
                result.outcome is FetchOutcome.HTTP_ERROR and (result.http_status or 0) >= 500)
            if not transient or attempt:
                break
        if result.outcome is FetchOutcome.RATE_LIMITED:
            self._backoff_until[provider.key] = self._clock() + (result.retry_after or DEFAULT_BACKOFF)
            if provider.key == "openalex" and self.usage is not None:
                self.usage.mark_exhausted(provider.key)  # 429 = allowance used: stop until midnight UTC
            return RequestReport(provider.key, pq.query, "rate_limited", detail=result.detail)
        if provider.key == "openalex" and self.usage is not None and not openalex_allowance_left(result.rate_headers):
            self.usage.mark_exhausted(provider.key)  # the provider says another search would not fit today
        if not result.ok:
            return RequestReport(provider.key, pq.query, str(result.outcome), detail=result.detail)
        if provider.key == "stackexchange":
            backoff = se_backoff(result.text)
            if backoff:
                self._backoff_until[provider.key] = self._clock() + backoff
        try:
            items = provider.parse(result.text, pq.query)
        except Exception as exc:  # malformed provider response: report it, keep the other providers going
            return RequestReport(provider.key, pq.query, "malformed_response", detail=f"{type(exc).__name__}: {exc}"[:150])
        found.extend(items)
        return RequestReport(provider.key, pq.query, "ok", len(items))
