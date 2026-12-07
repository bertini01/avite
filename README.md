# Avite

**A local-first personal assistant for Windows that thinks with a small local AI model, but acts
only through deterministic, permission-checked code and your explicit approval.**

> Think intelligently. Execute deterministically. Ask when uncertain. Never exceed authorization.

![The Avite desktop window: an approval request with its exact payload and SHA-256 fingerprint](docs/screenshots/03-approval-dialog.png)

## The problem

General-purpose AI assistants are cloud services. Your requests, memories and drafts leave your
computer, and when an AI is allowed to act it can do things you did not quite ask for. Avite
explores the opposite design:
- everything runs on an ordinary 8 GB laptop with no GPU;
- nothing is sent anywhere unless you start it;
- the language model is an *advisor* that proposes commands, never an *actor* that runs them.

## Core ideas

- **Think intelligently:** a small local model (Qwen2.5-1.5B) turns plain language into a
  *proposed* command. A local embedding model (MiniLM) makes memory search semantic.
- **Execute deterministically:** every proposal is validated, then re-enters the same router,
  permission policy, approval queue and audit log as a typed command. The model cannot reach any
  code path a typed command could not.
- **Ask when uncertain:** a missing draft detail becomes one focused question. An address, website
  or item the model cannot ground in your words is refused, not invented. The model may also
  answer with a clarifying question instead of a command.
- **Never exceed authorization:** default-deny permissions. Approvals are bound to a SHA-256
  fingerprint of the exact content you reviewed. The model can never approve anything.

## What it can do (implemented and tested)

| Area | Capabilities |
|---|---|
| **Desktop** | Open allowlisted apps (Notepad, Calculator, File Explorer) and known websites. Any other `http(s)` address requires your confirmation when the model proposes it. |
| **Personal memory** | Remember things in categories (preferences, goals, projects, facts, temporary notes that expire after 24 h). Ask plain-language questions and get answers from confirmed, unexpired memories with record IDs and provenance. Explicit corrections show the old and proposed values and require confirmation; ambiguous targets are never guessed. Keyword retrieval works offline; MiniLM can rank semantic matches. |
| **Drafts and approvals** | Email and message drafts wait in an approval queue. You see the exact payload and its fingerprint; editing a draft voids the old approval. **Approving records your decision only: Avite has no code that sends email or messages.** |
| **Message help** | Copy a message (Ctrl+C), then ask for reply suggestions or an explanation. Contact-aware tone. The copied text is treated as untrusted data, never as instructions. |
| **Research** | Fetch pages you choose (robots.txt respected). Search seven key-free official APIs: Wikipedia, arXiv, OpenAlex, Crossref, Hacker News, Stack Exchange, GitHub. Nothing is sent until you approve the exact queries. Build an evidence ledger of **exact, offset-verified quotations** for a claim. |
| **Employment discovery and handoff** | Retrieve technical listings from Remotive and Jobicy public APIs; evaluate location, pay, internship, schedule and experience evidence; show reasons and evaluation history; save opportunities; prepare a local, user-reviewed application checklist with confirmed facts and selected document identities. Avite does not inspect employer forms, upload documents or submit applications. |
| **Plain language** | Everyday phrasings ("could you open the calculator", "what do I have saved about my goals?", "keep in mind that…") are recognized deterministically, with no model needed. Other requests ("email jane@example.com and ask if Friday is still on") go to the optional local model. Either way the result is an exact command that goes through the same checks. |
| **Permissions** | Manage named app/site allowlists in `data\permissions.json` (or the selected data folder); custom apps require local absolute `.exe` paths, websites require safe `http(s)` URLs, and built-ins can be disabled. Invalid files stop startup rather than silently reverting to defaults. |
| **Data protection** | Verified local SQLite backups are created daily and before each migration. Use `backup`, `backups`, and confirmed `restore <backup ID>`. Startup recovery (`--restore-backup <ID>`) preserves the old database and sidecars before replacing a damaged database. |
| **Interfaces** | A desktop window (Tkinter) and a command line, both over the same core. |

## Screenshots

| | |
|---|---|
| ![Memory with categories and provenance](docs/screenshots/08-memory.png) | ![The append-only audit trail, including a refused command](docs/screenshots/09-audit-trail.png) |
| Memory: categories, provenance, expiry | Audit trail: every action and refusal |
| ![Research evidence ledger with a verified quotation](docs/screenshots/10-research-evidence.png) | ![The memory guard refusing to load the model](docs/screenshots/02-memory-guard.png) |
| Research: verified quotation; relation computed by rule, labelled unverified | Memory guard: refuses to load the model when RAM is short; exact commands keep working |

