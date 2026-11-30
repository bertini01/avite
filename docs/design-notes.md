# Design notes (detailed design record)

This was `ARCHITECTURE.md` until the release preparation (2026-11-30). It keeps the detailed design
decisions, measurements and plans made milestone by milestone. **For the current overview, see
[../ARCHITECTURE.md](../ARCHITECTURE.md).**

**Corrections, 2026-11-30:**
- Statuses below were brought up to date.
- Sections describing a design that was **not** built are marked "not implemented".
- "R1–R5" in the research sections are *research phases*. They are unrelated to the release
  milestones R1–R4 (desktop window, setup, reliability, portfolio) in `docs/`.

## Layout

```text
app.py                      entry point (py app.py)
avite/
  config.py                 Settings, built-in and user-configured app/site allowlists, .env loading
  errors.py                 handled (user-facing) error types
  logging_setup.py          diagnostic log: data/logs/avite.log
  core/
    commands.py             Intent, Origin, Command, CommandResult (data contracts)
    router.py               deterministic text -> Command classifier
    dispatcher.py           route -> policy -> handler -> audit
    assistant.py            front door: exact commands -> dispatcher; other text -> interpreter
    lifecycle.py            composition root: build_app() wires everything
  memory/
    database.py             SQLite connection, nestable transactions, migrations
    models.py               records: Memory, Draft, ApprovalRequest, AuditEntry
    repositories.py         storage only, no business rules
    personal.py             personal memory: categories, provenance, search, expiry
    contacts.py             contacts: relationship, tone, language, retention, notes
  security/
    validation.py           email / URL / text validation
    policies.py             which Origin may perform which Intent (default deny)
    approvals.py            approval queue, integrity checks, execution gate
    audit.py                append-only audit log
  hands/
    desktop/launcher.py     allowlisted Windows app launcher
    browser/web.py          http(s) website opener
    desktop/protocol_apps.py desktop apps via registered protocol (WhatsApp Desktop)
    desktop/clipboard.py    clipboard text (read only inside an explicit command)
    communications/email_drafts.py   email drafts -> 'email.send' approval requests
    communications/message_drafts.py chat drafts  -> 'message.send' approval requests
  intelligence/             optional local AI (imported only when enabled)
    model_registry.py       allowed models: file, SHA-256, licence, RAM estimate
    model_manager.py        lifecycle of one model in a worker process
    worker.py               worker process entry point (pipe protocol)
    backends.py             llama.cpp backend; scripted fake backend for tests
    schemas.py              Pydantic output contract (Interpretation)
    interpreter.py          prompt, validation, grounding, rendering to a command
    composer.py             two-pass email drafting (plan -> grounded checks -> body)
    message_assistant.py    reply suggestions / explanations for a selected message
    embeddings.py           semantic memory ranking (MiniLM) with SQLite vector cache
    sysinfo.py              Windows memory probes (ctypes)
  interface/
    cli.py                  REPL and one-shot (-c) modes; --ai / --model
    gui.py                  desktop window (Tkinter) over the same core (added in release R1)
  hands/research/           fetch.py (the only network module), extract, sources, discovery,
                            evidence (added with the research phases)
  intelligence/             + research_planner.py, evidence_classifier.py (research phases)
install/installer.py        setup.cmd's installer (outside the runtime package; release R2)
```

All packages live under `avite/` rather than at the top level (`core/`, `memory/`, ...
in the directive) so generic names like `memory` and `security` cannot collide with other
installed packages. The layering is otherwise the directive's.

## Request flow

```text
text --Router--> Command --PolicyEngine(origin)--> handler --> service --> repository/SQLite
                                  | deny                         |
                                  v                              v
                              AuditLog  <--------------------  AuditLog
```

1. **Router** classifies text deterministically. It never acts or decides permissions.
2. **PolicyEngine** checks the intent against the command's `Origin` (`user`, `model`,
   `system`). Default deny; `INVALID`/`UNKNOWN` intents are always refused.
3. **Handler** calls a service. Handled problems raise `AviteError` subclasses and become
   failed results; anything else is a defect: logged with traceback, audited as `error`,
   reported to the user. Nothing is swallowed.
4. **Audit**: every command except `help`/`exit` gets an audit row with its outcome.

The dispatcher returns `CommandResult(ok, message, data)`: `message` is plain text for the
CLI, `data` carries structured records for a future desktop UI.

## Approval model

`approval_requests` stores the canonical JSON payload (sorted keys, compact) and
`sha256(action_type + "\n" + payload_json)`.

```text
pending --approve(expected_hash, origin=user)--> approved --consume_for_execution--> executed
pending --reject(origin=user)--> rejected
pending|approved --edit (EmailDraftService.revise)--> superseded   + new pending request (replaces_id)
approved --older than approval_ttl (24 h) at execution--> expired
pending|approved --integrity failure--> invalidated
```

