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

## Real-model validation: DONE (2026-11-30)

**History:** on 2026-11-29 the validation was pending. Available memory was 1,299 MiB, below the
guard's 1,984 MiB; nothing was forced. On 2026-11-30 the user freed memory, the preflight passed
(2,388 and 2,802 MiB available), and the validation ran twice: once without screenshots (the
authoritative timings) and once with them.

| Measure | Run 1 (no screenshots) | Run 2 (screenshots) |
|---|---|---|
| Plain-language request: model load + answer | 36.1 s | 31.7 s |
| Longest UI stall during model load and inference | **79 ms** | 79 ms |
| Qwen worker | 1,822 MB when ready; **peak 1,843 MiB** | peak 1,843 MiB |
| Cancel pressed while the model was generating | the worker stopped **1.4 s** later | 1.8 s later |
| Outcome shown | "Generation was cancelled." (real, from the core) | same |
| Approval records (id, status, SHA-256) before and after the cancelled request | **identical** | identical |
| Available memory with the model loaded | 1,060 MiB | 1,162 MiB |

**Finding: answer quality, not the window.** For "what do I prefer for emails?", qwen2.5-1.5b
replied with a clarifying question ("What do you prefer for emails? (e.g., formal, casual …)")
instead of looking up the preference saved one step earlier. Both runs gave the same answer.
- The window, the model loading and the cancellation worked.
- Whether a question is understood depends on its wording with the 1.5B model; an earlier
  command-line request, "what do I have saved about my goals?", was interpreted correctly.

**Run 2's larger stalls** (281 ms while approving, 1,343 ms during the cancel step) came from the
script encoding screenshots on the UI thread.

**To repeat it:**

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
- **Real-model shots:** the real-model answer (`05`), Cancel requested during generation (`06`), and
  the outcome "Generation was cancelled." (`07`).
