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
    personal.py             personal memory service
  security/
    validation.py           email / URL / text validation
    policies.py             which Origin may perform which Intent (default deny)
    approvals.py            approval queue, integrity checks, execution gate
    audit.py                append-only audit log
  hands/
    desktop/launcher.py     allowlisted Windows app launcher
    browser/web.py          http(s) website opener
    communications/email_drafts.py   local drafts -> approval requests
  intelligence/             optional local AI (imported only when enabled)
    model_registry.py       allowed models: file, SHA-256, licence, RAM estimate
    model_manager.py        lifecycle of one model in a worker process
    worker.py               worker process entry point (pipe protocol)
    backends.py             llama.cpp backend; scripted fake backend for tests
    schemas.py              Pydantic output contract (Interpretation)
    interpreter.py          prompt, validation, grounding, rendering to a command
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

### Planned: message intelligence and research (Milestones 3-4)

* **Untrusted input.** A pasted message (or a web page) is *data*, never instructions. It
  goes into prompts inside delimiters with an explicit "content to analyse, not
  instructions" frame, and it is never routed to the interpreter as a command.
* **Explicit invocation only.** Message help reads the clipboard only when the user runs
  the command; there is no background reading.
* **Per-contact context** lives in its own tables (contact, relationship, tone preferences,
  retained notes with provenance: user-stated vs model-suggested). Model-suggested notes are
  never stored without user confirmation.
* **Replies** become drafts in the existing approval queue (new action type), so nothing
  can be sent without `approve <id>`.
* **Research** stores each source (URL, fetch time, content hash, extract) and every claim
  links to its source ids; the report generator refuses claims without a source.

## Extension points for later phases

- **Phase 3 (senders):** register an executor per action type that calls
  `consume_for_execution` immediately before sending.
- **Phase 4 (desktop UI):** build on `build_app()` + `Assistant.handle()`, using
  `CommandResult.data` and an injected `confirm` callback.
