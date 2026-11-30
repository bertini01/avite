# Development

## Setup

```powershell
setup.cmd                                       # .venv with the pinned runtime packages + model check
.venv\Scripts\python -m pip install pytest==9.2.0
.venv\Scripts\python -m pytest                  # full suite, about 2-3 minutes
```

- `setup.cmd` installs exactly what users get (`requirements.txt`, pinned, wheels only) and checks
  the models. `docs/r2-setup.md` describes its options, such as `--models check|skip|download`
  and `--no-shortcuts`.
- The core (exact commands) needs only the standard library. The tests use fake models, so they
  need no model files.
- `pytest==9.2.0` is the only development dependency.
- `pyproject.toml` still defines `ai`/`dev` extras for an editable install. `requirements.txt` is
  the source of truth for versions.

## Local models

Model files go in `data\models\` (git-ignored). `setup.cmd` downloads the default ones after a
typed `yes` and verifies them. Avite refuses a file whose size or SHA-256 differs from
`avite/intelligence/model_registry.py`.

| Key | File | Size | Licence | Status |
|---|---|---|---|---|
| `qwen2.5-1.5b` | qwen2.5-1.5b-instruct-q4_k_m.gguf | 1.12 GB | Apache-2.0 | default |
| `minilm-l6` | all-MiniLM-L6-v2-f16.gguf | 46 MB | Apache-2.0 | semantic memory (used automatically with `--ai` if present) |
| `qwen3-4b` | Qwen3-4B-Q4_K_M.gguf | 2.50 GB | Apache-2.0 | in the registry, but **not recommended on 8 GB** (see the benchmark below); never downloaded by setup |

```powershell
py scripts\benchmark_models.py qwen2.5-1.5b     # memory, latency, accuracy on scripts\nl_eval.json
```

Qwen2.5-3B-Instruct was not adopted: its licence (Qwen Research License) restricts use.

### Model benchmark on the target machine (2026-11-26)

i7-1165G7 (4 cores / 8 threads, AVX-512), **8 GB RAM** (7.8 GB usable), CPU only. During
the runs, Edge, Chrome and VS Code were open; free RAM was 0.9-1.7 GB, so the models
were loaded with the memory guard bypassed and Windows was paging. Times are therefore
upper-range, and vary between runs.

| | qwen2.5-1.5b | qwen3-4b |
|---|---|---|
| Worker RAM (measured) | 1.5-1.8 GB | 2.9 GB |
| Load time | 3-6 s | 15 s |
| Interpretation latency, median (first request) | 4-7 s (20-45 s) | 10.6 s (57 s) |
| Worst case | 28-45 s | 173 s |
| Valid JSON (20 requests) | 20/20 | 16/20 |
| Exact action + fields | 16/20 | 14/20* |
| Free-text reply (≈40 tokens) | 4-7 s, 7-14 tok/s | timed out (>240 s) |

\* qwen3-4b was measured before the final prompt revision and was not re-run, because it is
impractical on this machine either way. Raw results are in `data\benchmarks\`.

**Default: qwen2.5-1.5b.** The 4B model would be the better choice on a 16 GB machine.

### Later measurements (2026-11-26, same machine, 0.6-0.9 GB free)

| | Result |
|---|---|
| RAM installed (Win32_PhysicalMemory) | 8 GB, one SK Hynix DDR4-3200 module; 7.79 GB usable |
| 60-case eval, qwen2.5-1.5b | 58/60 valid JSON, 45/60 correct action, 43/60 exact; median 4.2 s |
| Runnable wrong commands (60 cases) | 2 (`open bank`, `open facebook`: refused by the app allowlist) |
| Invented email addresses proposed | 3, all refused by grounding |
| MiniLM-L6 F16 (semantic memory) | 107 MB worker, 0.14 s load, ~20 ms/query; top-1 16/16 vs keyword 2/16 |
| Two-pass email | 15-21 s per draft (two generations), up to ~37 s with a rewrite |

### Research R1 (2026-11-27, `scripts/benchmark_research.py`, real pages)

| | Result |
|---|---|
| Peak working set, 5 pages incl. a 2 MB Wikipedia page | 41 MB (+14 MB over the bare interpreter) |
| CPU (fetch + extract + store) | 1.14 s total; 0.62 s for the 2 MB page, under 0.2 s for typical pages |
| Wall time per new page | ~3.5-7 s (mostly the polite 3 s gap after robots.txt) |
| Built-in extractor vs Trafilatura (11 pages) | +4 MB vs +76 MB, 0.8 s vs 6.3 s, 11/11 vs 11/11 key content |

### Research R2, live (2026-11-27, real APIs, real CLI)

| Question type | Providers chosen | Outcome |
|---|---|---|
| "research evidence ... mobile money adoption in Rwanda" | Wikipedia, OpenAlex, Crossref | OpenAlex and Crossref: highly relevant papers (e.g. "Mobile money adoption in rural Rwanda"). Wikipedia: related entities (MTN, Safaricom); weaker |
| "fix sqlite database is locked error in python" | Stack Overflow, GitHub | Stack Overflow relevant. GitHub returned 0 for a 6-word query, so queries are now shaped to 3 topic words; results became mixed |
| "Fintech startups in Rwanda and their founders" | Wikipedia, Hacker News | Wikipedia partly relevant. Hacker News returned 0 (AND search), so it now gets 3 words |
| "transformer language models for low-resource African languages" | Wikipedia, arXiv, OpenAlex, Crossref | OpenAlex and Crossref excellent, one cross-provider duplicate merged. **arXiv returned 429 on its first request** (also seen by the policy check): reported, backed off, others continued |

`research select` fetched a candidate through R1 and stored its discovery metadata ("last edited"
date kept apart from retrieval time).

### Research R3 (2026-11-28)

`py scripts\evidence_eval.py [--model]`: see docs/design-notes.md for the table. Model mode takes about
140 s for 16 pairs on this machine (MiniLM + Qwen, under memory pressure).

Real-source validation: `py scripts\r3_validation.py --cases evaluation\r3\cases_proposed.json
[--model --no-memory-check] [--only C01,C02]`. See `evaluation/r3/README.md`.
- Model mode averages about 75 s per case, so all 58 cases take about 76 min.
- Results are appended per case to `<out>.partial.jsonl`, so a run stopped for low memory keeps its
  work.
- Close other applications first: one run was stopped by the OS for low memory.

### Desktop window (R1)

- `pythonw app.py --gui [--ai]`. The code is in `avite/interface/gui.py`: `CoreRunner` (the core
  thread) and `AviteWindow` (Tk).
- `py scripts\gui_demo.py --demo-dir <folder> [--ai] [--no-shots]` drives the real window on a
  separate data folder:
  - it records step times and UI stalls;
  - it captures window-only screenshots;
  - with `--ai`, it runs the real-model validation if the memory guard allows it, and records it as
    PENDING otherwise.
- `py scripts\gui_memory_check.py --demo-dir <folder>`: memory per component and model-worker count.

Post-validation investigation (`evaluation/r3/post/README.md`):
- `py scripts\r3_compare.py --labels L.json --before a.json [b.json] --after c.json
  [--snapshot data\eval\r3\avite.db] [--out x.json]` prints before/after confusion matrices,
  claim-level and source-level rates, and every changed case. With `--snapshot`, it states whether
  P2 caused each change, by testing the earlier quotes against the excluded spans.
- `py scripts\r3_repeatability.py --cases L.json --sequence C48,C50 --mode reuse|reset [--margin]`
  runs an in-process copy of the production classifier call.
  - `reuse` keeps llama.cpp's KV-cache prefix reuse, as production does.
  - `reset` evaluates every prompt in full.
  - `--margin` re-scores each relation value afterwards, with a second instance that has
    logits_all, a small context and one model at a time.
  - Note: the in-process copy used 2.5 GB and was stopped for low memory. Prefer the scripts
    below, which hold the model through the production backend in one child process.
- `py scripts\r3_c50_order.py passages|replay …` fixes each case's exact classifier calls (MiniLM
  only), then replays them through the production worker, with one Qwen worker and a memory
  watchdog.
- `py scripts\r3_state_isolation.py --calls calls.json --order C49,C48,C50 --mode reuse|reset|prefix`
  compares the isolation modes. The `restore` mode (`save_state`) is unsafe on 8 GB; do not use it.
- `py scripts\r3_context_probe.py --out x.json` (MiniLM only; about 50 minutes): retrieval with and
  without heading or previous-sentence context, and what the context contains.
- `py scripts\r3_extraction_probe.py --probe x.json --out y.json`: draft P3 extraction on 8
  passages, with and without context. A probe, not an accuracy measurement.
- `py scripts\r3_p3_examples_check.py` checks `evaluation\r3\post\p3\examples.json` against the
  stored sources: passages, context, titles and spans.
- Run model experiments one at a time. Each one starts only with at least 2,200 MB available and
  stops below 600 MB.
- `py scripts\r3_splitter_audit.py --out-dir data\eval\r3\post\splitter` (text only): coverage and
  offsets for the old and new splitters, labelled-passage recovery, and boundary and join review
  lists.
- `py scripts\r3_splitter_retrieval.py --out x.json` (MiniLM only): the old vs new splitter through
  the unchanged ranking.
- `py scripts\r3_gold_templates.py --out evaluation\r3\post\p3\benchmark\gold_templates.json`
  builds the blank gold-extraction templates. `py scripts\r3_gold_check.py` validates human-filled
  records: form and provenance only.

### Message assistance on qwen2.5-1.5b (manual review, `scripts/try_communication.py`)

| Case | Outcome (31-77 s per task under memory pressure) |
|---|---|
| Apology with a clear instruction | good, faithful: followed the instruction and invented nothing (the sample conversation has since been replaced by a fictional one) |
| Recruiter, three options | **failed safely**: the model wrote replies from the recruiter's side; all were dropped |
| Explain a short ambiguous message | varies run to run, from useful ("uncertainty or disappointment") to empty |
| Emails | thank-you and status emails good; "I'll be late" drifted into invented content (flagged, but the draft is wrong) |

The safeguards worked: no invented facts or wrong-side replies reached the user unflagged. But
**writing quality on this model is the limiting factor**, so message help is a weak assistant today.

Fixes driven by these runs:
- Length limits in the grammar crashed llama.cpp, so they are now stripped from the grammar
  and enforced by Pydantic.
- `confidence` was moved last because the model stopped after it.
- The static prompt prefix is now cached.
- Email addresses, numbers and URLs are extracted deterministically and given to the model.
- Words the user never said are refused in memories and edits.
- Approve and reject inputs never reach the model.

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
