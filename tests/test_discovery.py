"""Research R2: source selection, planning, privacy, approval, providers, dedup, failures, R1 integration.
No internet: provider responses are recorded fixtures; fetch_api guards use an injected opener."""

import gzip
import io
import json
import urllib.error
from datetime import datetime, timezone
from email.message import Message

import pytest

from avite.core.commands import Origin
from avite.core.lifecycle import build_app
from avite.hands.research.discovery import (
    DiscoveryService, Planner, RuleSelector, deduplicate, keywords, screen_privacy, set_query,
)
from avite.hands.research.fetch import Fetcher, FetchLimits, FetchOutcome, FetchResult
from avite.hands.research.providers import API_HOSTS, PROVIDERS, Candidate
from avite.memory.database import MIGRATIONS, SCHEMA_VERSION, Database

# -- recorded provider responses (trimmed from real responses) -----------------------------------
WIKI = json.dumps({"query": {"search": [{"pageid": 25445, "title": "Mobile money in Rwanda",
                                         "snippet": "<span class=\"searchmatch\">Mobile</span> money is widely used",
                                         "timestamp": "2026-10-01T12:00:00Z"}]}})
ARXIV = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/abs/2101.00001v3</id><title> Fintech adoption
 in East Africa </title><summary>We study adoption.</summary><published>2021-01-01T00:00:00Z</published>
<author><name>A. Uwase</name></author><author><name>B. Mugisha</name></author></entry>
<entry><id>http://arxiv.org/abs/9999.99999</id><title></title></entry></feed>"""
OPENALEX = json.dumps({"results": [
    {"id": "https://openalex.org/W1", "doi": "https://doi.org/10.1234/ABC", "display_name": "Mobile money and households",
     "publication_date": "2019-05-02", "authorships": [{"author": {"display_name": "C. Habimana"}}],
     "abstract_inverted_index": {"money": [1], "Mobile": [0], "matters": [2]}, "relevance_score": 42.7,
     "primary_location": {"landing_page_url": "https://journal.example/article/1"}},
    {"id": "https://openalex.org/W2", "doi": None, "display_name": "Untitled data note", "authorships": []}]})
CROSSREF = json.dumps({"message": {"items": [
    {"DOI": "10.1234/abc", "title": ["Mobile money and households"], "author": [{"given": "C.", "family": "Habimana"}],
     "issued": {"date-parts": [[2019, 5]]}, "URL": "https://doi.org/10.1234/abc", "score": 31.0,
     "abstract": "<jats:p>Households use <jats:italic>mobile</jats:italic> money.</jats:p>"},
    {"DOI": "10.9/x", "title": ["Item with nothing else"]}]}})
HN = json.dumps({"hits": [{"objectID": "42", "title": "Show HN: Mobile money API", "url": "javascript:alert(1)",
                           "author": "pg", "created_at": "2024-02-02T10:00:00Z", "points": 120}]})
SE = json.dumps({"items": [{"question_id": 7, "title": "How to call M-Pesa API from Python &amp; handle errors?",
                            "link": "https://stackoverflow.com/questions/7/x", "creation_date": 1700000000, "score": 5,
                            "is_answered": True, "tags": ["python", "api"], "owner": {"display_name": "dev"}}],
                 "quota_remaining": 280, "backoff": 10})
GITHUB = json.dumps({"items": [{"full_name": "org/momo-sdk", "html_url": "https://github.com/org/momo-sdk",
                                "description": "Mobile money SDK", "owner": {"login": "org"},
                                "created_at": "2022-03-04T00:00:00Z", "stargazers_count": 99, "language": "Python"}]})
FIXTURES = {"en.wikipedia.org": WIKI, "export.arxiv.org": ARXIV, "api.openalex.org": OPENALEX,
            "api.crossref.org": CROSSREF, "hn.algolia.com": HN, "api.stackexchange.com": SE, "api.github.com": GITHUB}


