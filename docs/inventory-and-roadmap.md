# Avite: feature inventory and engineering roadmap

**Basis.** Historical baseline compiled from `263de24` on 2026-11-30. Since then, M2–M5 have
landed; this inventory now includes the employment discovery delivery. The
historical 693-test count is not a current suite result. Verification is stated per capability;
when this document and the code disagree, the code wins.

## Verification levels

| Level | Meaning |
|---|---|
| **U** | unit-tested |
| **I** | integration-tested (real SQLite, real worker processes with the scripted backend, local HTTP servers) |
| **E** | end-to-end on this machine, through the real CLI or window |
| **M** | with the real local model (qwen2.5-1.5b / MiniLM) |
| **H** | manually inspected by a human |
| **—** | not verified |

## 1. Inventory

### A. Fully implemented and verified

| Capability | Implementation | Evidence | Known limits |
|---|---|---|---|
| Deterministic command routing | `core/router.py`, `dispatcher.py`: text → Command → policy → handler → audit | U, I, E (82 router tests, integration suite) | English command syntax only |
| Default-deny permissions per origin | `security/policies.py`; unknown and malformed intents refused | U, I | — |
| Approval queue with SHA-256 binding | `security/approvals.py`: checked when shown, approved and executed; edits supersede; 24 h TTL for execution | U, I, E (window dialog) | Unkeyed hash (a local attacker with file access can forge) |
| Append-only audit log | `security/audit.py` + database triggers; private text kept out | U, I | Unbounded growth; no viewer beyond `audit [n]` |
| SQLite persistence and migrations | `memory/database.py`, v1→v11, additive migrations in transactions; validated local backups and recovery | U, I (migration from prior schemas; existing memory IDs/provenance/confirmation/expiry, drafts, approvals and audit records preserved; rollback tests) | Backups are unencrypted, same-device and unbounded; no export |
| App and website launcher | Built-ins plus validated `data/permissions.json` additions/removals; custom apps are local absolute existing `.exe` files; sites use safe `http(s)` URLs; user-added entries stay user-only for model-origin requests | U, I, E (bad config refuses startup; custom entry launch; model policy) | Common shells/interpreters are blocked; custom permissions require file editing and restart |
| Personal memory answers and updates | `memory/personal.py`; category-independent grounded answers from confirmed, unexpired records; exact-field correction proposals, confirmation and immutable history | U, I, E (CLI and GUI confirmation path) | Conservative field vocabulary; unsupported corrections ask instead of updating; no free-form synthesis |
| Semantic memory search | MiniLM worker, vector cache, keyword fallback | U, I, M (16/16 top-1 on paraphrases vs 2/16 keyword, 2026-11-26) | Small paraphrase set |
| Local model lifecycle | `model_manager.py`: worker per model, SHA-256 check, memory guard, cancel, crash recovery, idle unload | U, I, E, M (load + answer 32–36 s; cancel 1.4–1.8 s; peak 1,843 MiB) | First request ~30 s (model load) |
| Desktop window | `interface/gui.py`: core thread + Tk; Chat, Memory, Approvals, Research and Backups views; core approval dialog; Cancel; status bar | U, I, E, M (stall ≤ 79 ms; panel data and memory confirmation) | Research fetch is not cancellable; no progress for multi-step work |
| Command line | `interface/cli.py`: REPL / `-c`; startup errors reported | U, I, E | — |
| Setup and launch | `setup.cmd` + `install/installer.py`; consent-gated, verified downloads; shortcuts; repair | U, E (3 clean installs, rebuilt broken venv, re-runs byte-identical) | Python must be preinstalled; no .exe |
| Failure handling | DB damaged/locked/newer, missing packages, worker crash, unusable data folder | U, I, E (`docs/r3-reliability.md`, 10 scenarios) | — |
| Research: page ingestion | `hands/research/fetch.py` (only network module), robots, SSRF guard, caps; stdlib extractor | U, I (local servers), E (real pages, 2026-11-27) | No JS pages, no PDFs |
| Research: discovery | 7 key-free APIs, plan → approve → run → select; privacy screen; rate limits, daily caps | U, I (recorded responses), E (live run 2026-11-27) | No general web search; arXiv 429s on this network |
| Research: evidence ledger (quotations) | Segmenter with 100% coverage; exact, offset-verified quotes; STALE detection; numeric rule | U, I, E, M (quotes 347/347 verified on 58 real claims) | — |

### B. Implemented but incompletely verified or unreliable

