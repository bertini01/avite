# TODO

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
- Make the app/site allowlist user-editable (JSON in the data directory)
- Desktop-app variants (e.g. WhatsApp Desktop) when installed

## Milestone 1: Core stabilization (done)

- [x] Baseline commit, regression suite
- [x] Safe draft editing (`edit`), supersede lifecycle
- [x] Approval expiry for execution (24 h)
- [x] Audit privacy for blocked input

## Milestone 2: Intelligence foundation (in progress)

- [x] Model manager (worker process lifecycle)
- [x] Structured outputs (Pydantic + grammar)
- [x] Natural-language command interpretation through the deterministic core
- [x] Short-term conversation context (last 4 turns, in memory)
- [x] Benchmark candidate models on the target machine (default: qwen2.5-1.5b; 8 GB RAM)
- [ ] Two-stage email drafting (interpret recipient/intent, then write body as free text):
      the 1.5B model rarely fills subject+body in one structured pass
- [ ] Semantic memory retrieval (MiniLM) and memory categories/provenance
- [ ] Persistent context engine (memory categories, expiry, provenance)

## Milestone 3: Personal communication assistant (not started)
## Milestone 4: Independent research (not started)
## Milestone 5: Career and productivity (not started)
## Milestone 6: Desktop and Jarvis experience (not started)