class FakeNet:
    """Stands in for Fetcher: scripted fetch_api responses per host, R1 pages per URL."""

    def __init__(self):
        self.api_calls, self.page_calls = [], []
        self.api = {h: [("ok", body)] for h, body in FIXTURES.items()}

    def fetch_api(self, url, *, allowed_hosts, min_interval, **kw):
        from urllib.parse import urlsplit

        host = urlsplit(url).hostname
        assert host in allowed_hosts and allowed_hosts == API_HOSTS
        assert min_interval == next(p.min_interval for p in PROVIDERS.values() if p.host == host)
        self.api_calls.append(url)
        script = self.api[host]
        kind, value = script.pop(0) if len(script) > 1 else script[0]
        if kind == "ok":
            return FetchResult(url, url, FetchOutcome.OK, "now", 200, "application/json", "utf-8", value, len(value))
        if kind == "rate":
            return FetchResult(url, url, FetchOutcome.RATE_LIMITED, "now", 429, detail="slow down", retry_after=value)
        return FetchResult(url, url, FetchOutcome(kind), "now", value, detail=kind)

    def fetch(self, url):
        self.page_calls.append(url)
        if "192.168." in url:
            return FetchResult(url, url, FetchOutcome.BLOCKED_ADDRESS, "now", detail="private")
        text = "<main><p>" + "Readable article text. " * 10 + "</p></main>"
        return FetchResult(url, url, FetchOutcome.OK, "2026-11-27T09:00:00+00:00", 200, "text/html", "utf-8", text, len(text))


# -- selection --------------------------------------------------------------------------------------
@pytest.mark.parametrize("question, must, must_not", [
    ("What does the research evidence say about malaria vaccines?", {"openalex", "crossref", "wikipedia"}, {"github"}),
    ("Recent studies on transformer language models for low-resource languages", {"arxiv", "openalex"}, {"stackexchange"}),
    ("How do I fix a sqlite database locked error in python", {"stackexchange", "github"}, {"wikipedia", "arxiv"}),
    ("Fintech startups in Rwanda and their founders", {"hackernews", "wikipedia"}, {"arxiv"}),
    ("History of Kigali", {"wikipedia"}, {"github", "arxiv", "openalex"}),
])
def test_rule_based_selection(question, must, must_not):
    selection = RuleSelector().select(question)
    assert must <= set(selection.providers) and not (must_not & set(selection.providers))
    assert len(selection.providers) <= 4 and all(selection.reasons[p] for p in selection.providers)


def test_keywords_drop_filler_and_keep_phrases():
    assert keywords('What are the best "mobile money" apps in Rwanda?') == ['"mobile money"', "apps", "Rwanda"]
    assert len(keywords(" ".join(f"word{i}" for i in range(30)))) == 8


# -- planning and privacy ---------------------------------------------------------------------------
def test_plan_contents_and_urls():
    plan = Planner().plan("Research evidence on mobile money adoption in Rwanda; impact on households")
    assert plan.status == "draft" and plan.objective.startswith("Find sources about")
    assert len(plan.subquestions) == 2 and plan.queries
    for q in plan.queries:
        assert q.origin == "rules" and q.url.startswith(f"https://{PROVIDERS[q.provider].host}/")
        assert "Research" not in q.query.split() and len(q.query.split()) <= 8


def test_personal_details_never_leave_the_pc():
    plan = Planner().plan("Email jane.doe@example.com or call +250 788 123 456 about https://x.example/a?id=9 "
                          "mobile money research with Sam", contact_names=["Sam", "Jordan"])
    sent = " ".join(q.url + q.query for q in plan.queries)
    for secret in ["jane.doe", "example.com", "788", "123", "x.example"]:
        assert secret not in sent
    notes = " ".join(plan.privacy_notes)
    assert "email address" in notes and "phone number" in notes and "link" in notes and "'Sam'" in notes
    assert "Jordan" not in notes


def test_screen_privacy_alone():
    text, notes = screen_privacy("contact me at a@b.co please")
    assert "a@b.co" not in text and notes


def test_empty_or_oversized_question():
    from avite.errors import ValidationError

    with pytest.raises(ValidationError):
        Planner().plan("   ")
    with pytest.raises(ValidationError):
        Planner().plan("x" * 600)
    with pytest.raises(ValidationError):
        Planner().plan("what is the")  # nothing searchable


class FakeModelPlanner:
    def __init__(self, out):
        self.out, self.calls = out, 0

    def propose(self, question):
        self.calls += 1
        return self.out


