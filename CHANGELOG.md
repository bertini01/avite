# Changelog

## M5: user-manageable app and site permissions

- Added optional `data/permissions.json` overlays for custom applications/sites and for
  disabling built-ins. Custom app paths must be existing local absolute `.exe` files; common shells and
  script interpreters are refused. Site entries use the existing safe URL validator.
- Invalid, ambiguous or unreadable permission files fail startup with a user-facing error; Avite
  never silently broadens permissions by falling back to defaults.
- Custom app/site entries are user-only for model-origin requests; model proposals require the
  existing explicit confirmation path. Default model permissions remain unchanged.
- Tests cover config validation, custom launch/open through fakes, model policy boundaries and
  clear CLI startup failure.

## M4: desktop workflow views (baseline delivered)

- Added Chat, Memory, Approvals, Research and Backups tabs to the existing Tk window.
- Reused the existing core commands for panel data and actions: memory confirmation/forgetting,
  approval decisions, research source management, and verified backup/restore. Approval and restore
  still use the existing core confirmation prompts; rejecting a request and forgetting a memory
  also require an explicit GUI confirmation.
- Research fetching and backup actions remain user-initiated. Retrieved page content remains data,
  not instructions.
- Targeted tests cover panel data through the core runner, Tk memory listing/confirmation, and the
  existing approval and restore dialogs. Research progress and cancellation remain unimplemented.

## M3: local database backup and restore (2026-11-30)

- Added verified SQLite online snapshots: daily, before every migration, and on user request.
- Added `backup`, `backups`, and confirmed `restore <ID>` commands shared by CLI and desktop.
  Restore validates and migrates a candidate before replacement, preserves the current database,
  records the restore in audit history, and closes Avite to reload state.
- Added startup recovery with `--restore-backup <ID>` for damaged databases; the old database and
  SQLite sidecars are preserved before replacement.
- Backups remain local and unencrypted. They are retained indefinitely rather than rotated, because
  silently deleting older user data is not allowed.
- Tests cover migration snapshots, failed-backup migration refusal, corrupt backup rejection,
  cancelled restore, model-origin refusal, old-schema restore, and CLI/GUI workflows.

## M2: grounded memory answers and safe corrections (2026-11-30)

- Memory questions now answer from confirmed, unexpired records across categories, include record
  IDs and provenance, and abstain for missing or conflicting information. Retrieval is deterministic
  with keyword fallback; MiniLM remains ranking-only and Qwen is not needed for these questions.
- Explicit recognized corrections identify candidates by a known field, not embedding similarity.
  One exact candidate is shown with its old and proposed text and requires confirmation; duplicate,
  additional, unrelated, ambiguous and incomplete inputs do not overwrite records.
- Schema v7 adds transactionally written, append-only memory revision snapshots and stale-target
  revalidation. Migration coverage verifies preservation from each supported schema v1–v6.
- Tests cover answer support/relevance/provenance, update classification and target accuracy,
  refusal/cancellation, rollback, persistence, CLI, GUI and policy boundaries.
- Focused hand-labeled acceptance cases: memory answers returned the expected records or abstained
  in 10/10 query scenarios; both explicit target-selection cases updated the intended record;
  ambiguous targets abstained in 2/2 scenarios; and 3/3 additional or unrelated facts were preserved
  rather than treated as contradictions. These small regression cases are not population-level
  accuracy estimates.

## M1: reliable everyday requests without the model (2026-11-30)

- New `avite/core/phrases.py`: deterministic recognition of explicit everyday phrasings, such as
  "keep in mind that…", "what do I prefer for emails?", "anything pending?", "could you open the
  calculator", "delete memory number 3". It runs before the local model, with or without `--ai`,
  and also when the memory guard refuses the model.
- **Rules:**
  - reads run directly;
  - writes (remember, forget, edit) and non-catalog web addresses show "Interpreted as: …" and
    need confirmation (PO decision);
  - unclear requests (a memory or draft without a number, "hmm") get a question;
  - things Avite cannot do (send, pay, shut down, delete files, post, book) get an honest refusal;
  - it never produces approve, reject or exit;
  - unrecognized text goes to the model path, whose code is unchanged.