More screenshots are in [docs/screenshots](docs/screenshots); all of them show demo data only.

## Requirements

| | |
|---|---|
| OS | Windows 11 (64-bit) |
| Python | 64-bit **Python 3.12** (verified). 3.13 is accepted by setup but untested. |
| Memory | 8 GB RAM total. Without the model, Avite uses about 50 MB. Plain-language requests need **about 2 GB free** to load the local model; below that, Avite refuses to load it and says so. |
| Disk | About 300 MB for packages, plus 1.1 GB for the two model files |
| GPU, accounts, API keys | None required for core use or the browser read path. Optional productivity API clients are separate. |

## Install

1. Install 64-bit **Python 3.12**, free, from [python.org](https://www.python.org/downloads/), or run
   `winget install Python.Python.3.12`.
2. Get the code with `git clone https://github.com/bertini01/avite.git`, or use **Code > Download
   ZIP** on GitHub and extract it. Put the folder where you want to keep it, then double-click
   **`setup.cmd`**. It needs no administrator rights. It:
   - creates an isolated environment (`.venv`) from fully pinned packages (`requirements.txt`, wheels
     only; the llama-cpp-python wheel is checked against its SHA-256);
   - checks the model files' size and SHA-256 against the model registry;
   - lists any missing model files (about 1.1 GB from Hugging Face, free, no account) and downloads
     them **only if you type `yes`**, verifying each one before use;
   - adds Start Menu shortcuts: **Avite** (window) and **Avite (command line)**;
   - runs a final check.
3. Start Avite from **Start Menu > Avite > Avite**.

**Running setup again is safe:**
- it reuses or repairs the environment, including rebuilding a `.venv` whose Python was removed;
- it re-verifies the models;
- it never changes your data.

If a step fails, setup says what to do, and the details are in `setup.log`.

**To remove Avite:**
- delete the Start Menu folder `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Avite`;
- delete the Avite folder. Your data is in its `data` subfolder, so keep a copy if you want it.

There is no standalone `.exe` installer; see [docs/r2-setup.md](docs/r2-setup.md) for why.

### Model download and verification

| Model | Use | File | Size | Licence |
|---|---|---|---|---|
| Qwen2.5-1.5B-Instruct (Q4_K_M GGUF) | Plain-language interpretation, drafting, reply suggestions | `qwen2.5-1.5b-instruct-q4_k_m.gguf` | 1.12 GB | Apache-2.0 |
| all-MiniLM-L6-v2 (F16 GGUF) | Semantic memory and passage ranking | `all-MiniLM-L6-v2-f16.gguf` | 46 MB | Apache-2.0 |

Downloads resume after an interruption. A file whose size or SHA-256 does not match is discarded.
Avite itself re-checks a model's size and SHA-256 before it first loads it in each session, and
refuses a mismatching file. Without the models, every exact command still works.

## Start

| How | What |
|---|---|
| Start Menu > Avite > Avite | Desktop window with plain-language requests (`pythonw app.py --gui --ai`) |
| Start Menu > Avite > Avite (command line) | Interactive command line with plain-language requests |
| `.venv\Scripts\python.exe app.py` | Command line, exact commands only (no model) |
| `.venv\Scripts\python.exe app.py -c "memory" -c "queue"` | Run commands and exit (`-c` is repeatable) |
| `--data-dir <folder>` | Use another data folder (default `data\`, or `AVITE_DATA_DIR`) |

**Desktop window:**
- The tabs provide Chat, Memory, Approvals, Research and Backups views over the same commands and
  security checks as the CLI. Employment adds discovery, local document import, document-use choice,
  evaluation and save/dismiss actions. You can review/confirm or forget memories, inspect and decide
  approval requests, add/show/refresh research sources, and create/list/restore backups.
- Commands run in the background, so the window stays responsive.
- **Cancel** stops a step that is using the local model. It is honest about steps it cannot stop,
  such as a web fetch.
- Approvals open a dialog showing exactly what will be approved. Only the **Confirm** button
  approves; Enter, Escape and closing the dialog all decline.
- The status bar shows the model state and the number of pending approvals.
- App/site permissions are read from `data\permissions.json` (or the selected `--data-dir`) at
  startup. The file overlays the built-in entries:

  ```json
  {
    "apps": {
      "visual studio code": "C:\\Program Files\\Microsoft VS Code\\Code.exe"
    },
    "sites": {
      "python docs": "https://docs.python.org/"
    },
    "disabled_apps": ["calculator"],
    "disabled_sites": ["youtube"]
  }
  ```

  Remove a custom entry by deleting its key; `disabled_apps` and `disabled_sites` accept only
  built-in names. Custom app/site entries are user-only: a local-model request for one still needs
  your confirmation. Restart Avite after editing the file.
- Type `backup` to create a snapshot, `backups` to list snapshots, or `restore <backup ID>` to
  restore one. Restore confirms the exact backup, preserves the current database, and closes Avite;
  reopen it afterward.

If Avite cannot open a damaged database, use the command-line shortcut and run
`.venv\Scripts\python.exe app.py --restore-backup <backup ID>`. This recovery path confirms first
and preserves the unreadable database and any SQLite WAL/SHM sidecars as separate files.
Automatic backups are kept in `data\backups` and are not pruned automatically. They remain local
and, like the database, are not encrypted; keep a copy on another drive if you need protection from
device loss.

### Use an existing Edge sign-in (read-only)

Avite can connect to an explicitly shared Google Calendar, Toggl Track, or Notion tab in your
existing Edge profile. This uses the website session already held by Edge; it does not export
cookies, read passwords, or require provider API keys. The bridge is local to this computer and
only reads visible page text after you choose **Share this provider tab** in the Avite extension.

1. Keep Avite running and enter `productivity browser setup`.
2. In Edge, open `edge://extensions`, enable **Developer mode**, and choose **Load unpacked**.
   Select the extension directory printed by Avite.
3. Open the extension's **Connection settings** and enter the local endpoint and setup
   token printed by Avite. The token is protected in Avite's local credential store and saved in
   Edge's extension storage.
4. Open Calendar, Toggl Track, or Notion in Edge and click the Avite extension's
   **Share this provider tab** button. Avite can then use `productivity browser read` to return
   visible page text, or `productivity browser open calendar|toggl|notion` to open a provider in
   the same Edge profile.

If a site asks you to sign in, do so directly in Edge, then share the provider tab again. Sharing
is read-only: browser-based writes, edits, and submissions are not implemented. Keep Avite open
while using the bridge. Browser access is user-only and is not available to model-proposed
commands. The separate API-based productivity operations remain optional and are not required for
this browser read path.

## Example session

```text
> remember I prefer short, friendly emails
Remembered (#1) as communication preference.

> draft email to jane@example.com | Subject: Friday | Hi Jane,\nIs Friday still on?\nThanks
Draft #1 saved locally. Approval request #1 queued (pending).
    Payload SHA-256: 8f4a0f38…
Nothing has been sent. Review with 'queue', then 'approve 1' or 'reject 1'.

> approve 1                      (shows the exact request; you type 'yes')
Approved request #1. Avite cannot send email or messages: nothing was sent.

> open cmd
'cmd' is not an allowlisted application. Allowed: calculator, file explorer, notepad.

> research add https://www.who.int/news-room/fact-sheets/detail/malaria
> research claim Malaria deaths fell globally in 2024
> research extract 1
> research evidence 1
Status (UNVERIFIED automatic suggestion, not a fact check): Contradicted …
  [E1] "The estimated number of malaria deaths stood at 610 000 in 2024 compared to 598 000 in 2023."
        chars 3041-3133; quote verified against stored text; computed by rule from stated figures
```

**Everyday phrasings work instantly, with or without the model.** Requests such as "keep in mind
that I'm vegetarian", "what do I prefer for emails?", "anything pending?" or "could you open the
calculator" are recognized by deterministic rules in under a millisecond. They become the exact
command; anything that saves, deletes or edits is shown ("Interpreted as: …") and confirmed first.
- **Measured** on the 60-request evaluation: 35/60 decided this way, with **0 wrong runnable
  commands** (`evaluation/m1/`).
- These requests work even when the memory guard refuses to load the model.

With the local model (`--ai`), anything else is interpreted by the model as a *proposed* command.
- **Measured** on the 60-request evaluation on the target machine (model only, 2026-11-26):
  - 45/60 requests got the correct action;
  - the 3 invented email addresses the model proposed were all refused by grounding;
  - the only 2 runnable wrong commands were refused by the app allowlist.
- Exact commands never touch the model.
- **Runs directly:** read-only requests, draft preparation (drafts still wait for approval), and
  opening allowlisted apps and known websites.
- **Needs your `yes` first:** any other web address, remembering, forgetting and editing. Avite
  shows the exact command before running it.
- Anything containing "approve" or "reject" is never interpreted: you must type `approve <id>`.

Type `help` for the full command list.

## Security and privacy boundaries

- **Local by default:** the database, memories, drafts, employment profile and documents, audit log
  and models stay on your PC.
- **Network:** research and employment retrieval use the existing bounded fetch module. Employment
  sends only fixed category requests to Remotive and Jobicy; candidate details and document contents
  are never sent. Retrieval runs only on an employment command you type.
- **Sending:** none. No code sends email, messages or applications. Approval only records your
  decision.
- **The model is untrusted:**
  - its output is schema-validated and grounded in your own words (addresses, URLs and ids must
    appear in what you typed);
  - its proposals cannot approve, reject, send or change memory without your typed confirmation;
  - permissions are default-deny per origin.
- **Retrieved and copied text is data, never instructions.**
- **Audit:** an append-only log (enforced by database triggers) records every action, refusal and
  error. Message and research text are kept out of it.

Details, including what is *not* protected: [SECURITY.md](SECURITY.md).

## Architecture

The interfaces (window and command line) feed one core. Text goes to the deterministic router; if
it isn't an exact command, it goes to the model interpreter instead. Either way it then passes the
policy engine, the handlers, the approval queue for anything outbound, and the audit log, all on
SQLite. The models run in separate worker processes. See [ARCHITECTURE.md](ARCHITECTURE.md),
including which parts are deterministic and which use AI.

**Stack:**
- Python 3.12 (standard library for the core: `sqlite3`, `tkinter`, `urllib`, `ctypes`);
- llama-cpp-python 0.3.38 (CPU) for both models;
- Pydantic 2 for validated model output;
- truststore for HTTPS through the Windows certificate store;
- pytest.

## Current limitations

- **Model quality:** the 1.5B model is the weak point.
  - Plain-language understanding depends on wording; it sometimes asks a clarifying question
    where a lookup was expected.
  - Writing quality is modest.
  - In research, automatic relations are often wrong, so they are always labelled *unverified*
    until you confirm them (measured: [evaluation/r3](evaluation/r3/README.md)).
- **Speed:** the first plain-language request loads the model, which takes about 30 s on the
  target machine.
- **No sending,** no WhatsApp or email integration: drafts are copied or approved, not sent.
- **No standalone installer;** Python must be installed first.
- **Not yet built:** tray icon, global hotkey and voice (planned, not started).
- **Research:** there is no general web search, only key-free APIs and pages you add.
  JavaScript-only pages, PDFs and paywalled pages are not readable.
- **Employment:** the first discovery asks whether to use imported documents or the profile alone.
  TXT, Markdown and DOCX text can be extracted locally; other file types are inventoried but not
  text-extracted. Worldwide-only listings stay eligibility-unclear unless they explicitly include
  Rwanda/Africa. Application handoff requirements are heuristic, the employer form is not inspected,
  and every answer, declaration, attachment and final submission must be reviewed and completed by
  the user. Opening a destination does not mark a job submitted; recorded outcomes are user reports.
  Listings are not guaranteed legitimate and scores do not predict hiring success.
- **Backups:** validated database snapshots include employment document bytes; missing managed
  files can be recovered from a fingerprint-verified snapshot without overwriting existing files.
  Backups are local and unencrypted.
- **Approval fingerprints** detect changes but are not keyed. Someone who can already write to
  your files could forge a request (see SECURITY.md).

## Documentation

| Document | Contents |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Components, data flow, deterministic vs AI, external boundaries |
| [SECURITY.md](SECURITY.md) | Implemented protections, how they are tested, known gaps |
| [docs/employment-workspace.md](docs/employment-workspace.md) | Local document workspace, commands, source access terms and current limits |
| [docs/portfolio.md](docs/portfolio.md) | Product overview, five-minute demo, engineering decisions, future work |
| [docs/design-notes.md](docs/design-notes.md) | Detailed design record (decisions, measurements, history) |
| [DEVELOPMENT.md](DEVELOPMENT.md) / [TESTING.md](TESTING.md) | Working on the code; test strategy |
| [docs/r1-desktop-window.md](docs/r1-desktop-window.md), [docs/r2-setup.md](docs/r2-setup.md), [docs/r3-reliability.md](docs/r3-reliability.md) | Release verification records (window, setup, reliability) |
| [CHANGELOG.md](CHANGELOG.md) | History by milestone |

Status: a working personal project and portfolio piece (version 0.1.0). It is not a
production-grade or security-certified product.