def test_model_suggestions_are_validated_and_labelled():
    model = FakeModelPlanner(("Understand mobile money adoption", ["Who uses it?", "What drives adoption?"],
                              ["mobile money adoption drivers", "call 0788123456 now", "  "]))
    plan = Planner(model=model).plan("research mobile money in Rwanda")
    origins = {q.origin for q in plan.queries}
    assert origins == {"rules", "model"} and plan.objective == "Understand mobile money adoption"
    assert not any("0788" in q.url for q in plan.queries)  # the model's query with a phone number was dropped
    assert all(sum(1 for q in plan.queries if q.provider == p) <= PROVIDERS[p].max_requests_per_plan for p in plan.providers)


def test_model_failure_falls_back_to_rules():
    plan = Planner(model=FakeModelPlanner(None)).plan("research mobile money in Rwanda")
    assert plan.queries and {q.origin for q in plan.queries} == {"rules"}


def test_user_edit_is_rescreened():
    plan = Planner().plan("mobile money research")
    set_query(plan, 1, "momo fees me@x.org", ["Sam"])
    assert plan.queries[0].origin == "user" and "x.org" not in plan.queries[0].url


# -- providers: parsing real-shaped responses, never inventing metadata --------------------------------
def parse(key):
    return PROVIDERS[key].parse(FIXTURES[PROVIDERS[key].host], "q")


def test_wikipedia_parse():
    (c,) = parse("wikipedia")
    assert c.url == "https://en.wikipedia.org/wiki/Mobile_money_in_Rwanda" and c.abstract == "Mobile money is widely used"
    assert (c.published, c.date_kind, c.authors) == ("2026-10-01", "last edited", ())  # an edit date, not publication


def test_arxiv_parse_strips_version_and_skips_broken_entries():
    (c,) = parse("arxiv")
    assert c.identifier == "arXiv:2101.00001" and c.url == "https://arxiv.org/abs/2101.00001"
    assert c.title == "Fintech adoption in East Africa" and c.authors == ("A. Uwase", "B. Mugisha")
    assert (c.published, c.date_kind) == ("2021-01-01", "published")


def test_openalex_parse_rebuilds_abstract_and_keeps_gaps_empty():
    full, sparse = parse("openalex")
    assert full.abstract == "Mobile money matters" and full.identifier == "doi:10.1234/abc"
    assert full.url == "https://journal.example/article/1" and full.signal == "relevance 43"
    assert (sparse.url, sparse.published, sparse.date_kind, sparse.authors, sparse.abstract) == (None, None, None, (), None)


def test_crossref_parse_partial_dates_and_markup():
    full, sparse = parse("crossref")
    assert full.published == "2019-05" and full.abstract == "Households use mobile money."
    assert full.authors == ("C. Habimana",)
    assert sparse.published is None and sparse.authors == () and sparse.url == "https://doi.org/10.9/x"


def test_unsafe_result_url_falls_back_to_discussion_link():
    (c,) = parse("hackernews")
    assert c.url == "https://news.ycombinator.com/item?id=42" and c.signal == "120 points"


def test_stackexchange_and_github_parse():
    (se,) = parse("stackexchange")
    assert se.title == "How to call M-Pesa API from Python & handle errors?" and se.published == "2023-11-14"
    (gh,) = parse("github")
    assert (gh.identifier, gh.date_kind, gh.published) == ("github:org/momo-sdk", "created", "2022-03-04")


def test_malicious_xml_is_not_expanded():
    bomb = ('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
            '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/1</id><title>&b;</title></entry></feed>')
    try:
        out = PROVIDERS["arxiv"].parse(bomb, "q")
    except Exception:
        return  # refusing the document is fine
    assert all(len(c.title) < 1000 for c in out)


# -- deduplication ------------------------------------------------------------------------------------
def test_same_work_across_providers_is_merged():
    oa, cr = parse("openalex")[0], parse("crossref")[0]
    merged, count = deduplicate([oa, cr, parse("github")[0]])
    assert count == 1 and len(merged) == 2
    assert merged[0].provider == "openalex" and merged[0].also_found_in == ["crossref"]