All states except pending and approved are terminal. An edit runs in one transaction:
verify the old request is intact, change the draft, insert the new request, mark the old one
superseded. Approval is never carried over to edited content.

Integrity is checked before the user is shown a request for approval, at approval time,
and again at execution time:

1. the stored payload must still match its hash (detects row tampering);
2. the source record (the draft) must still produce exactly the stored payload (detects
   edits, deletion, or tampering that also rewrote the hash).

Any mismatch invalidates the request permanently. Approval is a compare-and-set on
`status='pending' AND payload_hash=<hash shown to the user>`, so the approval binds to
the exact content reviewed. `approve`/`reject` require `Origin.USER` in both the policy
engine and the approval service. IDs use `AUTOINCREMENT` and are never reused.

`consume_for_execution(id, action_type, payload)` is the only gate a future sender
(Phase 3) may pass. It succeeds once, for an approved request whose presented payload is
byte-identical to the approved one. **No executor exists in Phase 1**, and a static test
asserts the package imports no network modules.

Known limitation: the hash is unkeyed. Someone with write access to the database file and
the draft can forge a consistent request. The threat model for Phase 1 is "no code path
and no future model can bypass approval", not resistance to a local attacker who
already controls the user's files.

## Data

SQLite at `<data_dir>/avite.db`, schema version in `PRAGMA user_version`, migrations in
`memory/database.py` (append-only list; never edit a released migration). The audit
table rejects `UPDATE`/`DELETE` via triggers. Blocked commands are audited by first word
and length only (never the text), since blocked input may be a pasted personal message. Timestamps are UTC ISO-8601 and shown in
local time.

## Local intelligence (Milestone 2)

**Think intelligently, execute deterministically.** The model never executes anything. It
turns free text into a *proposal*, which re-enters the same router, policy engine,
approval queue and audit log as typed commands.

```text
text --Assistant: exact command?--yes--> Dispatcher (model never consulted)
                       | no
                       v
        Interpreter: prompt + few-shot examples + pending requests + last 4 turns
                       v
        ModelManager.generate(json_schema)  -- grammar-constrained decoding (llama.cpp)
                       v
        Pydantic validation (extra fields forbidden, ranges, enum of actions)
                       v
        grounding: email address / URL host / item id must appear in the user's words
                   (or, for request ids, in the pending list)
                       v
        render to an exact command -> Router.parse -> args must match exactly
                       v
        Proposal --clarify/unsupported--> shown, nothing runs
                 --command--> policy allows Origin.MODEL?  run as MODEL (queries, drafts)
                              otherwise: show exact command, user types yes -> run as USER
```

* "Exact" means: a recognised, well-formed command, and for `open`, an allowlisted
  app/site/URL. "open the calculator please" is not exact and goes to the model.
* The output schema has no approve/reject/send action, and the assistant refuses those
  intents from a proposal anyway. Approval is always the typed `approve <id>` + `yes`.
* Interpretation is audited (action, confidence, model, latency, input length) without the
  user's text. Conversation context is the last 4 turns, in memory only.

### Model lifecycle

One model at a time runs in a **dedicated worker process** (`multiprocessing`, spawn):

| Concern | Mechanism |
|---|---|
| On-demand load, reuse | worker started on first request, kept for later ones |
| Real unloading | worker process exits (idle timer, `model unload`, app exit): the OS reclaims all memory |
| Memory guard | refuses to load if available RAM < file size + KV cache + 250 MB |
| Integrity | file size and SHA-256 must match the registry before first load |
| Cancellation | shared event polled between tokens (Ctrl+C or timeout) |
| Stuck native code | no reply within the grace period after cancel: worker killed |
| Crash isolation | a crashed worker is reported; the next request starts a fresh one |
| Concurrency | single-flight lock; a second request gets "busy", never a second load |

Loading the model inside Avite's own process was rejected. Releasing memory would then
depend on every reference being dropped inside a long-lived process, and a hung native call
cannot be interrupted from Python. Ending a process guarantees both, at the cost of
re-loading after an unload.

### Memory: categories, provenance, semantic search

* Each memory has a **category** (personal preference, communication preference, contact, active
  project, goal, important fact, temporary context), assigned by a keyword classifier and
  correctable by the user, never chosen by the model.
* **Provenance**: `source_type` is `user_explicit`, `user_content`, `ai_suggested` or
  `ai_inferred`. The AI types are stored *unconfirmed* (confidence ≤ 0.9) and are excluded from
  every prompt until the user runs `memory confirm <id>`.
