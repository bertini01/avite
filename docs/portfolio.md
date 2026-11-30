# Avite: portfolio overview

## Product overview

Avite is a personal assistant for Windows that runs entirely on an ordinary 8 GB laptop with no
GPU, no cloud service and no API key.
- It remembers things about its user.
- It prepares email and message drafts, opens apps and websites, and helps reply to messages.
- It collects research evidence as exact, verifiable quotations.

**What makes it different is where the AI sits.** A small local language model (Qwen2.5-1.5B)
understands plain language, but it only *proposes* commands. Every proposal is validated and
then goes through the same deterministic router, default-deny permission policy, approval queue
and append-only audit log as a command the user typed. Anything that would leave the computer
needs explicit, fingerprinted approval, and the model can never approve. Avite has no code that
sends email or messages at all.

> Think intelligently. Execute deterministically. Ask when uncertain. Never exceed authorization.

**At a glance:**
- Python 3.12; 693 automated tests.
- Tkinter desktop window and a command line over one core.
- SQLite with transactional migrations.
- Two local models in separate worker processes.
- One-command per-user setup that downloads models only after typed consent and verifies them.

## Five-minute demo walkthrough

**Setup:** Avite installed with `setup.cmd`, started from **Start Menu > Avite > Avite**, using a
fresh demo data folder. Step 4 needs about 2 GB of free memory. If less is free, show the memory
guard instead (screenshot 02); that is part of the story too.

| Time | Action | What to point out |
|---|---|---|
| 0:00 | The window opens (Start Menu shortcut, no console) | Local only: the status bar shows the model state and pending approvals |
| 0:20 | `remember I prefer short, friendly emails`, `remember goal: publish the Avite portfolio`, `remember temporarily: dentist on Thursday`, then `memory` | Categories assigned by rules; provenance "[you said]"; the temporary note expires in 24 h (screenshot 08) |
| 1:00 | `draft email to jane@example.com \| Subject: Friday \| Hi Jane,\nIs Friday still on?\nThanks` | The draft is saved locally, with an approval request and its SHA-256 fingerprint. "Nothing has been sent." |
| 1:30 | `edit 1 body Hi Jane,\nIs Saturday better?\nThanks`, then `queue all` | Editing supersedes request #1; #2 needs a fresh approval. An approval never carries over to changed content. |
| 2:00 | `approve 2` | The dialog shows the exact payload and fingerprint; Cancel has the focus, and only **Confirm** approves (screenshot 03). Result: "Approved … nothing was sent": there is no sender. |
| 2:30 | `open cmd`, then `audit 8` | Refused: not on the allowlist. The append-only audit trail shows every action and the refusal (screenshot 09). |
| 3:00 | Plain language: `what do I have saved about my goals?` | The first request loads the model (about 30 s; the window stays responsive, with the longest stall measured at 79 ms). The model's proposal (a memory lookup, as seen on the command line in earlier testing) runs through the same router and policy. The answer depends on the wording; see the fallbacks below. |
| 3:40 | `please write an email to jane@example.com asking whether Friday is still on`, then press **Cancel** while it is thinking | Generation stopped 1.4–1.8 s after Cancel in the validation runs: "Generation was cancelled." (screenshots 06–07). Approvals are unchanged. |
| 4:10 | `research add https://www.who.int/news-room/fact-sheets/detail/malaria`, `research claim Malaria deaths fell globally in 2024`, `research extract 1`, `research evidence 1` | robots.txt respected. The quotation is verified at exact character offsets, and "contradicted" is computed by a deterministic rule from the stated figures (610 000 in 2024 vs 598 000 in 2023). It is still labelled UNVERIFIED until a human confirms it (screenshot 10). Needs internet. |
| 4:50 | Close | Optional: screenshot 11 shows a damaged database reported with recovery advice, the file left untouched. |

**Fallbacks:**
- **Too little free memory:** step 3:00 shows the guard's message, and exact commands keep
  working.
- **Model answers poorly:** the 1.5B model sometimes asks a clarifying question instead of
  looking something up. Say so; it is a documented limitation.
- **No internet:** skip the research step, or show screenshot 10.

## Key engineering decisions

1. **The model proposes, deterministic code disposes.**
   - Model output is grammar-constrained JSON, validated by Pydantic, and grounded in the user's
     own words.
   - It is rendered back to exact command text and re-parsed by the same router.
   - So the model has no private path to any side effect, and a test proves it cannot approve.
2. **Approvals bound to content, not to ids.**
   - A SHA-256 of the canonical payload is checked when the request is shown, when it is approved,
     and when it is executed.
   - Approval is a compare-and-set on the hash the user saw, and edits supersede.
   - Execution (not built) would consume an approval once, within 24 h.
3. **A model in its own process.**
   - Unloading means ending the process, so memory really returns to Windows.
   - A hung native call can be killed, and a crash cannot take the app down.
   - **Considered and rejected:** loading in-process (memory not reliably released; native calls
     not interruptible).