def test_dedup_by_url_and_title_but_not_distinct_works():
    a = Candidate("wikipedia", "Kigali", "https://en.wikipedia.org/wiki/Kigali", "q", 1)
    b = Candidate("hackernews", "Kigali (city)", "https://EN.wikipedia.org/wiki/Kigali#History", "q", 1)
    c = Candidate("openalex", "A very long identical paper title about money", None, "q", 1, published="2020")
    d = Candidate("crossref", "A very long identical paper title about money", None, "q", 2, published="2020",
                  abstract="real abstract")
    e = Candidate("crossref", "Another paper entirely different here", None, "q", 3)
    merged, count = deduplicate([a, b, c, d, e])
    assert count == 2 and len(merged) == 3
    assert next(m for m in merged if m.provider == "openalex").abstract == "real abstract"  # gap filled from real data


# -- discovery service: failures, rate limits, quotas, single task -------------------------------------
def approved_plan(providers):
    plan = Planner().plan("mobile money research evidence python startups", providers=providers)
    plan.status = "approved"
    return plan


def test_run_requires_approval():
    from avite.errors import ValidationError

    net = FakeNet()
    with pytest.raises(ValidationError):
        DiscoveryService(net).run(Planner().plan("mobile money research"))
    assert net.api_calls == []


def test_provider_failures_do_not_stop_others():
    net = FakeNet()
    net.api["api.openalex.org"] = [("ok", "{not json")]
    net.api["api.github.com"] = [("timeout", None), ("timeout", None)]
    net.api["api.crossref.org"] = [("http_error", 503), ("ok", CROSSREF)]  # transient: retried once
    result = DiscoveryService(net).run(approved_plan(["openalex", "github", "crossref", "wikipedia"]))
    outcomes = {r.provider: r.outcome for r in result.reports}
    assert outcomes == {"openalex": "malformed_response", "github": "timeout", "crossref": "ok", "wikipedia": "ok"}
    assert sum(1 for u in net.api_calls if "github" in u) == 2  # one retry, no more
    assert result.candidates


def test_rate_limit_backoff_skips_further_requests():
    now = [1000.0]
    net = FakeNet()
    net.api["api.github.com"] = [("rate", 120.0)]
    service = DiscoveryService(net, clock=lambda: now[0])
    service.run(approved_plan(["github"]))
    calls = len(net.api_calls)
    result = service.run(approved_plan(["github"]))
    assert result.reports[0].outcome == "skipped" and len(net.api_calls) == calls
    now[0] += 121
    service.run(approved_plan(["github"]))
    assert len(net.api_calls) > calls


def test_stackexchange_backoff_field_is_honoured():
    now = [0.0]
    net = FakeNet()
    service = DiscoveryService(net, clock=lambda: now[0])
    service.run(approved_plan(["stackexchange"]))
    assert service.run(approved_plan(["stackexchange"])).reports[0].outcome == "skipped"  # backoff 10 s
    now[0] = 11
    assert service.run(approved_plan(["stackexchange"])).reports[0].outcome == "ok"


def test_session_quota(monkeypatch):
    import avite.hands.research.discovery as d

    monkeypatch.setitem(d.SESSION_CAPS, "openalex", 1)
    net = FakeNet()
    service = DiscoveryService(net)
    service.run(approved_plan(["openalex"]))
    assert service.run(approved_plan(["openalex"])).reports[0].outcome == "skipped"


def test_only_one_discovery_at_a_time():
    from avite.errors import ValidationError

    service = DiscoveryService(FakeNet())
    service._running.acquire()
    with pytest.raises(ValidationError, match="already running"):
        service.run(approved_plan(["wikipedia"]))


# -- fetch_api guards (injected opener: no network) ----------------------------------------------------
class FakeResponse(io.BytesIO):
    def __init__(self, body, headers, status=200):
        super().__init__(body)
        self.status, self.headers = status, headers


def _headers(**kv):
    m = Message()
    for k, v in kv.items():
        m[k.replace("_", "-")] = v
    return m


class FakeOpener:
    def __init__(self, respond):
        self.respond, self.requests = respond, []

    def open(self, request, timeout):
        self.requests.append(request)
        return self.respond(request)