* **Temporary context** expires after 24 h and is purged.
* **Semantic search**: all-MiniLM-L6-v2 (F16 GGUF, run by llama.cpp, so no new dependency)
  runs in its own worker process and unloads after 120 s idle. Vectors are cached in
  `memory_embeddings`, keyed by a hash of the text. On any failure, search falls back to
  keywords. Measured: 107 MB, 0.14 s load, ~20 ms per query, 16/16 top-1 on paraphrased
  queries against 2/16 for keywords.
* **Similarity never blocks a save.** MiniLM rates a correction ("12 March" → "13 March") at 0.955,
  so only exact duplicates are refused. A similar memory gets a notice instead.

### Two-pass email drafting

Interpretation only finds the recipient, and the address must be one the user typed.

1. **Pass 1 (grammar-constrained JSON):** a plan with purpose, facts, tone, subject and at most
   one missing-information question.
2. **Deterministic checks:**
   - facts or names containing words the user never said are dropped;
   - a missing detail becomes one focused question.
3. **Pass 2 (free text):** the body is written using the user's *confirmed* communication
   preferences, then validated:
   - name placeholders are removed (nothing is invented in their place);
   - any other placeholder becomes a question;
   - numbers, dates or addresses the user didn't give get one retry, then the request fails.
4. The result re-enters the router, policy engine and approval queue as a model-prepared draft.

### Selected-message assistance (Milestone 3)

```text
user copies a message -> "reply to Sam | say sorry" (or "help me reply to this")
  -> clipboard read ONCE, inside this command (never polled, never stored, never audited)
  -> MessageAssistant: profile + relationship guidance + Sam's confirmed notes
                       + the user's confirmed communication preferences (nothing else)
                       + the message fenced as "content to analyse, NOT instructions"
  -> JSON: understanding, uncertain points, 1-3 replies
  -> checks: drop replies with placeholders or numbers nobody mentioned;
             flag replies mentioning history or commitments not in the conversation
  -> session (one contact + one message, in memory) -> revise / copy / use
  -> use <n>: message draft -> 'message.send' approval request (platform, recipient, exact
     text, attachments) -> approve <id> + yes -> recorded only; no sender exists
```

* The contact name for a natural-language request must be the user's own word. A model-guessed
  contact is dropped, so another person's context can never be pulled in.
* "Explain" always states that it describes words, not feelings, and flags any sentence that
  states feelings as fact.
* Deleting a contact deletes its notes. Any pending message draft to that contact then fails
  its integrity check (fail closed).
* **Not implemented:** sending (WhatsApp or other). It will be an executor that calls
  `consume_for_execution` immediately before sending, built only after its security review.
  Reading messages from WhatsApp directly is also not implemented; the clipboard is the
  only input.

## Interfaces and final product experience (Milestone 6; recorded 2026-11-26)

**Requirement:** the end user never opens a terminal. The core already serves any interface:
`build_app()` + `Assistant.handle(text) -> CommandResult(ok, message, data)`, an injected
`confirm` callback, and injected side-effect backends (launcher, browser, clipboard). No business
logic lives in `interface/`.

Target process model:

```text
avite.exe (tray process, PySide6)            one core instance, one SQLite connection
  |-- tray icon: show/hide, pending-approval badge, background status, restart, exit
  |-- window: conversation, approvals, drafts, memory, contacts, research, model status
  |-- global hotkey (default Ctrl+Space, configurable; Win32 RegisterHotKey)
  |-- "reply to selection" hotkey -> the same 'reply' command (clipboard read on that keypress only)
  |-- voice adapter (optional, push-to-talk) -> text -> Assistant.handle -> optional TTS
  |-- notifications (pending approvals, finished tasks)
  `-- request queue: every interface submits text; the core processes one at a time