- **Behaviour change:** the router used to save "keep in mind that…", "note down…", "save this:…"
  and "please remember…" immediately; these now ask first.
- **Measured** (`evaluation/m1/`):
  - 35/60 benchmark requests decided without the model (26 excluding refusal rules), 33 correct,
    **0 wrong runnable commands**;
  - recognition ≤ 0.72 ms; end-to-end handling ≤ 20 ms.
- **Pending:** the real-model accuracy re-measurement. The memory guard blocked it (free memory
  1.0–1.2 GB); the model-path code is unchanged.
- 87 new tests in `tests/test_phrases.py` (held-out paraphrases, negatives, adversarial inputs,
  integration). 780 tests pass.

## Publication (2026-11-30)

- First public release of the repository on GitHub.
- The local history was rewritten once before publication. Personal-sounding sample data and the
  author email were replaced, and code behaviour did not change. Commit IDs changed, and older notes
  cite the old ones: see [docs/commit-id-map.md](docs/commit-id-map.md).

## Release polish (2026-11-30)

- **Fictional demo identities.** Personal-sounding sample names and the owner's first name in sample messages
  were replaced with Sam, Jordan and Robin. This covers the interpreter's example prompt, the
  tests, `scripts/try_communication.py` and `scripts/benchmark_models.py`. The emotional
  relationship sample conversation became a neutral work one. Logic is unchanged; the
  relationship alias table, such as "girlfriend" → partner, is product behaviour and stays.
