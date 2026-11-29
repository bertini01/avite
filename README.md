# Avite

A personal, local-first desktop assistant for Windows 11. Phase 1 (**Avite Core**) is a
command-line assistant that launches allowlisted apps, opens websites, remembers things
about you, and prepares email drafts that wait in an approval queue.

**Nothing leaves your computer.** Phase 1 contains no code capable of sending email or
messages; approving a draft only records your decision. All data stays in a local SQLite
database.

## Requirements

- Windows 11
- Python 3.11 or newer (developed on 3.12.1)
- No third-party runtime packages (standard library only)

## Install on Windows (no administrator rights)

1. Install **64-bit Python 3.12**, free, from [python.org](https://www.python.org/downloads/), or run
   `winget install Python.Python.3.12`.
2. Put the Avite folder where you want to keep it, then double-click **`setup.cmd`**. It:
   - creates an isolated environment (`.venv`) with pinned packages;
   - checks the model files (size and SHA-256);
   - offers to download the missing ones (about 1.1 GB from Hugging Face) **only if you type `yes`**;
   - adds Start Menu shortcuts.
3. Start Avite from the **Start Menu: Avite > Avite**, which opens the desktop window without a
   console. You can also double-click `start-avite.cmd`.

**Running setup again** is always safe: it repairs the environment, re-checks the models and never
changes your data. **If a step fails,** setup says what to do; the details are in `setup.log`.

**To remove Avite:**
- Delete the Start Menu folder `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Avite`.
- Delete the Avite folder. Your data is in its `data` subfolder unless you set `AVITE_DATA_DIR`, so
  keep a copy if you want it.

## Run

```powershell
cd C:\Users\user\Desktop\avite
py app.py                         # interactive
py app.py -c "memory"             # run one or more commands and exit (-c is repeatable)
py app.py --data-dir D:\AviteData # use another data directory
```

**Desktop window:**

```powershell
pythonw app.py --gui              # window, no console
pythonw app.py --gui --ai         # with plain-language requests (local model)
```

- **Same core as the command line,** with the same commands.
- **Approvals and other confirmations** open a dialog that shows exactly what will happen.
  - Only the **Confirm** button approves; Enter, Escape and closing the dialog all decline.
- **Long operations** run in the background. **Cancel** can stop a step that is using the local
  model, but not other steps, such as a web fetch.
- **The status bar** shows the model state and the number of pending approvals.
- **Memory needed:** plain-language requests need about **2 GB of free memory** to load the local
  model. Below that, Avite refuses to load it and says so, and exact commands keep working.
  Measurements: `docs/r1-desktop-window.md`.

Data lives in `data\` next to `app.py` (database `avite.db`, logs in `logs\`), unless
`AVITE_DATA_DIR` is set (environment variable or `.env`; see `.env.example`).

## Commands

| Command | What it does |
|---|---|
| `open notepad` / `open calculator` / `open file explorer` | Launch an allowlisted app |
| `open youtube` / `open whatsapp` / `open gmail` / `open google` | Open a known website |
| `open example.com`, `open https://...` | Open any http(s) website |
| `remember I prefer concise email drafts` | Save a memory (category guessed: preference, communication, goal, project, fact) |
| `remember goal: ...`, `remember temporarily: ...` | Choose the category; temporary memories expire after 24 h |
| `memory` / `memory goals` / `memory birthday` | List by category / one category / search (semantic with `--ai`) |
| `memory edit 3 <text>`, `memory move 3 goal`, `memory confirm 3` | Correct, recategorise, accept an AI-suggested memory |
| `forget 3` | Delete memory #3 |
| `contact add Sam \| relationship: girlfriend \| tone: warm, short` | Add a contact (`contact set`, `contact note`, `contact forget`, `contacts`) |
| `reply to Sam \| say sorry, I was in meetings` | Copy their message first (Ctrl+C): suggests replies with `--ai` |
| `explain from Sam`, `revise make it warmer` | What the copied message seems to say; change the suggestion |
| `research add https://...` | Fetch one page you choose (robots.txt respected, polite, 2 MB cap) and keep its text |
| `research paste` | Same for links on the clipboard (lists them and asks first) |
| `research sources`, `research show 1`, `research refresh 1`, `research forget 1` | Manage retrieved sources |
| `research plan <question>` | Plan a search: chosen sources (with reasons), sub-questions and the exact queries. Nothing is sent |
| `research run` | Approve the plan (type `yes`) and search Wikipedia, arXiv, OpenAlex, Crossref, Hacker News, Stack Overflow or GitHub |
| `research results`, `research select 1,3` | Review candidates (authors, dates, DOI or arXiv ID, relevance); fetch the chosen ones (asks first) |
| `research claim <statement>`, `research extract 1` | Check a claim against your stored sources (offline): exact, verified quotations |
| `research evidence 1` | Evidence ledger: verified quotations with provenance, conflicts, source facts. Automatic relations and the status are unverified suggestions, not a fact check |
| `research mark 3 supports`, `research reject 3` | Confirm, correct or discard an evidence item (model labels are unverified until you confirm them) |
| `research query 2 <words>`, `research drop 2`, `research providers a,b`, `research cancel` | Revise or cancel a plan before it runs |
| `use 1` / `copy 1` | Queue suggestion 1 as a WhatsApp draft for approval / copy it to paste yourself |
| `draft email to a@b.com \| Subject: Follow-up \| Hello...` | Save a local draft and queue it for approval (`\n` = line break) |
| `edit 1 body New text` (or `to` / `subject`) | Change a pending or approved draft; the old request is superseded and the new one needs approval again |
| `queue` / `queue all` | Pending requests / full history |
| `show 1` | Full content and SHA-256 of request #1 |
| `approve 1` | Shows the exact request, asks you to type `yes` |
| `reject 1` | Reject request #1 |
| `audit` / `audit 50` | Recent audit-log entries |
| `help`, `exit` | |

## Natural language (optional local AI)

```powershell
py app.py --ai                      # default model: qwen2.5-1.5b (see DEVELOPMENT.md to install)
py app.py --model qwen3-4b
```

With `--ai`, anything that is not an exact command is interpreted by a small model that
runs entirely on this PC, e.g. "could you open the calculator", "what do you remember
about my email preferences", "email jane@example.com and ask if Friday is still on".

- Exact commands never touch the model.
- Reading actions and preparing drafts run directly; drafts still wait for `approve <id>`.
- Opening apps, remembering, forgetting and editing show the exact command first and run
  only after you type `yes`.
- The model cannot approve, reject or send anything. It also refuses to make up email
  addresses, websites or item numbers you did not mention.
- `model` shows its state and memory use; `model unload` frees the memory immediately. It
  unloads by itself after 5 minutes idle (`AVITE_MODEL_IDLE_SECONDS`).
- The model needs about 1.9 GB of free RAM. If less is free, Avite refuses to load it and
  says so; set `AVITE_MODEL_MEMORY_CHECK=warn` to load anyway (slower while Windows pages).
- Anything containing "approve" or "reject" is never interpreted: type `approve <id>` exactly.
- Email requests ("email john@example.com that I'll be late") are drafted in two passes (plan,
  then text). Sentences that add details you didn't give are pointed out, and the draft waits for
  your approval.
- `open whatsapp` opens WhatsApp Desktop if it's installed, otherwise WhatsApp Web.
- Research fetches a page only when you type `research add` (or confirm `research paste`). It
  respects robots.txt and refuses local/private network addresses. Retrieved text is stored as
  data and never followed as instructions. It is free: no API keys and no paid services.
- Message help reads the clipboard only when you ask (`reply`, `explain`, "help me reply to
  this"). It never reads or monitors messages by itself, and it never sends anything.

## Safety model (short version)

- Only allowlisted apps can launch, by absolute path, with no shell.
- Only `http`/`https` URLs open; `file:`, `javascript:`, protocol handlers, embedded
  credentials and non-ASCII hostnames are refused.
- Approvals are bound to a SHA-256 of the exact payload. If the draft changes, the
  request is permanently invalidated. Editing a draft supersedes its request (and revokes any
  approval). Only you (not an AI model) can approve, and an approval is only valid for
  execution for 24 hours.
- Every action, refusal and error is written to an append-only audit log.

See [ARCHITECTURE.md](ARCHITECTURE.md) for details, [DEVELOPMENT.md](DEVELOPMENT.md) to
work on the code and [TESTING.md](TESTING.md) for the test strategy.
