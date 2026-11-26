# Changelog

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
