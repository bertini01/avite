# TODO

Internal development backlog, kept as a record of how the project was built: milestone by
milestone, with the product owner's ("PO") reviews and decisions. Older section titles such as
"Phase 1" reflect the plan at the time they were written. For what Avite does today, see
[README.md](README.md); for the release history, see [CHANGELOG.md](CHANGELOG.md).

## Phase 1: Avite Core (complete, pending Product Owner acceptance)

- [x] Project foundation, configuration, logging
- [x] CLI (interactive + one-shot)
- [x] Deterministic router
- [x] SQLite persistence + migrations
- [x] Personal memory
- [x] Windows app launcher (allowlist)
- [x] Website launcher (http/https)
- [x] Local email drafts
- [x] Approval queue + integrity verification
- [x] Audit logging
- [x] Unit and integration tests
- [ ] Product Owner acceptance on the target machine

## Candidate follow-ups (unscheduled)

- [x] `edit` command (Milestone 1)
- [x] Local database snapshots before migrations and daily; confirmed restore and corrupt-startup recovery
- [x] User-editable app/site allowlist (`permissions.json` in the data directory)
- Desktop-app variants (e.g. WhatsApp Desktop) when installed

## Milestone 1: Core stabilization (done)

- [x] Baseline commit, regression suite
- [x] Safe draft editing (`edit`), supersede lifecycle
- [x] Approval expiry for execution (24 h)
- [x] Audit privacy for blocked input

## Milestone 2: Intelligence foundation (done)

- [x] Model manager (worker process lifecycle, cancel during load, handle release)
- [x] Structured outputs (Pydantic + grammar)
- [x] Natural-language command interpretation through the deterministic core
- [x] Short-term conversation context (last 4 turns, in memory)
- [x] Benchmark on the target machine (8 GB RAM; default qwen2.5-1.5b; 60-case eval)
- [x] Two-pass email drafting
- [x] Memory categories, provenance, confirmation, expiry, edit/move
- [x] Semantic memory (MiniLM-L6 GGUF, on demand, keyword fallback)
- [x] PO decisions: explicit opens run, WhatsApp desktop preferred, visible memory override

## M2: Memory answers and updates (implemented 2026-11-30; awaiting PO review)

- [x] Grounded answers from confirmed, unexpired memories across categories, with IDs and provenance
- [x] Conservative correction detection; exact-field candidates only, explicit confirmation, stale-target check
- [x] Transactional, append-only memory revision history; v1–v6 migrations tested
- [x] CLI and desktop core-flow verification; factual/retrieval and update-target cases covered

## Milestone 3: Personal communication assistant (core done)

- [x] Contacts (relationship, tone, language, retention, notes)
- [x] Clipboard-based selected-message assistance (reply, explain, revise, 1-3 options)
- [x] Contact-scoped context; untrusted-message fencing; grounding checks and flags
- [x] Message drafts in the approval queue ('message.send'), edit supersedes, copy to clipboard
- [ ] Reply quality: qwen2.5-1.5b is often too weak (wrong perspective, drift); evaluate qwen3-4b
      if RAM allows, or a better small model, on a 30-message set reviewed by the PO
- [ ] Optional: AI-suggested contact notes after a conversation (stored unconfirmed, respects retain)
- [ ] Sending integration (only after a security review of the approval/executor path)

## Milestone 4: Independent research (zero-cost design agreed 2026-11-27; not implemented)

Zero-cost policy: no paid APIs, no API keys (including free tiers), no subscriptions or cloud
inference. See docs/design-notes.md "Zero-cost policy" and "Research engine".

- [x] PO decision: NO DuckDuckGo scraping (no official API, conflicting robots, CAPTCHAs)
- [x] R1 source ingestion (2026-11-27): `research add|paste|sources|show|refresh|forget`, stdlib fetch
      (robots, crawl-delay, caps, timeouts, private-address refusal, redirect re-checks), built-in
      extractor (Trafilatura evaluated and rejected), truststore for TLS, schema v4, network isolated to fetch.py
- [x] R2 discovery (2026-11-27): rule-based source selection, plans with exact queries and privacy
      screening, approval before any request, 7 keyless providers within verified limits, dedup,
      select -> R1 fetch with discovery metadata (schema v5)