model workers (separate processes, already implemented): chat LLM, embeddings
```

| Requirement | Plan | Status |
|---|---|---|
| Desktop window | — | **done** (release R1): Tkinter window over the same core (`interface/gui.py`), not PySide6 |
| Installer, Start Menu, optional desktop shortcut | PyInstaller (one-folder) + Inno Setup; per-user install, no admin | **partly done** (release R2): `setup.cmd` (per-user, no admin, Start Menu shortcuts, consent-gated verified model download). The PyInstaller/Inno Setup executable was deferred (`docs/r2-setup.md`). |
| Double-click start, no Python commands | `avite.exe` bundles Python + dependencies; models downloaded on first run with checksums | **partly done**: Start Menu shortcut after `setup.cmd`. Python must be installed first; there is no `avite.exe`. |
| Optional start with Windows | opt-in shortcut in the user's Startup folder (no service) | not started |
| Tray icon, show/hide, exit, restart | PySide6 `QSystemTrayIcon` | not started |
| Notifications | tray balloon / Windows toast for pending approvals and finished tasks | not started |
| Global shortcut | `RegisterHotKey` (ctypes), configurable, default Ctrl+Space | not started |
| Push-to-talk, STT | candidates: whisper.cpp tiny/base (~75-150 MB), Vosk small (~50 MB); **measure RAM/CPU first** | not started |
| Spoken responses | Windows SAPI (no model RAM) first; Piper only if quality demands it | not started |
| Wake word (optional, off by default) | openWakeWord, only if measured cost is acceptable | not started |
| Microphone indicator, mute, privacy | visible indicator whenever audio is captured; nothing recorded or stored by default | not started |

Voice is never mandatory, and microphone capture happens only while the push-to-talk key is held.

## Zero-cost policy (PO directive, 2026-11-27)

Avite must cost nothing to run:
- no paid APIs, no API keys (even for free tiers), no subscriptions;
- no cloud inference, no hosted databases;
- nothing that asks for payment details.

Any external service it uses must answer anonymous, key-free requests. Avite must also work
when that service disappears. The research engine must not depend on ChatGPT or any other
external AI.

Audit of the repository on 2026-11-27: **no code, dependency or configuration uses a paid
service or an API key.** The only paid/key assumption was in this document: it recommended a
"free-tier search API (Brave) with a free key" for research. That recommendation has been
removed, along with the matching TODO line.

## Research engine (Milestone 4): zero-cost design; phase R1 implemented 2026-11-27

### Goals

The engine should handle research end to end:
- understand a request and break it into sub-questions and a plan;
- discover several sources, then fetch and extract the accessible pages, keeping URL, title and
  retrieval metadata;
- extract evidence and compare it across independent sources;
- surface disagreement, gaps and uncertainty;
- produce a report in which every factual statement is traceable to a source, and evidence is
  kept separate from inference and from unsupported claims.

It must never invent sources, quotations, statistics or URLs.

### Components: evaluation against this machine (8 GB RAM, CPU only, ~1 GB free)

| Proposed | Verdict | Why (verified 2026-11-27 unless marked) |
|---|---|---|
| **Discovery: key-free official APIs** | **adopt** | One anonymous request each returned results with no key: Wikipedia (MediaWiki API), arXiv (https), OpenAlex, Crossref, Hacker News (Algolia), Stack Exchange, GitHub. These are documented and stable, offered for programmatic use, and come with published rate limits. |
| **Discovery: DuckDuckGo** | **rejected (PO decision 2026-11-27)** | No official search API, conflicting robots signals (`duckduckgo.com/robots.txt` disallows `/html`, `/lite` and query URLs), unpredictable blocking and CAPTCHAs. Verified in R1: Avite's own fetcher refuses `duckduckgo.com/html/?q=...` because of that robots.txt. Not to be implemented. |
| **Discovery: manual fallback** | **adopt** | Avite opens the search in the user's own browser and the user copies result URLs back (`research add`). Always works and costs nothing. |
| **Page retrieval: HTTPX** | **not needed (R1 uses the standard library)** | Low-volume, sequential fetching is covered by the standard library: `urllib.request` with timeouts and streamed reads with a byte cap, and `urllib.robotparser` for robots.txt. Windows certificates work through `ssl`. HTTPX (BSD, 5 extra packages) only if a concrete need appears. |
| **Extraction: Trafilatura** | **evaluated in R1, not adopted** | On 11 real pages: same key-content recall as the built-in extractor (11/11), cleaner only on code-hosting and table-heavy pages, but **+76 MB RAM** (vs +4 MB), **8x slower** (6.3 s vs 0.8 s) and 14 extra packages (~40 MB). |
| **Extraction: BeautifulSoup4** | **not needed** | The stdlib `html.parser` extractor reached 11/11 key-content recall on real pages at +4 MB RAM; no HTML search-result pages are parsed (no scraping). |
| **Browser: Playwright** | **defer (not in R1-R4)** | 42.7 MB wheel plus a separate Chromium download (~150 MB, unmeasured). A headless browser typically needs 150-300 MB+ (**unmeasured here**), which cannot coexist with the 1.8 GB chat model on this machine. Only for JavaScript-only pages, opt-in, and never while the LLM is loaded. The user's own browser (manual fallback) covers most of these cases for free. |
| **Persistence: SQLite** | **adopt** | New tables via migration v4: research tasks, sources, passages, claims. Research findings live there, *never* in personal memory (see rules). |
| **Semantic retrieval: MiniLM** | **adopt** | Already in place (107 MB, ~20 ms/query): ranks extracted passages against each sub-question, so only the best few reach the LLM. |
| **Reasoning: Qwen2.5-1.5B** | **adopt with narrow jobs** | Measured weak at free writing. It is given small, checkable tasks: sub-question planning (validated JSON), claim extraction with an **exact quote** (verified by substring match), and short summaries made only of verified claims. Report structure, citations and conflict detection on numbers and dates are deterministic. |

### Pipeline (design; the implemented parts are under "R1/R2/R3 as implemented" below, and the report step was not built)

```text
request -> plan (LLM, validated JSON: sub-questions + queries)
        -> PLAN APPROVAL: show the queries and the providers they will go to; nothing leaves
           the PC before the user says yes (queries can contain personal information)
        -> discovery: key-free official APIs + URLs the user added (manual browser fallback)
        -> fetch (one network module; robots.txt checked; 1 request/host every few s;
           10 s timeout; 2 MB cap; text/html and text/plain only; no cookies or credentials;
           redirects re-checked)
        -> extract (stdlib html.parser) -> sources table (url, final url, title, retrieved_at,
           sha256, status: ok | blocked-by-robots | unreachable | unsupported | too-large)
        -> passages ranked per sub-question (MiniLM)
        -> claims (LLM): {text, quote, source_id}; kept only if quote is an exact substring
        -> compare: same subject with different numbers or dates -> "conflicting";
           one source only -> "single-source"
        -> report: each sentence carries claim/source ids or is labelled as inference;
           unsupported sentences are dropped; unreachable sources and unanswered
           sub-questions are listed ("incomplete research" stated plainly)