def api_fetcher(respond):
    opener = FakeOpener(respond)
    f = Fetcher(FetchLimits(per_host_interval=0), opener=opener, sleep=lambda s: None,
                resolver=lambda host, port, **kw: [(None, None, None, "", ("93.184.216.34", port))])
    return f, opener


def test_fetch_api_only_contacts_approved_https_hosts():
    f, opener = api_fetcher(lambda r: FakeResponse(b"{}", _headers(Content_Type="application/json")))
    for url in ["https://evil.example/api", "http://api.github.com/search", "https://api.github.com.evil.io/x"]:
        assert f.fetch_api(url, allowed_hosts=API_HOSTS, min_interval=0).outcome is FetchOutcome.INVALID_URL
    assert opener.requests == []
    assert f.fetch_api("https://api.github.com/search/repositories?q=x", allowed_hosts=API_HOSTS, min_interval=0).ok


def test_fetch_api_rate_limit_and_retry_after():
    def respond(r):
        raise urllib.error.HTTPError(r.full_url, 429, "Too Many", _headers(Retry_After="30"), None)

    f, _ = api_fetcher(respond)
    r = f.fetch_api("https://api.crossref.org/works?query=x", allowed_hosts=API_HOSTS, min_interval=0)
    assert r.outcome is FetchOutcome.RATE_LIMITED and r.retry_after == 30


def test_fetch_api_retry_after_accepts_standard_http_date():
    retry_date = datetime.fromtimestamp(2_000_000_030, timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")

    def respond(r):
        raise urllib.error.HTTPError(r.full_url, 429, "Too Many", _headers(Retry_After=retry_date), None)

    f, _ = api_fetcher(respond)
    f._wall_clock = lambda: 2_000_000_000
    result = f.fetch_api(
        "https://api.crossref.org/works?query=x",
        allowed_hosts=API_HOSTS,
        min_interval=0,
    )

    assert result.outcome is FetchOutcome.RATE_LIMITED
    assert result.retry_after == 30


def test_fetch_api_github_reset_header():
    def respond(r):
        raise urllib.error.HTTPError(r.full_url, 403, "Forbidden",
                                     _headers(X_RateLimit_Remaining="0", X_RateLimit_Reset="2000000000"), None)

    f, _ = api_fetcher(respond)
    f._wall_clock = lambda: 1999999940
    r = f.fetch_api("https://api.github.com/search/repositories?q=x", allowed_hosts=API_HOSTS, min_interval=0)
    assert r.outcome is FetchOutcome.RATE_LIMITED and r.retry_after == 60


def test_fetch_api_refuses_redirects_html_and_gzip_bombs():
    f, _ = api_fetcher(lambda r: FakeResponse(b"<html>", _headers(Content_Type="text/html")))
    assert f.fetch_api("https://hn.algolia.com/api/v1/search?query=x", allowed_hosts=API_HOSTS,
                       min_interval=0).outcome is FetchOutcome.UNSUPPORTED_TYPE

    def redirect(r):
        raise urllib.error.HTTPError(r.full_url, 302, "Found", _headers(Location="https://evil.example/"), None)

    f, opener = api_fetcher(redirect)
    assert f.fetch_api("https://api.openalex.org/works?search=x", allowed_hosts=API_HOSTS,
                       min_interval=0).outcome is FetchOutcome.HTTP_ERROR and len(opener.requests) == 1
    bomb = gzip.compress(b"0" * 20_000_000)  # 20 MB of zeros, ~20 KB compressed
    f, _ = api_fetcher(lambda r: FakeResponse(bomb, _headers(Content_Type="application/json", Content_Encoding="gzip")))
    assert f.fetch_api("https://api.stackexchange.com/2.3/search?q=x", allowed_hosts=API_HOSTS,
                       min_interval=0).outcome is FetchOutcome.TOO_LARGE
    ok = gzip.compress(SE.encode())
    f, _ = api_fetcher(lambda r: FakeResponse(ok, _headers(Content_Type="application/json; charset=utf-8",
                                                           Content_Encoding="gzip")))
    assert "M-Pesa" in f.fetch_api("https://api.stackexchange.com/2.3/search?q=x", allowed_hosts=API_HOSTS,
                                   min_interval=0).text


def test_contact_is_only_sent_when_opted_in():
    f, opener = api_fetcher(lambda r: FakeResponse(b"{}", _headers(Content_Type="application/json")))
    f.fetch_api("https://en.wikipedia.org/w/api.php?x=1", allowed_hosts=API_HOSTS, min_interval=0)
    assert "contact" not in opener.requests[0].get_header("User-agent")
    f2 = Fetcher(FetchLimits(per_host_interval=0), opener=opener, contact="research@example.org",
                 resolver=lambda host, port, **kw: [(None, None, None, "", ("93.184.216.34", port))])
    f2.fetch_api("https://en.wikipedia.org/w/api.php?x=1", allowed_hosts=API_HOSTS, min_interval=0)
    assert opener.requests[-1].get_header("User-agent").endswith("contact: research@example.org")


# -- commands: approval, revision, cancellation, selection, R1 integration ------------------------------
@pytest.fixture
def rapp(settings, desktop):
    net = FakeNet()
    app = build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url, confirm=desktop.confirm,
                    platform="win32", protocol_apps=desktop.protocol_apps(), fetcher=net)
    yield app, net
    app.close()


