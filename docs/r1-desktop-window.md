# R1 desktop window: verification record (2026-11-29)

Machine: Windows 11, 8 GB RAM, CPU only; the user's normal applications open (Edge/WebView2 ≈ 1.5 GB).

## Memory per component (measured)

| Component | Working set | Private bytes | Source |
|---|---|---|---|
| Avite process, command line (app built, no model loaded) | 41 MB | 26 MB | `scripts/gui_memory_check.py` |
| Avite process, **window** + core thread, after 4 commands | **53 MB** (+12 MB over the CLI) | 32 MB (+6 MB) | same |
| … while MiniLM loads | 69 MB peak | 32 MB | same |
| MiniLM embedding worker (separate process) | 104–124 MB | 395–398 MB | same; R3 runs 2026-11-28 |
| Qwen2.5-1.5B worker (separate process) | **1,796–1,868 MB peak** over 15+ runs | 1,717–1,842 MB | R3 / C50 / isolation runs 2026-11-28 |

**No duplicated resources:**
- The window builds the application once, on its core thread.
- There is one model manager per model, and at most one worker process per model. Measured: one
  worker (MiniLM) after a semantic search; no second application and no second model.
- The window itself costs about 12 MB.

## Memory guard (unchanged; verified)

- **What it reads:** available physical memory from `GlobalMemoryStatusEx` (`ullAvailPhys`).
- **Cross-checked** against Windows' performance counter `\Memory\Available MBytes`, five paired
  readings about 1 s apart: 1,078/1,066, 1,107/1,067, 1,103/1,054, 1,079/1,092, 1,125/1,083 MiB
  (within 1–4%).
- **Thresholds:** qwen2.5-1.5b needs **1,797 MiB** (file 1,066 + KV cache 112 + runtime 620);
  minilm-l6 needs **187 MiB**.
- **Behaviour in the window:** below the threshold, the model is not loaded. The window shows the
  guard's message, and exact commands keep working. Screenshot: `screenshots/02-memory-guard.png`.

**Minimum practical free memory** (derived from the measurements above):
- **Allowed to load:** 1,797 MiB available for the first plain-language request, or 1,984 MiB with
  semantic memory as well.
- **Observed peak while running:**
  - the Qwen worker peaked at up to 1,868 MB, 71 MB (4%) above the guard's estimate;
  - with MiniLM and the window, Avite uses about 2.0 GB in total.
- **Recommendation:** **about 2.0 GB available** for AI use without paging. Without the local model,
  the window needs about 53 MB.

## Responsiveness (measured; `scripts/gui_demo.py --no-shots`)

| Step | Time | Longest UI stall |
|---|---|---|
| help, remember, draft, approve (dialog + Confirm) | 0.1–0.8 s | 62–63 ms |
| Plain-language request refused by the memory guard | 4.6 s | 63 ms |

- 63 ms is the 50 ms sampling tick plus overhead: the window never froze.
- Stalls of 312–641 ms seen in runs **with** screenshots came from the script's own PNG encoding on
  the UI thread, not from Avite.

## Real-model validation: PENDING

**Blocker:**
- At validation time, available memory was **1,299 MiB**; the existing guard requires **1,984
  MiB** (qwen2.5-1.5b 1,797 + minilm-l6 186).
- By decision, nothing was forced, no application was closed and no safeguard was changed.
- During the day, available memory ranged from 848 to 3,121 MiB; the earlier R3 and isolation runs
  loaded Qwen when it was 2,065–3,121 MiB.

**Ready to run** whenever at least about 2.0 GB is available:

```powershell
py scripts\gui_demo.py --demo-dir <empty folder on C:> --ai
```

It runs only if its preflight (the guard's own reading and thresholds) passes; otherwise it writes
`PENDING` with the exact blocker. It covers:
1. a genuine plain-language request through the window: model load, response, and the Qwen worker's
   peak memory;
2. a real Cancel, pressed while the model is generating: the time to stop and the actual outcome;
3. approval safety: approval ids, statuses and fingerprints must be identical before and after the
   cancelled request;
4. the longest UI stall during model load and inference.

**Already verified without the real model:**
- Cancel stops a real generation in a worker process (fake backend, 60 s job).
- A plain-language request can never approve.
- The window stays responsive during long jobs.
- These are in `tests/test_gui.py`.

## Screenshots (`screenshots/`, demo data only)

- **Capture method:** `PrintWindow`, which renders only Avite's own window, so other applications
  cannot appear.
- **Shots:** the help, the memory-guard message, the approval dialog (exact payload and fingerprint,
  Cancel focused), and the approved request.
- **Missing until the real-model run:** a real-model answer and Cancel during generation.
