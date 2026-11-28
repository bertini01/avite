# C50 order experiment (2026-11-28)

PO decision: investigate whether cache reuse causes C50's order-dependent verdict. This is an
experiment only. **No production inference behaviour was changed.**

## Set-up

**Phase 1** (`scripts/r3_c50_order.py passages`, MiniLM only, no Qwen loaded):
- It computed the exact list of passages the extractor sends to the classifier for each case, in
  order, with the extractor's own code.
- For C48, C49 and C50 the list is identical under the `fe32fe4` passage set and under P2, with 3, 4
  and 7 calls. So P2 cannot be a factor here.
- Output: `calls.json`.

**Phase 2** (`replay`):
- **One Qwen worker only.** MiniLM was not loaded, and no research or other Avite workload ran.
- **Production path:** `LLMEvidenceClassifier` → `ModelManager` → a spawned worker process →
  llama.cpp. The manager is wrapped only to record each call.
- **Settings**, recorded in each file:

  | Setting | Value |
  |---|---|
  | Model | qwen2.5-1.5b-instruct-q4_k_m.gguf |
  | SHA-256 | 6a1a2eb6… |
  | n_ctx | 4096 |
  | Threads | 4 (physical cores; 8 logical) |
  | llama-cpp-python | 0.3.38 |
  | temperature | 0.0 |
  | max_tokens | 200 |
  | Grammar | the JSON-schema grammar (`sort_keys=True`) |

- Each condition ran in a new process: a fresh worker, run one after another.
- Every call's exact messages, request, raw output, finish reason, token count, timings, execution
  order and memory are in the condition's JSON file.
- **Memory guard:**
  - start only if at least 2,200 MB is available;
  - a watchdog samples available memory and the worker's working set and private bytes every
    second;
  - it would kill the worker below 600 MB available. It never triggered.

## Results (measured)

| Condition | File | Order in one worker | C50 call 0, "Global sea level rose about 8 inches (20 centimeters) in the last century." |
|---|---|---|---|
| A: fresh worker | `A1-fresh-C50.json` | C50 | **supports** |
| B: after C48 | `B1-C48-C50.json` | C48 (3 calls) → C50 | **contradicts** |
| B, repeated | `B2-C48-C50-repeat.json` | C48 → C50 | **contradicts**; all 10 outputs identical to B1 |
| C: after C49 | `C1-C49-C50.json` | C49 (4 calls) → C50 | **supports** |
| D: after C48, fresh worker for every call | `D1-C48-C50-fresh-per-call.json` | C48 → C50, a new process per call | **supports** |

**C50's prompts:** all 7 are byte-identical in every condition (messages and request).

**C50's outputs:**
- Calls 1–6 have identical outputs in every condition.
- Call 0 is identical in A, C and D. In B it differs from character 112, inside the reason:

  ```text
  A, C, D: …"reason": "The passage directly states the amount of sea level rise over the last century, which is exactly what the claim claims." , "relation": "supports"}
  B:       …"reason": "The passage states that the sea level rose by 8 inches, which is less than the claimed 20 inches, contradicting the claim." ,"relation": "contradicts"}
  ```
- These texts match the stored rationales of run 1 / after-P2 (supports) and run 2 (contradicts)
  word for word. The experiment reproduces both historical outcomes.

**A second order effect, on C48 call 1:**
- With cache reuse (B1, B2), the output is a valid "context" judgement.
- In a fresh worker (D1), the model wrote a longer reason, hit `max_tokens` 200
  (`finish_reason: length`) and produced **invalid JSON**. The extractor counts this as a model
  failure.
- So the order effect also changes output length and validity, not only the verdict.

**Memory, Qwen worker only:**
- peak working set 1,796–1,832 MB;
- private bytes at most 1,754 MB;
- minimum available system memory per condition: A 745, B1 1,106, B2 755, C 1,003, D 617 MB.
- Each condition took 2.5–4 minutes.

**Timing per call** (used for the P3 estimate):

| Call | Median generated tokens | Median prompt evaluation (time to first token) | Median generation speed |
|---|---|---|---|
| Fresh worker, full prompt evaluated (11 calls) | 107 | 3.43 s | 6.7 tokens/s |
| Cache reused (28 calls) | 106 | 0.84 s | 7.8 tokens/s |

## What this establishes

1. **Measured:**
   - With identical prompts, model file and settings, C50's verdict depends on what the same worker
     processed before it.
   - The same order reproduces exactly (B1 = B2).
   - A fresh worker for every call removes the dependence (D = A = C on all C50 calls).
   - So the cause is the state the worker carries from earlier calls. In llama-cpp-python 0.3.38,
     that state is the KV cache, reused for the longest common prefix with the previous prompt.
   - It is not sampling (temperature 0 is greedy), not prompt construction, and not P2.
2. **Hypothesis (not measured):**
   - Reusing the cache changes how many tokens are evaluated per batch, and in which batch shapes.
     The CPU kernels then accumulate floating-point sums in a different order. The resulting tiny
     differences flip a near-tie between two words early in the reason.
   - The experiment shows that the carried state matters. It does not show which numerical
     operation differs.
3. **Why the verdict follows:**
   - The grammar emits `reason` before `relation`, so the verdict is written after the model's own
     reason.
   - The margin pass (`../results/rep-C50-reuse.json`) found the verdict token itself not close:
     7.8 nats given the reason.

## Not done and not decided

- **No production change.** A fresh evaluation per call would remove this order effect, either with
  `llm.reset()` before each call or with a fresh worker.
  - *Cost estimate* from the timings above: about +2.6 s per call with `llm.reset()`, roughly 20% of
    a 15 s call. A fresh process per call also adds model loading, about 10 s or more.
  - It would make each verdict reproducible for a given prompt on this machine and build. It would
    not make the verdict more accurate, and it does not guarantee identical results on other
    hardware or thread counts.
- The 4-case window tested here (C48 or C49 before C50) reproduces the historical runs. Longer
  histories were not replayed.