```

### Rules

* **No inventions:**
  - URLs come only from discovery results or the user, never from the model.
  - Quotations are exact substrings of fetched text.
  - Statistics must appear in a cited passage.
* **Labels:** every claim is marked
  - `verified-quote` (an exact quote from a fetched source),
  - `source-claim` (what a source asserts),
  - `inference` (the model's reasoning, marked as such),
  - `unverified` (from a ChatGPT import or the user), or
  - `conflicting`.
* **Access:** respect robots.txt for crawling. Documented APIs are used under their own API
  terms and rate limits; arXiv and Wikipedia publish APIs on hosts whose robots.txt
  disallows crawling. No CAPTCHA solving, no logins, no paywall bypass, no cookies.
* **Memory separation:** research findings never become personal memories automatically.
  Saving one to memory is an explicit user action, and it is stored as `user_content` with the
  source URL in `source_ref`.
* **Network module:** the existing no-network test is narrowed to allow exactly one module,
  `hands/research/fetch.py`; everything else stays network-free.
* **Process and RAM:** R1 measured +14 MB peak and about 0.2 s CPU per page (0.6 s for a 2 MB page), so
  fetching and extraction run in Avite's own process; a separate worker is not justified.
  Multi-source research (R4) will run as a background task with progress and cancel. Never run a
  browser and the LLM at the same time.
* **Opt-in (not implemented as a setting):** research is not switched on or off by a setting. Every
  research command is user-only and explicit, and discovery needs plan approval. Providers can be
  dropped per plan (`research providers a,b`), but there is no persistent per-provider setting.

### R2 as implemented (2026-11-27): source discovery

```text
research plan <question>                       (nothing is sent)
  -> privacy screen: emails, phone numbers and links REMOVED from queries; contact names flagged
  -> RuleSelector: keyword rules with stated reasons, at most 4 providers (replaceable component)
  -> Planner: rule-based keywords, shaped per provider; optional model sub-questions and queries
     (validated, re-screened, labelled [model-suggested])
  -> plan shown: question, objective, sub-questions, sources + reasons, every exact request URL
research query <n> <words> | drop <n> | providers a,b | cancel     (revise; back to draft)
research run   -> confirmation (user types yes; the model can never approve) -> DiscoveryService:
     one task at a time; Fetcher.fetch_api only (approved API hosts, https, no redirects, JSON/XML,
     1 MB, gzip capped at 4 MB decompressed); per-provider spacing; session caps; 429/Retry-After,
     X-RateLimit-Reset and Stack Exchange 'backoff' honoured; one retry on timeout/5xx only;
     a failing provider never stops the others
  -> parse (metadata copied, never invented; date kind kept) -> deduplicate (DOI, arXiv id,
     canonical URL, title+year) -> numbered candidates with relevance signals and attribution
research select 1,3  -> confirmation -> R1 ResearchLibrary.add (robots.txt, all R1 limits)
                     -> research_discovery row (provider, identifier, authors, provider date + kind,
                        abstract, query), kept separate from research_sources.retrieved_at
