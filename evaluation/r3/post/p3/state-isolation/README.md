# State isolation for classifier calls (PO decision 5, 2026-11-28)

**Goal:** identical inputs give identical outputs, regardless of what the model processed before.
This is an experiment only: **no production behaviour was changed.**

**Script:** `scripts/r3_state_isolation.py`.
- One child process holds qwen2.5-1.5b through the **production `LlamaCppBackend`**: the same load
  parameters, streaming generate and grammar.
- It uses the **production `LLMEvidenceClassifier`** to build the messages.
- The parent only runs a memory watchdog, which stops the child below 600 MB available.
- MiniLM is not loaded.

**Inputs:**
- the exact classifier calls of C48 (3), C49 (4) and C50 (7) from `../../c50-order/calls.json`;
- two case orders: O1 = C49 → C48 → C50, and O2 = C50 → C48 → C49.

## Modes

| Mode | What happens before each call |
|---|---|
| `reuse` | nothing: production today (cache reused from the previous call) |
| `reset` | `llm.reset()`: the whole prompt is evaluated from an empty cache |
| `prefix` | at load, the 141-token system-prompt prefix shared by every classifier prompt is evaluated once. Before each call, `n_tokens` is set back to 141, so llama-cpp-python removes every cached cell after the prefix and evaluates only the rest. Nothing is copied. |
| `restore` | the same clean prefix saved with `save_state()`, then `load_state()` before each call |
| fresh worker | a new worker process per call: `scripts/r3_c50_order.py --fresh-per-call`, measured earlier (`../../c50-order/D1-*.json`) |

## Results (measured)

| Mode | Same output in both orders | Same output as a fresh worker | First token, median | Per call, median (mean) | Child peak working set | Lowest available memory |
|---|---|---|---|---|---|---|
| `reuse` | **12/14**: C49#0 and C50#0 differ; C50#0 is contradicts in O1, supports in O2 | | 0.79 s | 13.1 s (13.0) | 1,829 MB | 1,207 MB |
| `reset` | **14/14** | **10/10** of the shared calls | 2.70 s | 15.6 s (15.7) | 1,834 MB | 1,167 MB |
| `prefix` | **14/14** | 5/14 identical to `reset` | 1.12 s | 12.6 s (12.6) | 1,823 MB | 987 MB |
| fresh worker | yes, by construction | | 3.1 s | ≈24 s with model load | 1,815 MB | 617 MB |
| `restore` (`save_state`) | not reached | | | | **2,204 MB** | **145 MB**: stopped |

**Notes on the table:**
- **Prompts** were byte-identical across orders in every mode.
- **`prefix` and `reset` are both order-independent, but they are different numerical paths.**
  - They give different outputs on 9 of 14 calls, and different relations on C48#1 and C50#4/#5.
  - The isolation mode therefore changes some verdicts, so any evaluation has to use one fixed mode.
- **`restore`:**
  - It was stopped 4 s after start, at 2,151 MB working set (2,204 MB peak), while available memory
    fell to 145 MB.
  - Its set-up is identical to `prefix` until `save_state()` is called, and `prefix` peaked at
    1,823 MB. The extra ≈0.35 GB is therefore attributed to `save_state()`.
  - This fits llama-cpp-python copying the whole context state, including the logits buffer, into
    Python memory. That is an **inference**: it was not timed step by step.
  - **Unsafe on this machine; not retried.**

## The invalid C48 output (C48 call 1)

| Mode | Result |
|---|---|
| `reuse`, `prefix` | valid: "context", 131 tokens |
| `reset`, fresh worker | **invalid**: `finish_reason: length` at `max_tokens` 200 |
| `reset` with `max_tokens` 300 | valid: "context", **225 tokens**, 30.7 s (27.4 s when cut at 200) |
| `reset` with `max_tokens` 400 | identical to 300 |

- **Cause:** the current schema has no `maxLength` on `reason` or `quote`. On this numerical path the
  model writes a long, repetitive reason; the full text is in `reset-C48-1-max300.json`.
- **What a higher limit does:** it would complete this call with the same verdict and +3.3 s. It
  also raises the worst-case time of any runaway call: (new limit − 200) × about 0.13 s.
- **Frequency:** 1 of 14 distinct calls under `reset`, 0 under `prefix` or `reuse`. That is too few
  calls to estimate a rate.
- **Not changed.** For P3, all fields are grammar-bounded. The measured worst case is 462 tokens,
  and `max_tokens` would be 512.

## Recommendation (for the P3 build, not for today's classifier)

**`prefix`:**
- It is order-independent (14/14), the fastest (it saves about 1.6 s per call against `reset`) and
  adds no memory.
- Because P3's prompt prefix is longer (461 tokens), it saves about 6.4 s per call against `reset`
  (*estimate* from the measured prompt rate).
- **Conditions:**
  1. pin llama-cpp-python 0.3.38, because the mode depends on `n_tokens` and prefix matching;
  2. at worker start, run a fixed probe call twice, from the clean prefix, and require
     byte-identical output. Otherwise fall back to `reset` and report it;
  3. measure the whole P3 evaluation in this one mode.

**Fallback:** `reset`, which is simpler and depends only on public behaviour, at about +24% time
per call today.
