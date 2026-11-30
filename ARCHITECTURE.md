# Architecture

Avite is one Python process (the **core**) plus, when local AI is used, up to two **model worker
processes**. All interfaces call the same core, `Assistant.handle(text) -> CommandResult`, so
behaviour and safety rules are identical in the window and on the command line.

The detailed design record, with decisions, measurements and alternatives considered, is in
[docs/design-notes.md](docs/design-notes.md).

## Overview

```mermaid
flowchart TB
    subgraph UI["Interfaces"]
        GUI["Desktop window<br/>(Tkinter, main thread)"]
        CLI["Command line<br/>(REPL / -c)"]
    end

    subgraph CORE["Core process: one core thread owns the app"]
        A["Assistant<br/>exact command?"]
        R["Router<br/>text → Command"]
        I["Interpreter<br/>prompt → validated proposal"]
        P["Policy engine<br/>default deny, per origin"]
        D["Dispatcher + handlers"]
        AQ["Approval service<br/>SHA-256 fingerprint, 24 h TTL"]
        AU["Audit log<br/>append-only"]
        DB[("SQLite<br/>avite.db")]
    end

    subgraph WORKERS["Model workers (separate processes)"]
        Q["Qwen2.5-1.5B<br/>llama.cpp, CPU"]
        M["MiniLM-L6<br/>embeddings"]
    end

    subgraph EXT["Outside Avite"]
        APPS["Allowlisted apps<br/>and browser"]
        NET["Web pages and<br/>key-free research APIs"]
        CLIP["Clipboard"]
    end

    GUI --> A
    CLI --> A
    A -- "exact command" --> R
    A -- "everyday phrasing<br/>(rules; writes confirmed)" --> R
    A -- "anything else" --> I
    I <--> Q
    I -- "proposal as exact text" --> R
    R --> P --> D
    D --> AQ
    D --> AU
    AQ --> DB
    AU --> DB
    D --> DB
    D <--> M
    D -- "launch (allowlist, no shell)" --> APPS
    D -- "research only, fetch.py" --> NET
    D -- "only inside reply / explain / copy / research paste" --> CLIP
```

**Request path.** `Assistant` first asks the deterministic `Router` whether the text is an exact
command.
- **Exact command:** it goes straight to the policy engine and dispatcher. The model is never
  consulted.
- **A recognized everyday phrasing** (`core/phrases.py`, with or without `--ai`): a deterministic
  rule turns it into exact command text, re-parsed by the router. Reads run directly. Writes, and
  any non-catalog web address, show "Interpreted as: …" and run as `USER` only after confirmation.
  Unclear requests get a question; things Avite cannot do get a refusal. The model is never
  consulted.
- **Anything else** (only with `--ai`): it goes to the `Interpreter`, which asks the model for a
  structured proposal, validates it, and renders it back to *exact command text*. That text is
  parsed by the same router and checked by the same policy, as origin `MODEL`. If the policy does
  not allow `MODEL`, Avite shows the exact command and runs it as `USER` only after the user types
  `yes`, or presses Confirm in the window.

## Deterministic vs AI

| Component | Kind | What it decides |
|---|---|---|
| Router (`core/router.py`) | Deterministic | Which command a text is, with arguments |
| Phrase recognizer (`core/phrases.py`) | Deterministic | Which everyday phrasing maps to which exact command (or a question or refusal); never approve, reject or exit |
| Policy engine (`security/policies.py`) | Deterministic | Whether an origin (`USER`, `MODEL`, `SYSTEM`) may run an intent; default deny |
| Approval service (`security/approvals.py`) | Deterministic | Approve / reject / supersede / expire / invalidate; integrity checks |
| Audit log (`security/audit.py`) | Deterministic | What is recorded (append-only) |
| App launcher, website opener (`hands/`) | Deterministic | Allowlisted executables by absolute path; `http(s)` URLs only |
| Memory answers and corrections (`memory/`) | Deterministic | Answers quote relevant, confirmed, unexpired records with IDs and provenance; update candidates require an exact-field match and explicit confirmation |
| Memory categories, expiry, provenance (`memory/`) | Deterministic | Category by keyword rules (user-correctable); AI-suggested memories stay unconfirmed |
| Research fetching, discovery and extraction (`hands/research/`) | Deterministic | robots.txt, rate limits, caps, parsing, deduplication, exact quotation offsets |
| Research numeric rule and downgrade checks | Deterministic | "rose/fell" from stated figures; checks may only *downgrade* a model relation |
| Interpreter (`intelligence/interpreter.py`) | **AI** (Qwen), then deterministic validation | Proposes a command. Pydantic schema, grounding against the user's words and re-parsing decide whether it is usable. |
| Email composer (`intelligence/composer.py`) | **AI** (two passes), then deterministic checks | Drafts text; invented facts, placeholders and unknown numbers are removed or refused |
| Message assistant (`intelligence/message_assistant.py`) | **AI**, then deterministic checks | Reply suggestions and explanations; nothing is sent |
| Research planner, evidence classifier | **AI**, then deterministic checks | Suggested sub-questions and queries (labelled), and suggested relations (stored as *provisional*, shown as *unverified*) |
| Semantic memory search (`intelligence/embeddings.py`) | **AI** (MiniLM embeddings) | Ranking only; keyword fallback on any failure |

The AI components only *suggest*. Nothing they output reaches a side effect without passing
through the deterministic components above.

## Components

