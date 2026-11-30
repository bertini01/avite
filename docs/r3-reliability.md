# R3 reliability pass: verification record (2026-11-30)

**Machine:** Windows 11, 8 GB RAM, CPU only.

**How each scenario was reproduced:**
- isolated data folders, in the session scratch area;
- a full copy of Avite made from the committed files (`git archive`), with its own `.venv` and a
  Start Menu folder in scratch;
- the models hard-linked into that copy, read only (setup verifies them and never writes to a
  valid file).

**Never touched:** the real data folder, the real models, the real `.venv` and the real Start Menu.

**Memory:** nothing was forced. The memory guard refused the real Qwen model at 1.7 GB available, as
designed. Worker crashes were therefore reproduced with real worker processes running the scripted
test backend: a hard exit inside the worker, and an external kill (TerminateProcess) during a
generation.

## Scenario matrix

**Status:** "OK" means it already worked correctly and is now pinned by a test. "FIXED" means a
defect was demonstrated, fixed, re-verified end to end, and given a regression test.

| # | Scenario | Behaviour found | Status |
|---|---|---|---|
| 1 | Model files missing | Clear message pointing to `setup.cmd`; exact commands keep working; semantic search falls back to keyword search | OK |
| 2 | Model file truncated, or same size but corrupted | "wrong size …" / "failed its SHA-256 check and will not be loaded. Run setup.cmd …"; never loaded. **Gap:** for MiniLM the fallback to keyword search was silent, and the `model` status gave no reason. | **FIXED** (status now shows the reason) |
| 3a | A package missing from `.venv` (pydantic uninstalled) | The window fell back to exact commands. **Defect:** the command line, including the Start Menu "Avite (command line)" shortcut, refused to start (exit 2) and told the user to run a developer command, `pip install -e ".[ai]"`. | **FIXED** |
| 3b | `llama_cpp` missing (simulated with an import stub) | Model load fails with "ImportError …" and no recovery advice | **FIXED** (now says to run setup.cmd) |
| 3c | `.venv` broken: its Python was uninstalled or moved ("No Python at …") | **Defect:** a setup re-run failed with advice about the internet connection | **FIXED** (setup rebuilds `.venv`) |
| 3d | Setup interrupted in the middle of pip | Re-run completed in 18 s | OK |
| 4 | Not enough free memory | The guard refused Qwen (1.7 GB available, 1.9 GB needed) with clear advice; nothing loaded; exact commands work. Guard unchanged. | OK (status now records the refusal) |
| 5 | Qwen worker crash during a request (hard exit / external kill during a 30 s generation) | "The model worker crashed … It will restart on the next request."; detected within 1 s; the next request restarts the worker and works | OK |
| 6 | MiniLM worker crash during semantic retrieval | The search still answers, by keyword (labelled "keyword search"); the next search restarts the worker (labelled "semantic search") | OK |
| 7 | Database from each older schema (v1–v5) with data | Upgrades to v6 with memories, drafts, approvals (id, status, fingerprint), the audit log and the approval-id counter all intact | OK |
| 8a | Migration fails part-way | The migration's transaction rolls back to the previous version. **Defect:** shown as a raw traceback. | **FIXED** (clear message) |
| 8b | Process hard-killed during a migration (3 kill points) | SQLite's journal restores the last committed version, with no data lost; the next start completes the upgrade | OK |
| 8c | Database file damaged ("file is not a database") | **Defect:** raw traceback in the command line. File not modified. | **FIXED** |
| 8d | Database locked by another program | **Defect:** raw traceback | **FIXED** (names the likely cause) |
| 9a | Window start: damaged database | The window opens and shows "Avite could not start: …", with input disabled | OK (message now explains recovery) |
| 9b | Window start: data folder unusable (path is a file, or not writable) | **Defect:** under `pythonw` (the shortcut) the process exited with code 1 and **nothing appeared** (verified before the fix) | **FIXED** (native error dialog) |
| 9c | Window start: Tk broken | Logged, but invisible under `pythonw` | **FIXED** (native error dialog) |
| 9d | Command line started in its own console window (Start Menu shortcut) fails at startup | **Defect:** the window closed after 1.6 s, before the message could be read | **FIXED** (waits for Enter) |
| 10 | Setup re-run with existing data, models, shortcuts and `.env` | Database, `.env`, both shortcuts and the model files are byte-identical after the re-run; the environment is reused; 18 s | OK |

