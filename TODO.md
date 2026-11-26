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

## Milestone 3: Personal communication assistant (core done)

- [x] Contacts (relationship, tone, language, retention, notes)
- [x] Clipboard-based selected-message assistance (reply, explain, revise, 1-3 options)
- [x] Contact-scoped context; untrusted-message fencing; grounding checks and flags
- [x] Message drafts in the approval queue ('message.send'), edit supersedes, copy to clipboard
- [ ] Reply quality: qwen2.5-1.5b is often too weak (wrong perspective, drift); evaluate qwen3-4b
      if RAM allows, or a better small model, on a 30-message set reviewed by the PO
- [ ] Optional: AI-suggested contact notes after a conversation (stored unconfirmed, respects retain)
- [ ] Sending integration (only after a security review of the approval/executor path)

## Milestone 4: Independent research (designed, not started)

- [ ] PO decision: search provider (recommended: free-tier search API, manual browser fallback)
- [ ] fetch (single network module), extract, sources, evidence, compare, report
- [ ] ChatGPT handoff: prompt to clipboard + open chatgpt.com; import answer as unverified

## Milestone 5: Career and productivity (not started)

## Milestone 6: Desktop and Jarvis experience (requirements recorded 2026-11-26)

- [ ] Windows installer (PyInstaller + Inno Setup), Start Menu and optional desktop shortcut
- [ ] Double-click start; no Python commands; first-run model download with checksums
- [ ] Optional start with Windows (opt-in Startup shortcut)
- [ ] System tray: show/hide, exit, restart, background status, pending-approval notifications
- [ ] Global shortcut (default Ctrl+Space, configurable); "reply to selection" shortcut
- [ ] Push-to-talk STT and optional TTS (measure RAM/CPU first); optional wake word, off by default
- [ ] Microphone indicator, mute and privacy controls
- [ ] One core instance serving CLI, GUI, hotkey and voice through Assistant.handle (no duplicated logic)
