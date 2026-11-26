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
  interface/
    cli.py                  REPL and one-shot (-c) modes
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

## Extension points for later phases

- **Phase 2 (LLM):** a model proposes text commands with `Origin.MODEL`; the policy table
  already limits it to reads and draft creation. A learned intent classifier can sit in
  front of `Router`, keeping the router as the deterministic fallback.
- **Phase 3 (senders):** register an executor per action type that calls
  `consume_for_execution` immediately before sending.
- **Phase 4 (desktop UI):** build on `build_app()` + `Dispatcher.handle()`, using
  `CommandResult.data` and an injected `confirm` callback.
