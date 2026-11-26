# Architecture

## Layout

```text
app.py                      entry point (py app.py)
avite/
  config.py                 Settings, allowlisted apps and websites, .env loading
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
| Installer, Start Menu, optional desktop shortcut | PyInstaller (one-folder) + Inno Setup; per-user install, no admin | not started |
| Double-click start, no Python commands | `avite.exe` bundles Python + dependencies; models downloaded on first run with checksums | not started |
| Optional start with Windows | opt-in shortcut in the user's Startup folder (no service) | not started |
| Tray icon, show/hide, exit, restart | PySide6 `QSystemTrayIcon` | not started |
| Notifications | tray balloon / Windows toast for pending approvals and finished tasks | not started |
| Global shortcut | `RegisterHotKey` (ctypes), configurable, default Ctrl+Space | not started |
| Push-to-talk, STT | candidates: whisper.cpp tiny/base (~75-150 MB), Vosk small (~50 MB); **measure RAM/CPU first** | not started |
| Spoken responses | Windows SAPI (no model RAM) first; Piper only if quality demands it | not started |
| Wake word (optional, off by default) | openWakeWord, only if measured cost is acceptable | not started |
| Microphone indicator, mute, privacy | visible indicator whenever audio is captured; nothing recorded or stored by default | not started |

Voice is never mandatory, and microphone capture happens only while the push-to-talk key is held.

## Research engine (Milestone 4; design)

```text
hands/research/
  planner.py        objective -> sub-questions -> search queries (LLM, validated JSON)
  search.py         search provider adapter (see decision below)
  fetch.py          the ONLY network module: http(s) GET, timeouts, size cap, content-type allowlist,
                    no cookies or credentials, polite rate limit; runs in a worker
  extract.py        HTML/PDF -> readable text (title, date, author where present)
  sources.py        Source(id, url, fetched_at, sha256, title, publisher, excerpt) in SQLite
  evidence.py       Claim(text, kind, source_ids, quote) with kind = verified | source_claim |
                    inference | unverified | conflicting
  compare.py        groups claims, detects contradictions across sources
  report.py         structured report; every factual sentence must cite source ids, and the
                    generator drops sentences without one; inferences are labelled as such
```

* **Rules:**
  - Quotations are only exact substrings of fetched text, checked deterministically.
  - URLs only come from fetched search results, never from the model.
  - Statistics must appear in a cited source.
  - Unreachable sites are recorded, not hidden, and incomplete research is reported as incomplete.
* **Network:** Phase 1-3 has a test that forbids network modules. Milestone 4 will relax it to
  allow exactly one module (`hands/research/fetch.py`), and that test will enforce it.
* **ChatGPT handoff (optional, no API key):** `research handoff <topic>` builds a structured
  prompt, copies it to the clipboard and opens `https://chatgpt.com/`. The user submits it with
  their own account. `research import` reads the answer from the clipboard and stores it as
  `external_ai` (unverified). Its claims are only verification leads, never evidence.
  There is no session scraping, no credentials and no automation of ChatGPT's interface.
* **Open decision (PO):** the search provider. Options without paid AI APIs are:
  - (a) a browser-driven search with Playwright, which is fragile and has terms-of-service concerns;
  - (b) a search API with a free tier, such as Brave Search, which needs a free key;
  - (c) a self-hosted SearXNG instance, which is heavy for this PC.

  Recommendation: (b), with (a) as a manual fallback.

## Extension points for later phases

- **Senders:** register an executor per action type that calls
  `consume_for_execution` immediately before sending.
- **Desktop UI / voice / hotkey:** build on `build_app()` + `Assistant.handle()`, using
  `CommandResult.data` and an injected `confirm` callback (see "Interfaces" above).