## Fixes (all small; no new features, packages or settings)

1. **Database open errors** (`avite/memory/database.py`, `avite/errors.py`).
   - Any SQLite error while opening or upgrading now raises `DatabaseOpenError`, a handled error.
   - The message gives the path and says Avite has not deleted or replaced the file.
   - It also gives the next step: use `--restore-backup <ID>` or `--data-dir`. For a locked file,
     it says to close the other Avite window.
   - The connection is always closed.
   - The migration logic itself is unchanged; it was already transactional per version.
2. **Startup failures are always visible** (`avite/interface/cli.py`, `avite/interface/gui.py`).
   - An unusable data folder now gets a clear message instead of a traceback.
   - In window mode, startup failures are shown in a native Windows error dialog, which also works
     when Tk is broken.
   - A command line started in its own console waits for Enter before closing.
3. **Missing packages** (`avite/interface/cli.py`, `avite/interface/gui.py`).
   - The command line now falls back to exact commands, as the window already did. Neither refuses
     to start.
   - Both say: "Run setup.cmd in the Avite folder to repair the installation."
4. **Model status explains problems** (`avite/intelligence/model_manager.py`).
   - Missing file, wrong size, bad checksum and memory-guard refusal are recorded as `last error`
     and shown by the `model` command.
   - A worker that fails with an import or DLL error says to run setup.cmd.
   - The memory guard's thresholds and logic are unchanged; the check was only moved into a helper.
5. **Setup repairs a broken environment** (`install/installer.py`).
   - An existing `.venv` whose Python cannot start is rebuilt. It holds only installed packages;
     user data lives in `data\`.
   - Verified in the isolated copy: rebuilt and reinstalled in 102 s, with the database unchanged.
6. **Setup tolerates slow connections** (`install/installer.py`).
   - pip's network timeout is raised from 15 s to 60 s.
   - **Demonstrated:** the first install of the isolated copy failed with a pip "Read timed out"
     while downloading the llama-cpp wheel. Setup reported it correctly; a re-run then succeeded.

The test backend gained a `crash_on_embed` switch, used only by tests, so the MiniLM crash could be
reproduced.

## Safety requirements (checked in the tests and end-to-end runs above)

- **User data is never deleted or overwritten:**
  - a damaged, locked or newer database is left byte-identical;
  - a failed or interrupted migration keeps the previous version's data;
  - every setup re-run left the database byte-identical;
  - the only thing setup rebuilds is `.venv`, and only when its Python cannot start.
- **The memory guard is not weakened:** same thresholds and order. A refusal is now also recorded.
- **No silent downloads:** setup's consent logic is unchanged; all runs here used `--models check`.
- **A crash never approves or executes anything:** across the crash tests, approval rows (id,
  status, fingerprint) were identical before and after. No confirmation was asked for and nothing
  was launched.
- **Command line and window:** existing behaviour is kept. The only change is that a missing package
  now degrades the command line instead of stopping it.

## Tests

- **`tests/test_reliability.py`** (29 tests): older schemas v1–v5; damaged, locked and newer database;
  failed migration; hard kill during a migration at 3 points; startup messages in the command line
  and the window; console wait; missing packages; model status reasons; memory-guard refusal; Qwen
  crash and external kill; MiniLM crash fallback and recovery.
- **`tests/test_installer.py`:** +3 tests (broken `.venv` rebuilt with data untouched; detection of
  a Python that cannot start; pip timeout).
- **Full suite:** 693 passed (was 661).

## Known limitations (not fixed; recorded)

- **A broken `.venv` stops the shortcuts before any Avite code runs,** so Avite cannot show its own
  message:
  - the window shortcut does nothing;
  - the command-line shortcut shows Windows' "No Python at …";
  - re-running `setup.cmd` repairs it.
- **A same-size but corrupted Qwen file is re-hashed (about 5 s) on each request** in a session
  before being refused. It is never loaded.
- **A database file damaged beyond SQLite's own recovery** is reported, not repaired. Avite has no
  automatic backup; restoring a copy is manual.
- **Two Avite processes writing at the same moment** wait up to 5 s for each other, then report
  "locked". This was not stress-tested.
