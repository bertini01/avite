# Testing

```powershell
.venv\Scripts\python -m pytest          # full suite (~5 s)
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
| `test_cli.py` | the real `app.py` in a subprocess (interactive and `-c`), exit codes, EOF handling, static check that no network modules are imported |

## Manual verification checklist

Run on the target Windows machine (opens real windows):

```powershell
py app.py --data-dir $env:TEMP\avite-manual -c "open notepad" -c "open calculator" -c "open youtube" -c "open cmd" -c "audit"
```

Expected: Notepad, Calculator and YouTube open; `open cmd` is refused; the audit log shows
all four.

## Limitations

- Real app launching is verified manually, not in automated tests.
- Browser opening returns success when Windows accepts the URL; whether a window
  appeared is confirmed by eye.