4. **A memory guard instead of hoping.**
   - On 8 GB with a browser open, loading a 1.8 GB model could freeze the machine.
   - Avite measures available memory with the same Windows API as the OS. Below the estimate it
     refuses and explains, and exact commands keep working.
   - The estimate was validated against real peaks: 1,843 MiB measured vs a 1,797 MiB estimate.
5. **Model choice by measurement.**
   - Qwen2.5-1.5B (Q4_K_M) was chosen over Qwen3-4B after benchmarking on the target machine: the
     4B timed out on free text and needs 2.9 GB.
   - Qwen2.5-3B was rejected for its licence.
   - MiniLM via the same llama.cpp runtime: semantic memory with no new dependency (16/16 top-1
     on paraphrases, against 2/16 for keywords).
6. **One network module.**
   - Only `hands/research/fetch.py` may use the network, enforced by static and runtime tests.
   - Everything else is provably offline.
   - It uses the standard library (`urllib`) instead of HTTPX or Trafilatura. Trafilatura was
     measured: +76 MB RAM and 8× slower for the same recall.
7. **Zero cost and keyless.**
   - DuckDuckGo scraping was rejected (no official API, robots conflict).
   - Seven key-free official APIs are used with their published rate limits, plus a persistent
     daily cap.
8. **Evidence, not verdicts.**
   - Measured on 58 real claims, the 1.5B model called contradicting passages "supports" too
     often.
   - So Avite became an *evidence finder*: exact, offset-verified quotations, a deterministic
     numeric rule, and checks that can only downgrade. Every automatic relation is labelled
     *unverified* until a human confirms it.
9. **One core for every interface.**
   - The window runs the command line's own `handle` on a dedicated core thread. Tk stays on the
     main thread.
   - Confirmations go through the same callback as the command line, so there is no GUI-only
     bypass.
10. **Setup instead of a packaged .exe (for now).**
    - A venv-based `setup.cmd`: per-user, no administrator rights, pinned wheels, hash-checked
      llama-cpp, consent-gated and verified model downloads, and safe re-runs.
    - PyInstaller and Inno Setup were investigated and deferred: native DLL collection, the spawn
      worker, 1.1 GB of models, and antivirus false positives.
11. **Fail visibly, never silently** (reliability pass).
    - Damaged or locked databases, broken environments, missing packages and worker crashes were
      each reproduced, and now give a clear message with recovery advice.
    - User data is never modified, and migrations are proven safe against a hard kill.

## Limitations and future work

**Current limitations (honest):**
- **Language quality is the weak point.**
  - In plain-language understanding, 45/60 requests got the correct action on the evaluation set;
    wording matters.
  - Writing quality is modest.
  - Research relations are unreliable, hence the *unverified* labels.
- **Speed:** a first plain-language request takes about 30 s, because it loads the model.
- **No sending integration, tray icon, hotkey or voice.**
- **No standalone installer:** Python 3.12 must be installed first.
- **Research:** no general web search; JavaScript-only pages, PDFs and paywalls are unreadable.
- **Data:** the database and local backups are not encrypted; backups remain on-device and are
  retained indefinitely. Approval hashes are unkeyed.

**Future work, if pursued:**
- **Sending:** a security review of the execution path, then per-channel senders that call
  `consume_for_execution`.
- **Packaging:** a one-folder PyInstaller build and a per-user Inno Setup installer.
- **Desktop experience:** a tray icon, a global hotkey, and optional push-to-talk (measure RAM
  first).
- **Research:** structured evidence extraction with a human-authored benchmark (designed; gold
  annotations in progress), and reports with citation enforcement.
- **Better models:** on a 16 GB machine, a 3–4B model would be the better choice.
- **Data:** a keyed approval MAC and database export.

## Screenshots

All taken from the real window on demo data, with window-only capture (`PrintWindow`), so no other
application can appear.

| File | Shows |
|---|---|
| `screenshots/01-help.png` | Command list in the window |
| `screenshots/02-memory-guard.png` | The memory guard refusing to load the model, with exact commands still working |
| `screenshots/03-approval-dialog.png` | Approval dialog: exact payload, SHA-256, Cancel focused |
| `screenshots/04-approved.png` | Approved; nothing sent |
| `screenshots/05-real-model-answer.png` | A real local-model answer (here, a clarifying question: a known weakness) |
| `screenshots/06-cancel-requested.png`, `07-cancelled.png` | Cancel during a real model generation |
| `screenshots/08-memory.png` | Memory categories, provenance and expiry |
| `screenshots/09-audit-trail.png` | Audit trail, including a refused command |
| `screenshots/10-research-evidence.png` | Evidence ledger: verified quotation, rule-computed relation labelled unverified |
| `screenshots/11-startup-failure.png` | A damaged database reported with recovery advice |

**How they were made:**
- 01–07: `scripts/gui_demo.py`.
  - 01–04 were refreshed on 2026-11-30 after the release wording change.
  - 05–07 are the real-model validation record of 2026-11-30. They still show the earlier wording
    ("Sending is not implemented in Phase 1"), whose meaning is unchanged: Avite cannot send.
    Re-run `py scripts\gui_demo.py --demo-dir <empty folder> --ai` with about 2 GB free to refresh
    them.
- 08–11: `scripts/portfolio_shots.py`.