def run(app, text, origin=Origin.USER):
    return app.dispatcher.handle(text, origin)


def test_plan_shows_everything_and_sends_nothing(rapp):
    app, net = rapp
    result = run(app, "research plan What does research say about mobile money adoption in Rwanda?")
    m = result.message
    for part in ["Question:", "Objective:", "Sub-questions:", "Sources:", "Requests that WILL be sent",
                 "https://api.openalex.org/works?", "nothing is sent before you approve"]:
        assert part in m
    assert net.api_calls == [] and net.page_calls == []


def test_declined_approval_sends_nothing(rapp, desktop):
    app, net = rapp
    run(app, "research plan mobile money research evidence")
    desktop.confirm_answers = [False]
    assert not run(app, "research run").ok and net.api_calls == []
    assert app.dispatcher.research_plan.status == "draft"


def test_approved_run_lists_candidates_with_metadata(rapp, desktop):
    app, net = rapp
    run(app, "research plan research evidence on mobile money adoption")
    desktop.confirm_answers = [True]
    result = run(app, "research run")
    assert result.ok and net.api_calls and "Send these" in desktop.prompts[-1]
    m = result.message
    assert "Mobile money and households" in m and "via OpenAlex, Crossref" in m and "merged" in m
    assert "authors: not given" in m and "date: not given" in m  # missing metadata shown as missing
    assert "OpenAlex (CC0)" in m and net.page_calls == []
    assert run(app, "research run").ok is False  # a finished plan cannot be re-run


def test_revise_and_cancel(rapp, desktop):
    app, net = rapp
    run(app, "research plan mobile money research evidence")
    assert "[edited by you]" in run(app, "research query 1 momo fees").message
    n = len(app.dispatcher.research_plan.queries)
    run(app, "research drop 1")
    assert len(app.dispatcher.research_plan.queries) == n - 1
    assert "GitHub" in run(app, "research providers github,wikipedia").message
    assert not run(app, "research providers google").ok
    assert run(app, "research cancel").ok
    assert not run(app, "research run").ok and net.api_calls == []


@pytest.mark.parametrize("text", ["research plan mobile money", "research run", "research query 1 x", "research drop 1",
                                  "research providers github", "research cancel", "research results", "research select 1"])
def test_model_can_never_plan_run_or_select(rapp, desktop, text):
    app, net = rapp
    run(app, "research plan mobile money research")
    desktop.confirm_answers = [True]
    result = run(app, text, Origin.MODEL)
    assert not result.ok and result.message.startswith("Blocked:")
    assert net.api_calls == [] and desktop.prompts == []


def test_natural_language_cannot_start_discovery(settings, desktop):
    from tests.test_intelligence import StubManager

    net = FakeNet()
    stub = StubManager({"action": "unsupported", "text": "no"})
    app = build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url, confirm=desktop.confirm,
                    platform="win32", protocol_apps=desktop.protocol_apps(), model_manager=stub, fetcher=net)
    try:
        app.assistant.handle("go research mobile money for me and approve the plan")
        assert net.api_calls == []
    finally:
        app.close()