- **Product text.** Two strings no longer mention "Phase 1": the help footer ("Approving a draft
  records your decision only. Avite cannot send email or any other message.") and the approval
  result ("… Avite cannot send email or messages: nothing was sent."). Approval behaviour is
  unchanged.
- **Screenshots.** 01–04 regenerated. 05–07 remain the dated real-model validation record.

## R4: portfolio presentation and release preparation (2026-11-30)

Documentation only; no product behaviour changed.
- New README: purpose, principles, capabilities, requirements, setup, model consent and
  verification, an example session, boundaries and limitations.
- New `ARCHITECTURE.md`: Mermaid overview, deterministic vs AI components, external boundaries,
  process and threading model.
- The previous detailed `ARCHITECTURE.md` is now `docs/design-notes.md`. Statuses were corrected:
  - the ChatGPT handoff, the research report phase and the research opt-in setting are marked "not
    implemented";
  - the desktop window and setup are marked done.
- New `SECURITY.md`: implemented protections with their tests, and known gaps.
- New `docs/portfolio.md`: product overview, a five-minute demo, engineering decisions,
  limitations and future work.
- Four new screenshots of the real window on demo data, made by `scripts/portfolio_shots.py`:
  memory, audit trail, research evidence, startup failure.
- Cleanup:
  - removed `model.ipynb`, a stray environment-check notebook;
  - fixed outdated setup instructions in `DEVELOPMENT.md`, the test timing in `TESTING.md`, and
    the `pyproject.toml` metadata (Python ≥3.12, description);
  - example contact names in the docs changed to neutral ones.

## R3: reliability pass (2026-11-30)

- 10 failure scenarios reproduced on isolated data and an isolated copy (`docs/r3-reliability.md`).
- Fixed:
  - a damaged, locked or un-upgradable database now gives a clear message instead of a traceback,
    and is never modified;
  - startup failures are visible: a native error dialog for the window under `pythonw`, and the
    command line's own console waits for Enter;
  - a missing package no longer stops the command line, and the advice is now "run setup.cmd";
  - the `model` status shows why a model is unavailable (missing, wrong size, bad checksum, memory
    guard);
  - setup rebuilds a `.venv` whose Python was removed;
  - pip's network timeout raised to 60 s.
- Verified unchanged: memory guard, consent-gated downloads, approvals (worker crashes never
  approve or execute), and the transactional migrations, including a hard kill mid-migration.
- 32 new tests (693 in total).

## R2: setup and launch (2026-11-29)

- `setup.cmd` and `install/installer.py` (standard library only; outside the `avite` package, so the assistant runtime keeps its single network module):
  - Python 3.12/3.13 check;
  - `.venv` with `requirements.txt`, fully pinned and wheels only; llama-cpp-python by release URL
    with SHA-256;
  - model check (size and SHA-256) and download only after a typed `yes`, resumable, verified before
    use; an invalid file is kept as a backup;
  - Start Menu shortcuts with no administrator rights;
  - smoke test and clear recovery messages (`setup.log`).
- `start-avite.cmd` launches the window directly. Missing or invalid model messages now point to
  `setup.cmd`.
- 25 tests, plus a real clean-folder installation. Packaging with PyInstaller and Inno Setup is
  deferred: `docs/r2-setup.md`.

## R1: desktop window (2026-11-29)

- `pythonw app.py --gui [--ai]`: a Tkinter window (standard library; no new package) over the
  unchanged core.
- **One core thread** owns the app and runs every command through the CLI's own `handle`. Tk stays
  on the main thread, and the two talk through queues.
- **Confirmations** use the core's existing `confirm` hook:
  - a modal dialog shows the exact rendered request;
  - only the Confirm button approves;
  - fingerprint, expiry, audit and permission checks are unchanged.
- **Cancel** stops only local-model steps. It is reported as "requested"; the actual result is
  shown.
- **Errors** are shown in the window: startup failures, missing AI packages (falls back to exact
  commands), low memory (the existing safeguard's message).
- **CLI unchanged.** 13 tests. `scripts/gui_demo.py` drives the real window and captures
  window-only screenshots (`PrintWindow`).

## Passage splitter fix (2026-11-29)

- `segments()`, `source_coverage()` and a rewritten `passages()` in
  `avite/hands/research/evidence.py`:
  - a sentence ends only at `.`, `!` or `?` followed by whitespace, so decimal points, URLs,
    abbreviations, initials and list numbers no longer split;
  - punctuation-free lines are kept;
  - infobox labels are joined with their values, and hard-wrapped prose is joined;
  - list items and paragraphs stay separate;
  - headings and markup are classified, not dropped.
  - Exact offsets. Evidence judgement, ranking and P2 are unchanged.
- **Measured on the 26-source snapshot:**
  - silently lost text 9.08% → 0 (100% classified);
  - decimal splits 559 → 0;
  - all 15 invisible or partly covered labelled passages recovered;
  - 0 offset failures in 23,485 checks.
- **Retrieval, same ranking:**
  - labelled contradictions retrieved 29/39 → 32/39 (A);
  - candidates 360 → 367;
  - one loss, C51, explained in the report.
- **Rules-only statuses:** 58/58 unchanged.
- 11 tests; report in `evaluation/r3/post/splitter/README.md`.

## P3 design revision 3 and the gold benchmark templates (2026-11-29, design only)

- `evaluation/r3/post/p3/README.md` revision 3 applies the PO's eleven decisions:
  - characterization is not a correction; context for extraction only;
  - unknown precision for round numbers; maintained aliases;
  - compatible cumulative totals with a revision guard;
  - a bounded section scan;
  - cut-back isolation with a self-check and reset fallback;
  - human gold; list and attribution fields.
- Schema v3 is in `schema.json`; its output size was measured with the tokenizer.
- `evaluation/r3/post/p3/benchmark/`: 15 examples (17 passages) as **blank** human gold templates,
  a passage view, a proposed alias table, `scripts/r3_gold_templates.py` and
  `scripts/r3_gold_check.py`. No gold is filled in. P3 is not implemented.

## P3 design revision 2 after the PO decisions (2026-11-28, design only)

- `evaluation/r3/post/p3/`, design revision 2:
  - **values as precision-based intervals:** no universal tolerance; abstain when the difference is
    not established;
  - **page-title subject** only for single-subject titles, with the origin recorded;
  - **reported beliefs** are context; explicit corrections are separate facts;
  - **passage context** stored apart, with its own offsets;
  - **claim-blind extraction and span binding**, added after the probe.
  - 22 examples, verified against the sources by `scripts/r3_p3_examples_check.py`, with 0
    mismatches.
- **Measured, state isolation** (`scripts/r3_state_isolation.py`):
  - `prefix` and `reset` are order-independent (14/14); `reuse` is not (12/14).
  - `save_state` is unsafe on 8 GB: 2.2 GB peak, 145 MB available, stopped by the watchdog.
  - The invalid C48 output comes from an unbounded `reason`: it completes at 225 tokens with the
    same verdict.
- **Measured, passage context** (`scripts/r3_context_probe.py`, `scripts/r3_extraction_probe.py`):
  - no net retrieval gain (67/87 → 65–67);
  - context supplies missing periods for extraction;
  - the 1.5B model copied claim text in 34 of 37 rejected spans, and one cross-clause misbinding
    occurred.
- **Measured, segmentation:**
  - 9.0% of the source text is in no passage; 6 of 178 labelled passages are invisible;
  - 3 of the 10 earlier "retrieval misses" are segmentation failures.
- No product code changed.

## Human-reviewed label set (2026-11-28)

- `evaluation/r3/human_review/`: a separate, empty human label set in the PO's review order
  (C03, C07, C14, C31, C21; then C02, C22, C46; then the other 33 queued cases).
- The AI annotators' labels are unchanged. `scripts/r3_compare.py` ignores entries that have not
  been reviewed.

## P3 investigation: structured evidence extraction (2026-11-28, design only)

- `evaluation/r3/post/p3/`:
  - concrete schemas: fact record, claim record, and the fields Python parses;
  - 15 difficult examples (14 from R3 sources, verified verbatim; 1 constructed), each with its
    expected extraction, comparison and result;
  - 12 explicit abstention conditions;
  - a CPU/RAM estimate from measured rates: about 0.7–1.1× today's model time per claim, the same
    1.8 GB worker;
  - a testing strategy that separates extraction accuracy from comparison accuracy.
- Not implemented.

## Research output: automatic verdicts marked unverified (2026-11-28)

- PO decision after the R3 post-validation: R3 is an evidence finder, not a fact checker.
- `research evidence` now labels the status "UNVERIFIED automatic suggestion, not a fact check",
  with one line explaining why, until the user has confirmed or rejected every item. Each model or
  rule relation is labelled "unverified". `research extract` says the same.
- Display only: evidence, quotations, provenance, stored classifications, audit and approval
  behaviour are unchanged. The rules-only evaluation gives identical results on all 58 cases.
  1 test.

## R3 C50 order experiment (2026-11-28)

- `scripts/r3_c50_order.py`: exact classifier call lists (MiniLM only), then a replay through the
  production worker path (one Qwen worker only, with a memory watchdog), recording prompts,
  settings, raw outputs, execution order and memory.
- Measured (`evaluation/r3/post/c50-order/`):
  - with identical prompts, C50's verdict depends on the case processed before it in the same
    worker: after C48, contradicts (reproduced twice); after C49 or in a fresh worker, supports;
  - a fresh worker for every call removes the dependence;
  - no production behaviour was changed.

## R3 post-validation investigation (2026-11-28)

- `evaluation/r3/post/`: P2 before/after on the 58 real cases (3 label sets) and the 16 synthetic
  cases; failure breakdown after P2; C50 repeatability diagnosis; memory and runtime; structured
  extraction design (not implemented). New results in `evaluation/r3/post/results/`. The committed
  R3 results, labels and review queue are unchanged.
- `scripts/r3_compare.py` (before/after with exact P2 attribution) and
  `scripts/r3_repeatability.py` (in-process copy of the classifier call: reuse vs reset, value
  margins).
- Measured, model mode on the same engine runs: false support 14/33 → 12/33; accuracy 12/58 →
  12/58. The changes are C55, C57 and C26 (false support removed), C28 (a labelled regression
  whose only support was a cited headline), and C50 (run-to-run variation, not P2).

## R3 fix P2: reference lists are not evidence (2026-11-28)

- `evidence_passages()` / `reference_spans()` in `avite/hands/research/evidence.py`. The extractor
  no longer ranks or judges passages inside a reference section, or single "↑" citation entries that
  carry citation metadata. Offsets and quote verification are unchanged.
- Why: a bibliography entry describes another document, and its dates are publication or access
  dates. These lines passed ranking and the scope and year checks, and were judged "supports"
  (C55, C57).
- 8 tests. Measured effect and audit: `evaluation/r3/post/README.md`.

## R3 validation on real sources (2026-11-28)

- `evaluation/r3/`: 58 claims over 26 real pages (added with R1), labelled by two independent AI
  annotators (agreement 53/58, kappa 0.87). Both annotators' labels kept; 41 cases queued for PO
  review. Not human-validated.
- `scripts/r3_validation.py` (runner, per-case saving, re-scoring), `scripts/r3_analysis.py`
  (failure causes), `scripts/r3_counterfactual.py` (replays stored model judgements under variant
  checks).
- Measured, model mode: accuracy 11/58, false support 15/33, contradicted recall 1/25; quotations
  and provenance 347/347. Cross-source through R2: 2/3.
- No engine changes. Corrections P1-P4 proposed with measured or stated effects.

## Research R3 (2026-11-28): evidence extraction and comparison

- `research claim|claims|extract|evidence|mark|reject`. Works on stored sources only; user-only.
- Quotations are stored only as original text at verified offsets and re-verified on display (STALE
  if the source changed). A model quote that is not in the text is rejected.
- Model judgements are provisional and can only be downgraded by deterministic checks (scope, year,
  majority, negation, trend). Explicit figure comparisons are decided by code.
- Comparison counts independent source groups (syndicated or identical text once), flags differing
  figures with dates, different years and competing definitions. No numeric confidence. Source facts
  are kept separate.
- OpenAlex: verified that keyless use cannot be charged; persistent daily ledger (schema v6).
- Measured: 13/16 agreement, 0 overclaims on a varied set; a live WHO check moved from wrongly
  "supported" to correctly "contradicted".

## Research R2 (2026-11-27): intelligent source discovery

- `research plan|run|results|select|query|drop|providers|cancel`. The plan shows the exact
  outgoing queries, and nothing is sent before the user types `yes`. User-only.
- Providers (keyless, limits verified from official docs): Wikipedia, arXiv, OpenAlex, Crossref,
  Hacker News, Stack Exchange, GitHub. No DuckDuckGo.
- Rule-based source selection; per-provider query shaping; optional validated model sub-questions.
- Privacy: emails, phone numbers and links removed from outgoing queries; contact names flagged.
- `Fetcher.fetch_api`: an approved-host allowlist, https only, no redirects, JSON/XML, capped gzip,
  rate-limit handling. Still the only network module.
- Cross-provider deduplication; metadata never invented; provider date and its kind kept apart
  from retrieval time.
- Schema v5: research_discovery. Opt-in `AVITE_RESEARCH_CONTACT`. No new dependencies.

## Research R1 (2026-11-27): add sources by URL

- `research add <url>`, `research paste` (confirmation), `research sources|show|refresh|forget`.
- `hands/research/fetch.py`, the only network module, built on the standard library:
  - robots.txt and Crawl-delay honoured; a site asking for over 60 s is declined;
  - private and local addresses refused on every hop; redirects re-validated;
  - 2 MB cap, 10 s timeout, 30 s deadline; HTML and text only; no cookies or auth.
- Built-in extractor (stdlib). Trafilatura evaluated on 11 real pages and rejected (+76 MB RAM, 8x slower).
- New dependency: truststore 0.10.5 (HTTPS verified by Windows; fixes GitHub's chain).
- Schema v4: research_sources, research_documents. Canonical-URL identity, no duplicates.
- Fixes found by real pages: case-sensitive headers, unclosed-tag navigation swallowing pages,
  crawl delay counted as timeout, crawl delay capped instead of honoured.
- Network isolation test strengthened (prefixes, from-imports, import_module) plus a runtime socket test.

## Documentation (2026-11-27): zero-cost research direction

- Removed the only paid/API-key assumption (the "free-tier search API with a key" recommendation)
  from the architecture and roadmap.
- Research engine redesigned for zero cost: key-free official APIs, best-effort DuckDuckGo,
  manual browser fallback, stdlib fetching, Trafilatura extraction, MiniLM ranking,
  exact-quote evidence, plan approval before queries leave the PC. Phased plan R1-R5.
- No code, dependency or database changes.

## 0.2.0 (unreleased): Milestone 1, core stabilization

- `edit <id> to|subject|body <value>`: safe draft editing. The old request becomes `superseded`,
  a linked new pending request is created atomically, and editing an approved request revokes
  the approval.
- Approvals expire for execution 24 h after the decision (`expired` status).
- Schema v2 migration (table rebuild; AUTOINCREMENT counter preserved).
- Privacy: blocked commands are audited by first word and length only, not their text.

## Milestone 3 (core): personal communication assistant

- Contacts with relationship, tone, language, retain-context switch and scoped notes.
- Clipboard-based selected-message help: reply (1-3 options), explain, revise; `use` queues a
  WhatsApp draft (`message.send`) for approval; `copy` puts a suggestion on the clipboard.
- Pasted messages are fenced as untrusted content and are never stored or audited. Replies with
  invented numbers or placeholders are dropped; unmentioned history and commitments are flagged.
- No sending integration (approval records the decision only).

## Milestone 2 (done): intelligence foundation

- PO decisions: explicit opens run immediately (model may open allowlisted apps and catalog
  sites); WhatsApp Desktop preferred; visible warning in memory-override mode.
- Categorised memory with provenance (user-stated vs AI-suggested/inferred), confirm/edit/move,
  24 h temporary memories; semantic search with MiniLM-L6 (keyword fallback).
- Two-pass email drafting with grounding, coverage and novelty checks.
- 60-case evaluation set. Fixes: lost cancel during model load, zombie worker handle,
  name placeholders, runaway generation, approval words never interpreted.

- Optional local AI (`--ai`, `--model`): llama.cpp (llama-cpp-python 0.3.38, CPU), Pydantic 2.14.
- Model manager: dedicated worker process, on-demand load, reuse, idle unload, memory guard,
  SHA-256 file verification, cancellation, timeouts, stuck-worker kill, crash recovery.
- Natural-language interpretation with grammar-constrained JSON, validation, grounding checks
  and deterministic re-parsing; confirmation before user-only actions.
- `model` / `model unload` commands; model benchmark script and evaluation set.
- Real-model hardening from benchmarks:
  - grammar schema without length limits (avoids a llama.cpp crash);
  - details before `confidence`;
  - cache-friendly prompt;
  - deterministic hints for addresses and numbers;
  - refusal of invented words in memories and edits;
  - specific clarifying questions when details are missing;
  - approve/reject never interpreted.
- `AVITE_MODEL_MEMORY_CHECK=warn` to load despite low free RAM.

## 0.1.0 (2026-11-26): Phase 1, Avite Core

- Interactive CLI and one-shot `-c` mode.
- Deterministic command router.
- SQLite storage with versioned migrations.
- Personal memory: remember, list, search, forget.
- Allowlisted Windows app launcher (Notepad, Calculator, File Explorer).
- Website opener (http/https only) with named sites (YouTube, WhatsApp Web, Gmail, Google).
- Local email drafts with an approval queue: approve (explicit `yes`), reject, show, history.
- Approval integrity: SHA-256 payload binding; invalidation on any change; user-only approval; single-use execution gate.
- Origin-aware, default-deny policy engine.
- Append-only audit log; diagnostic log file.
- 194 automated tests; benchmark script.