| Capability | Evidence | Problem | Priority |
|---|---|---|---|
| **Plain-language interpretation (model path)** | M: 60-case eval (2026-11-26): 58/60 valid JSON, **45/60 correct action**, 43/60 exact; 0 invented addresses accepted. Not re-run since later prompt changes. | Everyday phrasings fail: saving ("keep in mind…", "don't forget…") and asking about memories ("what do you know about my work"), and queue questions ("anything pending?"). Each needs a ~30 s model load, and **with < ~2 GB free (common on this machine) nothing plain-language works**. `confidence` is recorded but never used. | **High** |
| Memory questions | M (R1 validation 2026-11-30): "what do I prefer for emails?" → a clarifying question, twice | Wording-dependent. And when it works, the answer is a **list**, not an answer. | **High** |
| Two-pass email drafting | U, I; M: 15–37 s per draft | Writing quality modest; "I'll be late" drifted into invented content (flagged) | Medium |
| Message help (reply / explain / revise) | U, I (fencing, scoping, grounding); M + H (manual review): apology good; recruiter replies written from the wrong side (all dropped safely); explain varies run to run | 1.5B writing quality is the limiting factor | Medium |
| Research: automatic relation (model) | M on 58 real claims: **false support 12/33, contradicted recall 1/25**; order-dependent | Shown as UNVERIFIED by design; structured extraction (P3) designed, not authorized; human gold annotations not yet made | Medium (blocked on human gold set) |
| Research: model-suggested plans | U (validated, labelled); no recorded real-model measurement | Value unmeasured | Low |
| Conversation context | U: last 4 turns, in memory only | Not measured with the real model; lost on restart (by design) | Low |
| **Employment discovery and manual application handoff** | Previous live smoke (2026-12-01): 29 listings (24 Jobicy, 5 Remotive), eligibility 0 eligible / 4 unclear / 25 ineligible, location 0 eligible / 5 unclear / 24 ineligible; current synthetic benchmark: 21 cases, 105/105 labeled dimensions correct; neither is a current live-source accuracy evaluation | Local profile/document inventory, conservative three-valued eligibility, explainable evaluations and history, provider Retry-After persistence, fingerprint-based stale-evaluation warnings, explicit source status checks where supported, document bytes and handoff revisions in SQLite backups, local-only TXT/Markdown/DOCX extraction, saved opportunities, manual review checklist, user-selected attachments and reported outcomes; employer form is not inspected and Avite does not upload documents or submit applications; matching remains heuristic and listings require employer-side verification; visual GUI inspection and a real-listing gold benchmark remain outstanding | High |

### C. Partially implemented

| Capability | What exists | What is missing |
|---|---|---|
| Memory lifecycle | Exact-duplicate refusal; "similar memory" notice; edit / move / confirm; temporary expiry | General natural-language correction coverage is intentionally limited to recognized fields; ambiguous updates need a typed clarification |
| Desktop experience | Chat, memory browser (confirm/forget), pending approvals (show/approve/reject), research source manager, backup/restore, history (Up/Down), Cancel and status bar | Long research steps cannot be cancelled; no progress for multi-step work |
| Deterministic automation | Launch allowlisted apps and sites; WhatsApp Desktop via protocol | User-editable entries are managed through `permissions.json`; no other local workflows |
| Data protection | Daily and pre-migration snapshots; explicit backup/list/restore; startup recovery preserves damaged files | U, I, E (`tests/test_backups.py`) | Same-device, unencrypted, indefinite retention; no export |

### D. Planned, not implemented

- **Sending** (email/WhatsApp): requires a separate security design; `consume_for_execution` is the
  only gate.
- **Research reports:** synthesis with citation enforcement, background tasks and history; ChatGPT
  clipboard handoff.
- **Desktop integration:** tray icon, global hotkey, notifications, start with Windows.
- **Voice:** push-to-talk STT, TTS, wake word; RAM must be measured first.
- **Packaged installer:** PyInstaller and Inno Setup (deferred in R2).

### E. Intentionally excluded

- DuckDuckGo or other search scraping.
- Paid or keyed APIs and cloud inference.
- Automatic message monitoring.
- Automatic memory creation from research.
- Running a headless browser together with the model.
- Qwen3-4B as the default on 8 GB.

### F. Experiments (not product capabilities)

- `evaluation/r3/**` and `scripts/r3_*.py`: evidence-classification studies, splitter audit,
  isolation probes, the P3 design and the gold-annotation tool. These inform decisions but are not
  user-facing features.

Since M1, everyday phrasings are first handled by the deterministic phrase layer (core/phrases.py; U, I, E: 35/60 eval cases, 0 wrong runnable commands; not yet re-measured with the real model).

## 2. Engineering backlog (prioritized)