**Interfaces** (`interface/`)
- **Command line** (`cli.py`): an interactive REPL, or one-shot `-c` commands.
- **Desktop window** (`gui.py`):
  - A `CoreRunner` thread builds the app and runs every command through the command line's own
    `handle`. Tk stays on the main thread; the two exchange events through a queue.
  - Confirmations block the core thread and show a modal dialog in which only the Confirm button
    approves.
  - Cancel sets the model's cancel flag and reports what actually happened.

**Core** (`core/`)
- `assistant.py` is the front door.
- `router.py` is the deterministic parser.
- `dispatcher.py` runs route → policy → handler → audit. Handled errors become failed results;
  anything else is logged with its traceback and audited as an error.
- `lifecycle.build_app()` is the composition root that wires everything with injectable side
  effects. This is how tests use fakes and never launch real apps.

**Local model workers** (`intelligence/model_manager.py`, `worker.py`)
- **One process per model,** started with `multiprocessing` (spawn) on first use and stopped when
  idle (5 min for Qwen, 2 min for MiniLM), on `model unload`, or on exit. Stopping the process
  returns all of its memory to the operating system.
- **Before loading:**
  - the file's size and SHA-256 must match the registry;
  - the **memory guard** refuses to load if available RAM is below the model's estimate (Qwen:
    1,797 MiB).
- **Generation:**
  - grammar-constrained JSON output where a schema is given;
  - cooperative cancellation between tokens;
  - a stuck worker is killed after a grace period;
  - a crashed worker is reported, and the next request starts a fresh one;
  - single-flight: a second request gets "busy", never a second model.

**Memory and persistence** (`memory/`)
- One SQLite database (`data/avite.db`), with the schema version in `PRAGMA user_version`.
- Migrations are an append-only list, each applied in one transaction. A failed or interrupted
  migration leaves the previous version intact, and this is tested with a hard kill.
- The SQLite online backup API creates validated local daily snapshots and a snapshot before every
  migration. The user can create and list snapshots; restore validates and migrates a temporary
  candidate before replacing the live database, after preserving the current state.
- Startup recovery preserves an unreadable database and its WAL/SHM sidecars before installing a
  validated backup. Automatic retention is intentionally unbounded to avoid deleting user data.
- Schema v7 adds immutable memory revision snapshots. The previous and updated memory states are
  written transactionally; existing memory IDs and other records are not rebuilt.
- Tables: memories (with category, provenance, confidence, expiry), memory revisions, contacts, drafts, approval
  requests, the audit log, research sources, documents, claims and evidence, and a daily API-usage
  ledger. Embedding vectors are cached per memory text hash.

**Research** (`hands/research/`, plus the planner and classifier in `intelligence/`)
- **Ingestion:** `research add` / `paste` fetch only URLs the user gives.
- **Discovery:** `research plan` shows the exact queries per provider (after a privacy screen);
  `research run` sends them only after a typed `yes`; `research select` fetches the chosen results.
- **Evidence:**
  - `research extract` segments stored text with exact offsets and ranks passages (keywords plus
    MiniLM);
  - it applies the numeric rule, or asks the model for a provisional relation;
  - `research evidence` re-verifies every quotation against the stored text.

**Permissions, approvals, audit** (`security/`): see [SECURITY.md](SECURITY.md).

## External interaction boundaries

| Boundary | When it is crossed | Controls |
|---|---|---|
| Launch an application | `open <app>` | Fixed allowlist (Notepad, Calculator, File Explorer), absolute path under `%SystemRoot%`, no shell, no arguments from text |
| Open a website | `open <site or url>` | `http`/`https` only. Credentials in URLs, `file:`, `javascript:` and non-ASCII hosts refused. A model proposal for a non-catalog site needs confirmation. |
| Desktop protocol app | `open whatsapp` when WhatsApp Desktop is installed | Fixed protocol list; nothing is sent |
| Network | `research add/paste/refresh/run/select` only | One module (`hands/research/fetch.py`), enforced by a test; details in SECURITY.md |
| Clipboard | Read only inside `reply`, `explain`, `research paste`; written only by `copy <n>` | Never polled, never stored, never audited |
| Email / messaging | **Never.** There is no sender. | `approve` records a decision only. A future sender would have to pass `consume_for_execution`. |
| Model files | Read by the worker processes | Size + SHA-256 verified; downloaded only by `setup.cmd` after consent |

## Process and threading model

```mermaid
flowchart LR
    T["Tk main thread<br/>(window, dialogs)"] <-- "events (queue.Queue)" --> C["Core thread<br/>(app, SQLite connection)"]
    C <-- "pipe" --> W1["Qwen worker process"]
    C <-- "pipe" --> W2["MiniLM worker process"]
```

- **SQLite:** the connection is owned by the thread that created it (the core thread).
- **Window:** it never blocks. Long steps run on the core thread while the window polls for events
  every 100 ms. Measured: the longest UI stall during a real model load was 79 ms
  ([docs/r1-desktop-window.md](docs/r1-desktop-window.md)).

## Code layout

```text
app.py                 entry point (py app.py [--gui] [--ai])
avite/
  config.py            settings, allowlists, .env
  core/                router, dispatcher, assistant, lifecycle (composition root)
  security/            policies, approvals, audit, validation
  memory/              database + migrations, repositories, personal memory, contacts
  hands/               desktop launcher, browser, protocol apps, clipboard, drafts, research
  intelligence/        model registry/manager/worker/backends, interpreter, composer,
                       message assistant, embeddings, research planner, evidence classifier
  interface/           cli.py, gui.py
install/installer.py   setup.cmd's installer (standard library; never imported by avite/)
scripts/               benchmarks, evaluations, demo and screenshot drivers
evaluation/            research-evidence evaluation data and results
tests/                 pytest suite (fakes for apps, browser, clipboard, network and models)
```