```

All discovery commands are user-only. Natural language cannot plan, run or select. Plans and
candidates are held in memory for the session. The audit log keeps provider names and counts,
never the question or the query text.

#### R2 provider policies (verified from official documentation, 2026-11-27)

| Provider | Key | Verified limits and conditions | Avite setting |
|---|---|---|---|
| Wikipedia (MediaWiki Action API) | no | A User-Agent is **required** and contact info is expected. Without contact info a client counts as "unidentified": 10 requests/min, and it may be blocked without notice. Requests should be sequential. CC BY-SA 4.0 | 6 s spacing; `maxlag=5`; contact only if `AVITE_RESEARCH_CONTACT` is set |
| arXiv API | no | At most one request every 3 s, one connection. Acknowledgement requested. Metadata CC0. A 429 was observed live without Retry-After. | 3.5 s spacing; 60 s backoff on 429 |
| OpenAlex | optional | Basic queries need no key. **Since June 2026 the keyless budget is about $0.10/day shared per IP (≈100 searches)**. There is no payment and no account; a free key would raise it, but keys are excluded. CC0 | session cap of 20 searches |
| Crossref REST | no | Public pool: 1 query/s, concurrency 1. `mailto` is recommended, not required. Abstracts may be copyrighted. | 1.1 s spacing |
| Hacker News (Algolia) | no | At most 10,000 requests/hour per IP. Terms page: not found (unverified). | 1 s spacing |
| Stack Exchange API 2.3 | no | 300 requests/day per IP, shared. `backoff` must be honoured; no identical request twice within a minute; CC BY-SA. API terms page could not be read (Cloudflare): unverified. | session cap of 40; backoff honoured |
| GitHub search | no | 10 requests/min per IP, unauthenticated. User-Agent **required**. On 403/429, wait for retry-after or the reset time. | 6 s spacing; session cap of 20 |

Sources:
- foundation.wikimedia.org: User-Agent Policy (27 Mar 2026)
- mediawiki.org: API:Etiquette and Rate limits (Nov 2026)
- info.arxiv.org/help/api/tou.html
- help.openalex.org: rate limits (23 Nov 2026)
- crossref.org: REST API access (Oct 2025)
- hn.algolia.com/api
- api.stackexchange.com/docs/throttle
- docs.github.com: REST rate limits and search

### OpenAlex: keyless use cannot create charges (verified 2026-11-27)

The official documentation says: "OpenAlex data is free, and so is casual use of the API —
you can make basic queries with no key at all", and exceeding the daily allowance returns
"429 errors instead of useful data". Paid usage only spends prepaid credit on an account, and
a keyless request has no account (live headers: `X-RateLimit-Limit-USD: 0.1`,
`X-RateLimit-Prepaid-Remaining-USD: 0`).

Avite also:
- keeps a **persistent daily ledger** (`research_api_usage`, UTC days), capping itself at 40
  OpenAlex and 100 Stack Exchange requests per day;
- **stops for the day** on 429, or when `X-RateLimit-Remaining` shows less than one search
  (10 credits) left;
- never requests a key and never asks for payment details.

Wikipedia contact info stays off by default.

### R3 as implemented (2026-11-28): evidence extraction and comparison (local only, no network)

```text
research claim <statement>  ->  research extract <claim id> [source ids]
  for each stored source: segments with exact offsets. Every non-whitespace character is classified as
     sentence / line / label_value / list_item (evidence candidates), heading, markup or reference
     (P2); nothing is dropped (source_coverage() invariant, fixed 2026-11-29). Sentences end only at
     . ! ? followed by whitespace (decimals, URLs and abbreviations are safe)
  -> ranking: keyword pre-filter; MiniLM semantic top-k PLUS keyword top-2 (hybrid);
     for "fell/rose" claims, passages that state a change rank first
  -> numeric rule: "X in 2024 compared to Y in 2023" / "from X in Y1 to Y2 in Y2" -> direction
     computed by code -> supports/contradicts (classified_by=rule; overrides the model)
  -> otherwise Qwen judges the relation (provisional); deterministic checks may only DOWNGRADE it:
     scope (named entity missing), year mismatch, "most" vs a percentage under 50, negation,
     trend claim vs a level or the opposite movement
  -> quotation stored only as the original characters at verified offsets (a model quote is used
     only if it can be located in the passage; otherwise rejected)
research evidence <claim id>  ->  ledger: re-verifies every quote against the stored text (STALE if
     the source changed); comparison (independent source groups; syndicated or identical text counted
     once; differing figures with dates; different years; competing definitions); status in words
     only (supported / contradicted / contested / insufficient; "single source: weak"); separate
     source facts (type, date and its kind, authors, retrieval date), with no scores. Until the user has
     confirmed or rejected every item, the status is labelled "UNVERIFIED automatic suggestion, not a
     fact check" and each model or rule relation "unverified" (PO decision after evaluation/r3/post:
     R3 is an evidence finder, not a fact checker)