| ID | Severity | Finding | Evidence |
|---|---|---|---|
| B1 | **High → addressed by M1 (awaiting PO review)** | Everyday requests depended entirely on a 1.8 GB model that often cannot load here. M1: 35/60 eval requests are now decided deterministically with 0 wrong runnable commands; the rest still need the model (re-measurement pending on memory) | `evaluation/m1/README.md` |
| B2 | **High** | Memory questions return a list, or a clarifying question, instead of an answer | R1 real-model validation |
| B3 | **High → addressed by M3** | Local verified backups and recovery are implemented; no off-device backup or export. | `tests/test_backups.py` |
| B4 | Medium | No contradiction or update handling in memory | `personal.py` (`SIMILAR_NOTICE` only) |
| B5 | Medium → partially addressed by M4 | Window previously lacked workflow views; research steps still cannot be cancelled and multi-step work has no progress | `gui.py`; `tests/test_gui.py` |
| B6 | Medium → addressed by M5 | App/site permissions were fixed in code | `config.py`; `tests/test_permissions_config.py` |
| B7 | Medium | Research relation quality (false support 12/33) | `evaluation/r3/post/` |
| B8 | Low | `confidence` unused in decisions | `assistant.py` |
| B9 | Low | Audit log grows without bound | No retention code |
| B10 | Low | No CI on GitHub; screenshots 05–07 show older wording; one public commit (`60e0060`) carries a personal email | Repository state |
| B11 | Decision | Licence not chosen; P3 not authorized; open research questions Q-R3-1..6 | PO |

No Critical finding: no authorization bypass, secret exposure in the current tree, or data-loss
path was found in this review. B3 is the closest: an *absence* of recovery, not an active loss.

## 3. Roadmap

Each milestone follows the cycle: investigate → plan → smallest complete change → verify → review →
report → PO review.

| # | Milestone | Addresses | Depends on | Measurable acceptance criteria |
|---|---|---|---|---|
| **M1** (implemented 2026-11-30, awaiting review) | **Reliable everyday intents without the model** | B1, B8 | — | Baseline and after-measurement on `scripts/nl_eval.json` (60 cases); deterministic coverage ≥ 20/60 with **0 wrong runnable commands**; those requests answer in < 100 ms without loading a model; real-model accuracy not lower than baseline (re-run when ≥ 2 GB free, or recorded as pending); same policy and confirmation rules as model proposals; no approval/reject path |
| **M2** (implemented 2026-11-30; awaiting review) | Memory answers and updates | B2, B4 | M1 (shared phrase layer) | Confirmed, unexpired memories answer paraphrases across categories with IDs/provenance; missing/conflicting data abstains; recognized exact-field corrections require confirmation and stale-target validation; history transaction and v1–v6 upgrades tested |
| **M3** (implemented 2026-11-30) | Local backup and restore | B3 | — | Verified SQLite snapshots before each migration and daily; manual backup/list; confirmed restore; CLI recovery from corrupt DB; old DB and sidecars preserved; no automatic deletion |
| M4 (baseline delivered; progress/cancel remain) | Desktop workflow views | B5 | M1–M3 (stable commands) | Shared-core memory, approval, research and backup views/actions; approvals still require the existing core confirmation; CLI parity; responsiveness ≤ 100 ms stalls. Research progress/cancellation remains open. |
| **M5 (implemented)** | User-editable allowlist | B6 | — | `permissions.json` overlays built-ins; local absolute existing `.exe` paths and safe `http(s)` URLs; invalid entries refused at startup; model-origin access to custom entries still needs user confirmation |
| M6 | Research evidence quality (P3) | B7 | Human gold set (PO) | Per the P3 design: extraction benchmark against human gold; false support measurably below 12/33 without losing quote verification |
| — | Repository hygiene (PO decisions) | B10, B11 | — | Licence chosen; CI (pytest on `windows-latest`); screenshots refreshed; email in `60e0060` resolved |

## 4. M1 (implemented; see `evaluation/m1/README.md` for the results). Original recommendation:

**Why first**
- **User value:** most of Avite's daily use is a few intents (remember, recall, queue, open). Today
  every paraphrase of them waits ~30 s for a model, or fails outright when free memory is below
  ~2 GB, which happens often on the target machine.
- **Cost:** a deterministic phrase layer costs no RAM, adds no dependency, and makes these requests
  instant and predictable. It also directly embodies the principle "execute deterministically".
- **Foundation:** M2 builds on it.

**Proposed approach** (for review; not started)
- **Investigate first:** re-run the 60-case eval for a current baseline (real model, only if the
  memory guard allows; otherwise recorded as pending). Measure which cases a deterministic layer
  could resolve.
- **A small `phrases` step before the interpreter.** It covers explicit, unambiguous phrasings only,
  such as:
  - "remember / keep in mind / don't forget (that) X";
  - "what do you know/remember about X";
  - "anything pending" / "what's waiting for approval";
  - "open/launch/start the X (please)".

  Each one is rewritten to the exact command.
- **Same rules as model proposals:** the rewritten command runs through the same policy. Writes
  (remember, forget, edit) show "Interpreted as: …" and need confirmation, exactly as a model
  proposal does. Anything not matched still goes to the model, unchanged.
- **Risks:**
  - over-matching, mitigated by anchored patterns, a negative test set and "0 wrong runnable
    commands" as a hard gate;
  - surprising the user, mitigated by always showing "Interpreted as".
- **Open decision for the PO:** should a deterministic rewrite of a *write* ("keep in mind that I'm
  vegetarian") run after confirmation, as model proposals do today (recommended for consistency),
  or directly, as if typed?
