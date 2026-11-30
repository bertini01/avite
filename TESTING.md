# Testing

```powershell
.venv\Scripts\python -m pytest          # full suite: 780 tests, about 2-3 minutes
.venv\Scripts\python -m pytest -k approv  # subset
```

Tests never launch real apps or open a browser: `tests/conftest.py` injects a fake
spawner, URL opener and confirmation prompt, plus a fake `%SystemRoot%` holding dummy
executables. Each test gets its own temporary data directory.

| File | Covers |
|---|---|
| `test_router.py` | classification of every command; malformed input; draft parsing |
| `test_validation.py` | email, URL and text validation, including hostile inputs |
| `test_database.py` | migrations, version guard, transaction rollback, append-only audit, schema constraints |
| `test_hands.py` | allowlisted launch by absolute path; injection attempts never spawn; unsafe URLs never reach the browser; error paths |
| `test_approvals.py` | state machine; hash binding; modified, deleted or tampered drafts invalidate; non-user origins cannot approve; single-use execution gate |
| `test_integration.py` | end-to-end text flows, model-origin restrictions, blocked/unknown commands audited, defect reporting, persistence across restart |
| `test_lifecycle_m1.py` | draft editing (supersede, revoke approval, atomicity, tamper detection), approval expiry, v1->v2 schema migration |
| `test_model_manager.py` | real worker processes with a fake backend: on-demand load and reuse, unload terminates the process, idle unload, memory guard, corrupt/missing file, load failure/timeout, crash recovery, cancel, timeout, killing a stuck worker, no concurrent loads |
| `test_intelligence.py` | invalid model output rejected; grounding (no invented addresses/URLs/ids); round-trip through the router; exact commands bypass the model; user-only actions need confirmation; model drafts land in the queue; model cannot approve; failures degrade gracefully; no user text in the audit log |
| `test_research.py` | R1 against a local HTTP server: robots allow/deny/401/403/404/5xx, Avite-specific rules, redirects (relative, lower-case headers, into disallowed paths, to file:/javascript:/credentials, loops), size caps (declared and streamed), content types, HTTP errors, timeouts, unreachable, private and CGNAT addresses, DNS failure, charsets and malformed bytes, crawl delay; extraction (boilerplate, unclosed tags, malformed HTML, caps); canonical identity and duplicates; failure recording and refresh; model and natural-language cannot fetch; hostile page text never executed, remembered or audited; paste confirmation; v3->v4 migration; runtime network isolation |
| `test_discovery.py` | R2: rule-based selection per topic, keyword and per-provider query shaping, privacy screening (emails, phones, links removed; contacts flagged), model suggestions validated and labelled, recorded responses from all 7 providers parsed without inventing metadata, XML entity safety, cross-provider deduplication, failures and retries, 429 and Retry-After, GitHub reset, Stack Exchange backoff, session quotas, single-task lock, fetch_api guards (host allowlist, https, no redirects, JSON/XML only, gzip bomb), opt-in contact header, approval and decline, revise and cancel, model and natural language blocked, select via R1 with discovery metadata, audit privacy, v4->v5 migration |
| `test_installer.py` | Setup (R2): Python version check (3.12 and 3.13 only, 64-bit, Windows); requirements fully pinned, with the llama-cpp hash; the installer imports only the standard library; model statuses (missing, wrong size, bad checksum, ok); no download without a typed `yes` (no, empty, "y", EOF; check and skip modes), with a local HTTP server counting requests; verified download placed; a corrupted download discarded; an invalid existing file kept as a backup; resume with Range; an unreachable source gives recovery advice; Start Menu shortcuts read back through WScript.Shell (pythonw target, `--gui --ai`, working folder); shortcut, pip and venv failures explain recovery; an existing venv is reused; stage 2 leaves user data byte-identical; the missing-model message points to setup.cmd; setup.cmd checks Python without `runas`. |
| `test_phrases.py` | Deterministic phrase layer (M1): 23 held-out paraphrases (not from the benchmark) become the exact commands; clarifications and honest refusals; 23 negatives fall through to the model unchanged (general knowledge, reminders, Unicode lookalikes, command chaining, typed `open cmd`, long or multi-line input); approval language is never recognized; 16 adversarial inputs never yield an unsafe command (no `file:`/`javascript:`/credential URLs, no unlisted apps); writes are confirmed and a decline saves nothing; reads need no confirmation and the audit keeps no user text; approvals untouched; recognized requests never call the model and unrecognized ones still do. |
| `test_reliability.py` | Reliability (R3): upgrades from every older schema with data intact; damaged, locked and newer databases reported and left byte-identical; failed migration rolls back; hard kill during a migration (3 points) loses nothing; startup failures shown (command line message, native dialog for the window, console waits for Enter); missing packages degrade to exact commands with setup.cmd advice; the model status explains missing/damaged files and memory-guard refusals; Qwen crash and external kill change no approval and recover; MiniLM crash falls back to keyword search and recovers. |
| `test_gui.py` | Desktop window: commands through the unchanged core; approvals through the core's confirmation (decline keeps pending, confirm approves, audited as user); a tampered request is refused before any dialog; a model request can never approve; long jobs run in the background (the UI loop never stalls over 0.5 s); Cancel really stops a fake-backend generation in a worker process and is never claimed for non-model steps; unexpected errors, startup failure and missing AI packages are reported; closing declines an open confirmation; the Tk window end to end (Cancel has focus, Enter declines, only Confirm approves); `--gui` cannot be combined with `-c`. One Tk interpreter per test module. |
| `test_evidence.py` | R3: passage offsets, exact, whitespace-tolerant and fabricated quotations, ranking (irrelevant text, hybrid, trend priority), model judgements (support, contradiction, fabricated quote, malformed or crashing model, unavailable model reported once), downgrade checks (scope, year, majority, negation, level vs trend, opposite movement), numeric trend rule overriding the model, comparison (contested, single source, syndicated and identical copies, figures with dates, definitions, rejected and unrelated), source facts with missing metadata, schema integrity and cascade, commands (user-only, stale quotes, privacy, injected instructions), OpenAlex daily ledger (persistence, reset, 429, credit headers), v5->v6 migration, reference lists and citation entries excluded from evidence (Wikipedia sections, title-only headings ending at prose, explanatory notes and infobox lines kept, unchanged offsets, citation lines never judged), automatic verdicts shown as unverified until every item is confirmed or rejected, segmentation (decimals, URLs, abbreviations and initials, list numbers, punctuation-free lines, label + value, hard wraps vs paragraphs and lists, headings and markup classified, citation markers, coverage invariant on 300 generated documents and on the local 26-source R3 snapshot when present) |
| `test_cli.py` | the real `app.py` in a subprocess (interactive and `-c`), exit codes, EOF handling, static check that only `hands/research/fetch.py` imports network modules (prefix, from-import and import_module aware) |

## Manual verification checklist

Run on the target Windows machine (opens real windows):

```powershell
py app.py --data-dir $env:TEMP\avite-manual -c "open notepad" -c "open calculator" -c "open youtube" -c "open cmd" -c "audit"
```

Expected: Notepad, Calculator and YouTube open; `open cmd` is refused; the audit log shows
all four.

## Real-model evaluation

Unit tests check the *safety rules* with a scripted model. Model *quality* is measured
separately on the real machine with `py scripts\benchmark_models.py <model>`, which runs
`scripts\nl_eval.json` (20 requests incl. refusals) and records accuracy, latency, memory
and a writing sample in `data\benchmarks\`.

## Limitations

- Real app launching is verified manually, not in automated tests.
- Browser opening returns success when Windows accepts the URL; whether a window
  appeared is confirmed by eye.