research mark <E id> <class> | research reject <E id>   (user only; confirms or removes)
```

Schema v6 adds:
- `research_claims`;
- `research_evidence` (quote, offsets, quote and document SHA-256, classification,
  classified_by, status, method, rationale; UNIQUE per claim/source/offsets; cascade with the
  source);
- `research_api_usage`.

Nothing is audited except ids and counts. Nothing becomes a personal memory.

**Measured quality** (`scripts/evidence_eval.py`, 16 deliberately varied claim/document pairs
written for this evaluation: conflicting statistics, a scope difference, a syndicated copy,
definitions, a wrong date, negation and irrelevant text):

| Mode | Agreement | Overclaims | supports P / R | contradicts P / R |
|---|---|---|---|---|
| Rules only (no model) | 9/16 | 0 | n/a (never claims) | n/a |
| MiniLM + Qwen, unchecked (first run) | 11/16 | 2 | 0.44 / 1.00 | 1.00 / 0.40 |
| MiniLM + Qwen + deterministic checks | 13/16 | 0 | 1.00 / 1.00 | 1.00 / 0.40 |

The checks were written after seeing these failures. On new data, expect lower numbers. The three
remaining misses are real contradictions downgraded to "insufficient" with a "possible
contradiction" note, which is the safe direction.

Live run on the real WHO fact sheet: before the trend fixes, "malaria deaths fell globally in
2024" was wrongly reported as **supported**. After them, it is reported as **contradicted (single
source: weak)**, quoting "610 000 in 2024 compared to 598 000 in 2023".

**Real-source validation (2026-11-28, `evaluation/r3/`).** The validation used 58 claims over 26 real
pages, labelled independently by two AI annotators (kappa 0.87). The labels are pending PO review.
That set confirms the warning above:

| Mode | Accuracy | False support | Contradicted recall | Quotes verified |
|---|---|---|---|---|
| Rules only | 9/58 | 0/33 | 1/25 | 236/236 |
| MiniLM + Qwen + checks | 11/58 | **15/33** | **1/25** | 347/347 |

- Quotations and provenance were exact throughout.
- The 1.5B model judges almost every relevant passage "supports": 109 supports against 12
  contradicts in the 32 re-run cases.
- The checks turn many of those judgements into "insufficient", but they do not detect
  contradictions.
- Proposed corrections (P1–P4) are in `evaluation/r3/README.md`.

**Reference lists are not evidence (P2, applied after the validation).**
- `evidence_passages()` drops passages inside a page's reference section (References, Notes,
  Bibliography, External links, …) and single "↑" citation entries that carry citation metadata
  (Retrieved, Archived, ISBN, doi, PMID).
- A bibliography entry describes another document, and its dates are publication or access dates.
  Before P2, such lines passed ranking and the scope and year checks, and the model called them
  "supports".
- Offsets and quote verification are unchanged.
- Measured in `evaluation/r3/post/`:
  - model-mode false support 14/33 → 12/33 on the same engine runs;
  - 0 of 178 labelled passages excluded;
  - one labelled regression (C28), whose only support had been a cited headline.
- P1, P3 and P4 are not applied.

### ChatGPT handoff (optional, never a dependency): designed, **not implemented**

The design: `research handoff` builds a prompt from the collected findings and copies it to the clipboard.
It opens `https://chatgpt.com/` in the user's browser, and the user submits the prompt with
their own account. `research import` reads the answer from the clipboard and stores it as
`unverified`. Its claims only become evidence if a fetched source supports them. There is no
API, no session access, no credentials and no automation of ChatGPT's interface.

### Known limitations (honest expectations)

* **Search reliability:** there is no general web search (DuckDuckGo rejected). Discovery is limited
  to what key-free official APIs cover, plus links the user finds in their own browser. These
  APIs have rate limits (e.g. GitHub search without auth: about 10 requests/min). When discovery
  fails, the report says so.
* **Accessibility:** JavaScript-only sites, paywalls, logins, robots restrictions and anti-bot
  pages will be unreadable. They are recorded as such, not worked around.
* **Extraction quality:** articles, documentation and news extract well. Code-hosting file listings
  and some index pages keep navigation-like text. Tables come out as plain lines. PDFs are refused
  (not supported). JavaScript-only pages yield little or no text.
* **HTTPS:** certificates are verified through Windows (`truststore`), so they always are. A site
  with a broken certificate chain is refused, never accepted.
* **Model quality:** claim extraction and synthesis on Qwen2.5-1.5B will miss nuance, and
  sometimes extract nothing. The deterministic evidence table is the dependable output; the
  prose summary is secondary.