def test_select_fetches_through_r1_and_keeps_discovery_metadata(rapp, desktop):
    app, net = rapp
    run(app, "research plan research evidence on mobile money adoption")
    desktop.confirm_answers = [True, False, True]
    run(app, "research run")
    n = next(i for i, c in enumerate(app.dispatcher.research_candidates, 1) if c.provider == "openalex")
    assert not run(app, f"research select {n}").ok and net.page_calls == []  # declined
    result = run(app, f"research select {n}")
    assert result.ok and net.page_calls == ["https://journal.example/article/1"]
    row = app.db.execute("SELECT d.provider, d.identifier, d.published, d.date_kind, d.authors, s.retrieved_at "
                         "FROM research_discovery d JOIN research_sources s ON s.id = d.source_id").fetchone()
    assert tuple(row)[:5] == ("openalex", "doi:10.1234/abc", "2019-05-02", "published", '["C. Habimana"]')
    assert row[5].startswith("2026-11-27")  # retrieval time is separate from the publication date
    assert "Found via openalex" in run(app, "research show 1").message
    desktop.confirm_answers = [True]
    run(app, f"research select {n}")
    assert net.page_calls == ["https://journal.example/article/1"]  # duplicate: no refetch
    assert app.memory.recall() == []  # discovery never creates personal memories


def test_select_validation(rapp, desktop):
    app, _ = rapp
    assert not run(app, "research select 1").ok  # no results yet
    run(app, "research plan mobile money research evidence startups")
    desktop.confirm_answers = [True]
    run(app, "research run")
    assert "There is no candidate 99" in run(app, "research select 99").message
    for bad in ["research select", "research select x", "research select 0", "research select 5-2"]:
        assert not run(app, bad).ok


def test_private_address_candidate_is_refused_by_r1(rapp, desktop):
    app, net = rapp
    app.dispatcher.research_candidates = [Candidate("github", "router", "http://192.168.1.1/", "q", 1)]
    desktop.confirm_answers = [True]
    result = run(app, "research select 1")
    assert not result.ok and "private network" in result.message


def test_discovery_audit_keeps_no_query_text(rapp, desktop):
    app, _ = rapp
    run(app, "research plan research evidence on my sister's medical condition")
    desktop.confirm_answers = [True]
    run(app, "research run")
    stored = app.db.execute("SELECT group_concat(details_json, ' ') FROM audit_log").fetchone()[0]
    assert "sister" not in stored and "medical" not in stored


def test_v4_database_upgrades_to_v5(tmp_path):
    import sqlite3

    path = tmp_path / "v4.db"
    conn = sqlite3.connect(path)
    for _v, script in MIGRATIONS[:4]:
        conn.executescript(script)
    conn.execute("PRAGMA user_version = 4")
    conn.execute("INSERT INTO research_sources (url, status, added_by, created_at, retrieved_at)"
                 " VALUES ('https://x.org/', 'ok', 'user', 'n', 'n')")
    conn.commit()
    conn.close()
    db = Database(path)
    assert db.schema_version == SCHEMA_VERSION and SCHEMA_VERSION >= 5
    assert db.execute("SELECT url FROM research_sources").fetchone()[0] == "https://x.org/"
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO research_discovery (source_id, provider, title, query, discovered_at)"
                   " VALUES (1, 'google', 't', 'q', 'n')")
    db.close()


def test_topic_providers_get_short_topic_queries():
    from avite.hands.research.discovery import shape_query

    terms = keywords("How do I fix sqlite database is locked error in python")
    assert "fix" not in shape_query(terms, "github").split() and len(shape_query(terms, "github").split()) == 3
    assert shape_query(terms, "stackexchange") == " ".join(terms)  # Stack Overflow keeps the full query
    plan = Planner().plan("What does research evidence say about mobile money adoption in Rwanda?")
    wiki = next(q for q in plan.queries if q.provider == "wikipedia").query
    assert wiki == "mobile money adoption Rwanda" and "say" not in " ".join(q.query for q in plan.queries)


def test_meta_words_dropped_for_academic_sources_too():
    plan = Planner().plan("Recent studies on transformer language models for low-resource African languages")
    academic = [q.query for q in plan.queries if q.provider in ("openalex", "arxiv", "crossref")]
    assert academic and all("studies" not in q.split() for q in academic)
