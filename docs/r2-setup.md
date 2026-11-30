# R2 setup and launch: verification record (2026-11-29)

## What setup does

`setup.cmd`, which runs `install/installer.py` (standard library only). It lives outside the `avite` runtime package, so the assistant keeps exactly one network module, and nothing in the app imports it:

1. **Finds Python:** 64-bit 3.12 (verified) or 3.13 (accepted, untested). Python 3.11 is refused,
   because numpy 2.5.5 has no Windows wheel for it. If no suitable Python is found, it says how to
   install one; it never installs one itself.
2. **Environment:** creates `.venv`, or reuses an existing one.
3. **Packages:** installs `requirements.txt`, fully pinned and wheels only.
   - llama-cpp-python comes from its official release URL, and pip checks its SHA-256.
4. **Model files** (Qwen2.5-1.5B by default, plus MiniLM):
   - each is checked for size and SHA-256 against the model registry;
   - a download happens only after the user types `yes`, or passes `--models download`;
   - a download resumes where it stopped, and is verified before use;
   - a failed file is discarded; an existing invalid file is kept as a backup.
5. **Shortcuts:** Start Menu shortcuts in the user's own profile, with no administrator rights:
   - Avite → `pythonw app.py --gui --ai` (no console);
   - Avite (command line).
6. **Smoke test:** checks the CLI and Tk.

**Never:** deletes or overwrites user data, downloads silently, or changes the default model or the
memory guard.

## Verified (measured, 2026-11-29)

| Check | Result |
|---|---|
| Fresh copy (tracked files only, no `.venv`, no `data`), setup from scratch | exit 0 in 106 s (packages downloaded); again in 42 s with a warm pip cache |
| Models missing, `--models check` | reported "missing"; nothing downloaded; setup still finishes |
| Default mode, answer "no" | lists the 2 files (1,109 MB), destinations and source; downloads nothing |
| CLI in the fresh copy | `remember` / `memory` work |
| Plain-language request without models | "Model file not found … Run setup.cmd … (it asks before downloading)" |
| Real download, `--models download` | Qwen (1,117,320,736 bytes) and MiniLM (45,949,216 bytes) downloaded from Hugging Face; both SHA-256 values verified |
| Re-run with valid models | both "ok (size and SHA-256 verified)"; environment reused; 13 s |
| Data across re-runs | the memory saved before the re-runs still present |
| Start Menu shortcut (fresh copy) | opens "Avite 0.1.0" via `pythonw`; 0 console hosts |
| Real install in the developer's Avite folder (`--models check`) | models verified; shortcuts in the user's Start Menu; `data\avite.db` hash unchanged; the shortcut opens the window with no console |
| Tests | 26 installer tests (consent, checksum, resume, backup, recovery, shortcuts, data untouched, the assistant never imports the setup tool); full suite 661 passed (re-run 2026-11-30) |

**Unplanned bandwidth:**
- The download test fetched **both** models: about 1.1 GB, not the intended 44 MB.
- Cause: my step to pre-place the Qwen file failed, because `data\models` did not exist yet.
- Setup behaved as designed: `--models download` is consent on the command line.
- It now creates `data\models`.

## Packaging decision: PyInstaller and Inno Setup deferred

| Factor | Finding |
|---|---|
| Native code | llama.cpp is 10 DLLs in `llama_cpp/lib`, loaded via ctypes, which needs explicit PyInstaller collection rules. These are version-sensitive. |
| Model worker | `multiprocessing` spawn: a frozen exe needs `freeze_support()`, absent today, or it relaunches itself. |
| Models | 1.1 GB cannot reasonably be bundled, so a download step is needed anyway. |
| Tooling | Neither PyInstaller nor Inno Setup is installed. One-file PyInstaller exes are often flagged by antivirus. |

**Conclusion:** the venv-based setup is dependable now. A packaged installer can be added later on top
of it.

## Limitations

- **Python must be installed first,** by the user; setup explains how.
- **Moving the Avite folder** breaks the shortcuts; running setup again fixes them.
- **There is no uninstaller:** removal is two folders (README). By default, user data lives in the
  Avite folder's `data` subfolder.
- **Python 3.13** is accepted by setup but has not been tested; only 3.12 was verified.
- **The R1 real-model validation** that was pending here was completed on 2026-11-30 (`docs/r1-desktop-window.md`).