* **Time:** an estimate, not yet measured. On this machine, a 5-sub-question task is likely to
  take about 5-15 minutes: about 2-4 minutes of polite network fetching, plus LLM claim
  extraction at about 10-20 s per passage under memory pressure. It must run in the background.
* **Language:** discovery and extraction work best for English. Kinyarwanda and French
  coverage is unknown and needs evaluation.

### Phased plan

| Phase | Scope | Acceptance criteria |
|---|---|---|
| **R1: source ingestion (done 2026-11-27)** | `research add <url>` (and URLs from the clipboard on request); fetch module (stdlib) with robots check, limits and per-host rate limit; extraction (Trafilatura was evaluated and rejected; the stdlib extractor is used); migration v4 (sources); narrowed network test | Offline tests against a local `http.server` with recorded pages: robots disallow honoured, size and time caps, redirects re-checked, non-HTML refused, extraction quality on 10 saved pages. Trafilatura RAM and time measured before it is kept. Manual run on 5 real pages. |
| **R2: discovery (done 2026-11-27)** | Provider adapters (Wikipedia, arXiv, OpenAlex, Crossref, HN, Stack Exchange, GitHub; no DuckDuckGo); manual browser fallback; plan-approval prompt; provider health and backoff; per-provider on/off settings | Unit tests on recorded responses only (no live network in tests). A provider failure degrades to the others. Nothing is sent before plan approval. Rate limits are enforced in code. |
| **R3: evidence (done 2026-11-28)** | Passage ranking (MiniLM); claim extraction with exact-quote verification; labels; numeric and date conflict detection | Fabricated quotes and URLs are rejected 100% in tests; conflicting figures are detected on fixtures. Real-model run on 3 topics reviewed by the PO. |
| **R4: report and task (not implemented)** | Planner, background task with progress and cancel, report with citation enforcement and "incomplete research" section, history, ChatGPT handoff | No report sentence without a claim id or an `inference` label, in tests. Cancelling stops network and model work. End-to-end run on the PO's example topics, with timings. |
| **R5 (optional)** | Playwright for JavaScript-only pages, opt-in, LLM unloaded first | Measured RAM and CPU on this machine before adoption. |

New dependencies are added only in the phase that needs them, pinned and measured. R1 added one:
`truststore==0.10.5` (MIT, 19 KB, no dependencies). It makes HTTPS verification use Windows'
own certificate system, because Python's copy of the Windows store failed GitHub's certificate
chain (measured). Trafilatura was evaluated and rejected. HTTPX, BeautifulSoup4 and Playwright are
not planned.

### R1 as implemented

* `hands/research/fetch.py` is the **only** module that may use the network (static test with
  prefix and from-import detection, plus a runtime test that disables sockets for everything else).
  It:
  - accepts http/https only, with no credentials;
  - refuses private, loopback, link-local and CGNAT addresses on every redirect hop;
  - honours robots.txt for the `Avite` agent (401/403: deny; 404: allow; 5xx/unreachable: don't
    fetch), including Crawl-delay; it declines rather than requesting faster than a site asks;
  - waits at least 3 s between requests to the same host;
  - applies a 10 s socket timeout and a 30 s network deadline (polite waits excluded);
  - caps responses at 2 MB, enforced while streaming;
  - accepts HTML and plain text only;
  - sends no cookies and no auth;
  - follows at most 5 redirects, each re-validated;
  - uses an honest User-Agent;
  - verifies TLS through Windows.
* `hands/research/extract.py`: stdlib `html.parser`, an element stack that also closes unclosed
  children, `<main>`/`<article>` preference, and removal of boilerplate roles, classes and tags.
* `hands/research/sources.py`: canonical URL identity (case, default port, fragment and tracking
  parameters removed), stored once (UNIQUE), and redirects to a known page detected. Failures are
  recorded with their status. A failed refresh never overwrites a good copy.
* Commands (user only; the model can never cause a request):
  - `research add <url>`
  - `research paste` (links from the clipboard, confirmation first)
  - `research sources`
  - `research show|refresh|forget <id>`
* Schema v4: `research_sources` (url, final_url, title, status, extraction, http_status,
  content_type, bytes, content_sha256, detail, added_by, created_at, retrieved_at) and
  `research_documents` (text, chars, author, published, language, extractor; cascade delete).
* Retrieved text is displayed fenced as data, never interpreted, never written to the audit log
  (which keeps only the host, outcome and sizes), and never saved to personal memory.

## Extension points for later phases

- **Senders:** register an executor per action type that calls
  `consume_for_execution` immediately before sending.
- **Desktop UI / voice / hotkey:** build on `build_app()` + `Assistant.handle()`, using
  `CommandResult.data` and an injected `confirm` callback (see "Interfaces" above).
