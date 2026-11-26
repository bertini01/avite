# Development

## Setup

```powershell
cd C:\Users\user\Desktop\avite
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest
```

The app itself needs only the standard library (`py app.py` works without the venv).
`pytest==9.2.0` is the only development dependency.

## Conventions

- Business rules live in services (`security/`, `memory/personal.py`, `hands/`);
  repositories only store and fetch.
- User-facing failures raise an `AviteError` subclass (`avite/errors.py`). Never catch
  bare `Exception` except in the dispatcher's top-level defect handler.
- Side effects (process spawn, URL open, confirmation prompt) are injected via
  `build_app(...)`, so tests never touch the real desktop.
- New command: add an `Intent`, parse it in `router.py`, add a policy rule in
  `security/policies.py` (no rule means denied), add a handler in `dispatcher.py`,
  add tests.
- New allowlisted app: add it to `DEFAULT_APPS` in `config.py`, with a path relative to
  `%SystemRoot%`. Never allowlist shells or script hosts.
- Schema change: append a migration to `MIGRATIONS` in `memory/database.py`.

## Performance

`py scripts\benchmark.py` measures startup, per-command latency and memory use without
opening anything. Baseline (i7, Windows 11, 2026-11-26):

| Metric | Result |
|---|---|
| Process start to exit (`-c help`, incl. interpreter) | ~450-560 ms |
| Module import | ~110 ms (warm), ~200 ms (cold), all standard library |
| App build (new database) | ~8 ms |
| `remember` / `draft email` (durable write) | ~8 ms median |
| `memory` with 200 entries | ~5 ms median |
| `queue` with 200 pending | ~12 ms median |
| Working set | ~24 MB |