- [x] PO: Wikipedia contact stays off; OpenAlex kept (verified no charges) with a persistent daily cap
- [x] R3 evidence (2026-11-28): verified quotations, ledger, deterministic checks and numeric rule, comparison,
      source facts; OpenAlex persistent daily ledger
- [x] R3 validation on real sources (2026-11-28): 58 claims, 26 pages, two AI annotators (evaluation/r3/)
- [ ] PO: review the 41 queued cases (evaluation/r3/review_queue.json), starting with the 5 disagreements
- [x] R3 post-validation investigation (2026-11-28, evaluation/r3/post/): P2 applied (reference lists are not
      evidence), repeatability and memory measured, structured extraction designed (not built)
- [x] PO (2026-11-28): R3 is an evidence finder, not a fact checker; automatic verdicts are shown as unverified
- [x] C50 order experiment: verdicts depend on the worker's previous calls (evaluation/r3/post/c50-order/); no production change
- [x] P3 investigation (evaluation/r3/post/p3/): schema, 15 examples, abstention rules, cost estimate, test strategy
- [x] PO decisions on P3 (2026-11-28) applied to the design: evaluation/r3/post/p3/README.md (revision 2)
- [ ] PO: review human labels in evaluation/r3/human_review/ (group 1: C03, C07, C14, C31, C21)
- [x] PO decided Q1-Q11 (2026-11-29); P3 design revision 3; isolation decided: cut-back (prefix) with self-check
- [x] Passage splitter fixed (2026-11-29): 100% of source text classified, 15 labelled passages recovered
      (evaluation/r3/post/splitter/README.md)
- [ ] PO: review the splitter fix and the 15 blank gold templates (evaluation/r3/post/p3/benchmark/)
- [ ] Human annotation of the gold templates, PO approval per record; P3 still not authorised
- [ ] PO: Q-R3-1..6 (facts per call / max_tokens, 300-token ceiling on today's classifier, alias entries,
      annotator, section-scan markers, residual splitter merges); P1 not applied (must not ship alone)
- [ ] R3 weakness: false support 12/33 and contradicted recall 1/25 on real sources after P2 (qwen2.5-1.5b
      "supports" bias); verdicts not repeatable across call order (evaluation/r3/post/README.md section 4)
- [ ] R4 report + background task + ChatGPT clipboard handoff (optional; import as unverified)
- [ ] R5 (optional) Playwright for JavaScript-only pages, opt-in, measured first

## Milestone 5: Career and productivity (not started)

## Milestone 6: Desktop and Jarvis experience (requirements recorded 2026-11-26)

- [x] R1 desktop window (2026-11-29): `pythonw app.py --gui [--ai]` over the unchanged core (docs/r1-desktop-window.md)
- [x] R1 real-model validation (2026-11-30): load and answer in 32–36 s, UI stall at most 79 ms, Cancel stopped
      generation in 1.4–1.8 s, approvals unchanged (docs/r1-desktop-window.md)
- [x] M2 deterministic memory-answer path fixes wording-dependent clarifications without loading Qwen
- [x] R2 setup and launch (2026-11-29): setup.cmd, Start Menu shortcuts, consent-gated verified model download
      (docs/r2-setup.md); PyInstaller/Inno Setup deferred
- [x] R3 reliability pass (2026-11-30): 10 scenarios, 6 defect groups fixed (docs/r3-reliability.md); awaiting PO review
- [x] R4 portfolio presentation and release preparation (2026-11-30): README, ARCHITECTURE, SECURITY,
      docs/portfolio.md, screenshots; awaiting PO review

- [ ] Windows installer (PyInstaller + Inno Setup), Start Menu and optional desktop shortcut
- [ ] Double-click start; no Python commands; first-run model download with checksums
- [ ] Optional start with Windows (opt-in Startup shortcut)
- [ ] System tray: show/hide, exit, restart, background status, pending-approval notifications
- [ ] Global shortcut (default Ctrl+Space, configurable); "reply to selection" shortcut
- [ ] Push-to-talk STT and optional TTS (measure RAM/CPU first); optional wake word, off by default
- [ ] Microphone indicator, mute and privacy controls
- [ ] One core instance serving CLI, GUI, hotkey and voice through Assistant.handle (no duplicated logic)
