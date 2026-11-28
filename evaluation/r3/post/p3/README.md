# P3 investigation: structured evidence extraction (2026-11-28)

PO decision: investigate P3 before any implementation. **Nothing here is implemented.** It refines
`../structured-extraction-proposal.md`. Where the two differ, this document applies; the cost
estimate in particular is corrected.

| File | Contents |
|---|---|
| `schema.json` | the concrete extraction schemas: fact record, claim record, and the fields Python parses |
| `examples.json` | 15 difficult examples (14 from R3 sources, 1 constructed), each with its expected extraction, comparison steps and result |
| `prompt-draft.txt` | a draft system prompt, used only to measure token counts |

Every passage in `examples.json` was checked by script against the stored source text, and every
extracted span against its passage and claim: **0 mismatches**.

## 1. Division of work

| Step | Who | Output |
|---|---|---|
| Claim record (once per claim) | model, verified by Python; shown to the user as "I read your claim as …" | kind, entity (and other entity for comparisons), measure, value, period, qualifiers, stance |
| Fact records (once per ranked passage) | model **copies spans only** | up to 3 facts: entity, measure, value, period, qualifiers, stance, cue |
| Verification | Python | every span must occur verbatim in the passage or claim; otherwise it is emptied |
| Parsing | Python | numbers, scale, unit bound to each number, comparator, period, precision |
| Gates, then comparison | Python | consistent / inconsistent / not comparable (reason), per fact |
| Per source | Python | supports if any comparable fact is consistent and none inconsistent; contradicts in the reverse case; contested within one source if both; otherwise insufficient (reasons listed) |
| Across sources | the existing `compare()` | independent groups, syndication, statuses in words |

**Design choices that come from measurements:**
- **No free-text reason and no verdict field.** In the C50 experiment, the verdict followed the
  model's own reason.
- **The grammar must keep the property order.** Today's grammar sorts keys alphabetically.
- **Every call is evaluated from an identical starting state,** so results do not depend on the
  previous call (C50).

## 2. Comparison rules (fixed before any implementation, not tuned to labels)

| Gate | Passes when | Otherwise |
|---|---|---|
| About | `about = yes` and at least one fact survives verification | not comparable: "passage not about the subject" |
| Entity | normalised entity (case, possessive, punctuation) equals the claim's, or is an alias the source defines ("tuberculosis (TB)"). An empty entity may be **inherited from the source title** only if the title names the claim's entity. A different named place or population fails. | "different or unstated entity" |
| Measure | content-word overlap of at least 0.5 with the claim's measure, after a fixed synonym-group table (mortality: kill / die / death / lives; transmission: catch / infected / get; incidence: fell ill / cases / new cases), **and** no pair from a fixed conflict table (one dose / both doses; cases / deaths; infection / disease; users / subscriptions; 20th-century / pre-industrial baseline; countries / countries and territories) | "different definition: A vs B" |
| Unit | same unit, or a conversion in the fixed table (length, area, mass, scale words; °C/°F **differences** ×1.8 when the measure says above / increase / anomaly). % and percentage points are never mixed; currencies are never converted | "different or unknown unit" |
| Period | same year, or overlapping ranges. A generic rate claim ("a year") accepts any stated single year, which is reported. Present-tense claims need "to date" / "as of" plus a known date (source date or latest year in the passage). A claim year against no period in the passage fails. | "different period" / "period not stated" / "date unknown" |
| Stance | asserted or negated, and a negation needs a verbatim cue from the fixed list | attributed or hypothetical → **context**, never support or contradiction |

**Value comparison, only after every gate passes:**
- **Tolerance** is a PO policy, not a tuned number:
  - **T1:** ±5% relative when either side says about / approximately / roughly;
  - **T2:** compare at the stated precision of the passage.
  - Examples X5 and X10 show the cases where the two policies differ.
- **More than X** needs v > X; **at least X** needs v ≥ X; **almost X** means v < X but close; ranges
  must overlap.
- **Dates** and categorical values must be equal. **Ranks** compare by rank ("3rd largest" vs
  "largest"); **cardinality** by count ("one of only two" = 2 vs "the only" = 1).
- **Trends:** at least 2 comparable values with distinct ordered periods covering the claim's span.
  Python computes the direction.
- **Comparisons between two entities:** both values must be comparable with each other, with the
  same period and definition, before Python compares them.

## 3. Explicit abstention conditions (result: insufficient, with the reason shown)

Avite abstains, and never reports a contradiction or support, when any of these holds:
1. `about = no`, or no fact survives verbatim verification.
2. **Model output** is invalid, truncated (`finish_reason = length`) or exceeds the schema. The C50
   experiment produced one truncated output.
3. **Entity:** unstated and not inheritable from the title, or a different named entity, place or
   population.
4. **Measure:** overlap below 0.5, or a pair from the conflict table (cases/deaths, one/both doses, …).
5. **Unit:** unknown, unconvertible, a currency, or % vs percentage points.
6. **Value:** unparseable, or several numbers in the value span with no unit binding.
7. **Period:** the claim names a period and the passage states none; the periods differ; a
   present-tense claim with no date; a generic-rate passage ("each year") against a specific-year
   claim.
8. **Stance:** attributed or hypothetical (reported as context); negated without a verbatim cue.
9. **Comparator:** a combination not defined by the rules, such as a range partly overlapping "more
   than X".
10. **Comparison claim** without both values in a comparable form.
11. **Claim record:** fails verification, or the claim kind is `other`, for causal, naming or
    origin claims.
    - The proposal's fallback applies: the old relation judgement, shown only as "possible support,
      unverified".
    - A model-only "supports" never makes a claim supported.
12. **Conflicting comparable facts** from independent sources are **contested**, never resolved by
    Python. Both figures are shown with their periods and sources; X4, X10 under T2, X14.

## 4. The examples (details in `examples.json`)

| # | Case | Covers | Trap a number match falls into | Expected result | AI labels (provisional) |
|---|---|---|---|---|---|
| X1 | C17 | numbers, definitions | the 84% is for one dose | contradicted (77% for both doses) | A: contradicted, B: contradicted |
| X2 | C48 | units, baseline, dates | the 1.46 °C is above pre-industrial | **insufficient** (the passage states no year); contradicted with P4 context | A: contradicted, B: contradicted |
| X3 | C50 | units | the 20 is centimetres | contradicted (8 in vs 20 in) | A: contradicted, B: contradicted |
| X4 | C12 | comparator, years, conflicting sources | | contested (2024: 1.23 m > 1.2 m; 2025: 1.13 m) | A: contested, B: contested |
| X5 | C13 | tolerance policy | | T1 supported, T2 contradicted | A: contradicted, B: contradicted |
| X6 | C15 | negation, attributed belief | "wrongly thought … kissing" | contradicted (via "cannot"); the belief is context | A: contradicted, B: contradicted |
| X7 | C19 | dates, implied entity | | contradicted via the title (2007 vs 2005); insufficient without inheritance | A: contradicted, B: contradicted |
| X8 | C39 | dates | | contradicted (2007 vs 2001) | A: contradicted, B: contradicted |
| X9 | C32, C37 | rank, cardinality | | both contradicted | A: contradicted, B: contradicted |
| X10 | C02 | definitions, tolerance | 95% of **deaths** | T1 supported (2 groups); T2 contested | A: contested, B: contested |
| X11 | C38 | comparison, years | 14 < 38.2 | insufficient (2016 vs 2022) | A: insufficient, B: insufficient |
| X12 | C07 | conflicting sources, years, definitions | 39 "countries and territories" | supported (single source), with the older figure noted | **A: contested, B: supported (unresolved)** |
| X13 | C51 | trend from a series | | contradicted (17.6 → 13.6 → 10.9) | A: contradicted, B: contradicted |
| X14 | C03 | conflicting counts | | contested (5 vs 6 species); Python does not choose | **A: contested, B: supported (unresolved)** |
| X15 | constructed | % vs percentage points | 2 = 2 | insufficient | none |

**Agreement with the labels is not a goal of this table.**
- The expected results follow from the rules in section 2, which were written first.
- X2 and X7 show the cost of abstaining. X5 and X10 depend on a policy the PO has not set.
- X12 and X14 are unresolved annotator disagreements, and the design does not resolve them.

## 5. CPU and RAM estimate for qwen2.5-1.5b on this machine

**Measured inputs** (C50 experiment, production worker, 4 threads):

| Quantity | Measured value |
|---|---|
| Prompt evaluation | about 72 tokens/s (median full prompt 223 tokens in 3.1 s) |
| Prompt evaluation with the cache reused | 0.84 s per call |
| Generation | 7.7 tokens/s |
| Today's output | median 105 tokens per call; 5.8 calls per claim on average (29 cases) |
| Worker peak working set | 1.80–1.83 GB |

**Measured with the model's tokenizer, on this document's drafts:**

| Text | Tokens |
|---|---|
| Draft system prompt | 418 |
| Full prompt | median 490, max 566 |
| Output, 1 fact | 54–80 (median 62) |
| Output, 2 facts | 112–147 (median 131) |
| Output, 3 facts | 183 |
| Claim record | median 57 |

**Estimates.** These assume 6 calls per claim: 2 "not about the subject", 3 with one fact and 1 with
two facts.

| Mode | Prompt time per claim | Output time per claim | Claim record | Model time per claim |
|---|---|---|---|---|
| Today (measured rates; 6 × 105 tokens) | about 5 s | about 82 s | none | **about 87 s** |
| P3, full prompt evaluated every call (deterministic) | 6 × 6.8 s ≈ 41 s | about 44 s | about 11 s | **about 96 s** (about 1.1×) |
| P3, system-prompt state saved once and restored before every call (deterministic; *to be verified*) | about 6 s | about 44 s | about 11 s | **about 61 s** (about 0.7×) |

- **This corrects the proposal's earlier 1.5–2.5× estimate.** Removing the free-text reason roughly
  halves the output, which outweighs the longer prompt.
- **Risks to the estimate:**
  - the 1.5B model may write extra facts or longer spans;
  - `max_tokens` must rise to about 256, because 3 facts take 183 tokens.
- **RAM:** no change expected.
  - It is the same model with the same n_ctx, and a prompt plus output of about 800 tokens is far
    below 4096.
  - The worker is expected to stay at the measured 1.8 GB.
  - A saved state for about 420 tokens is about 12 MB (28,672 bytes per token × 420, from the
    registry's KV size). *Estimate.*
  - The Python comparison is negligible.
- **No larger model, no new package.** `llama-cpp-python` already provides grammar decoding and
  state save/restore.

## 6. Testing strategy: extraction accuracy separate from comparison accuracy

1. **Comparison layer, pure Python, no model.**
   - Unit tests on hand-written records: every gate, every abstention condition in section 3, the
     unit table, comparators, trends, both tolerance policies and aggregation.
   - The 15 examples become fixtures: their records are input, and their results are the expected
     output.
   - This measures comparison correctness **given correct records**. It runs in the normal pytest
     suite.
2. **Extraction layer, model only, no comparison.**
   - **Gold records:** written by hand for a fixed passage set: the 178 labelled passages plus an
     equal number of ranked distractors.
   - **Who writes them:** someone other than the person writing the comparison rules, and the PO
     reviews a sample before use.
   - **Metrics, per field:**
     - span exact match;
     - parsed value, unit and period match;
     - stance accuracy;
     - `about` accuracy;
     - verbatim-rejection rate;
     - invalid or truncated output rate.
   - **Repeatability:** each passage is run in two different orders. Outputs must be byte-identical
     (section 1).
3. **Oracle split.**
   - Run the comparison on gold records and on extracted records.
   - Errors present with gold records are comparison errors. Additional errors with extracted
     records are extraction errors.
   - This attributes every end-to-end error to one layer.
4. **End to end, only on PO-reviewed labels.**
   - Report the claim level (cases) and the source level ((case, source) pairs) separately, each
     with its denominator.
   - Report **coverage** (the share not abstained) as a first-class metric, next to the precision
     of supports and contradicts. P3 is expected to trade coverage for precision.
5. **Discipline.**
   - Freeze the rules and tables before the end-to-end run.
   - Any change made after seeing results is logged and re-measured on cases not used to make it,
     as was done with the NASA rule in P2.
6. **Resources.**
   - Record peak working set, available memory and time per claim during the spike, with the
     memory watchdog from `scripts/r3_c50_order.py`.
   - Stop if the worker exceeds 2.0 GB or headroom falls below 600 MB.

## 7. Questions for the PO before implementation

1. **Tolerance policy:** T1 (±5% for "about") or T2 (stated precision). This decides X5 and X10.
2. **Entity inheritance from the title:** allowed? It gains X7 and C32; the risk is pages that cover
   several entities.
3. **Attributed beliefs marked as false** ("wrongly thought"): keep them as context (safe; costs
   C15/#22), or treat as negated?
4. **P4:** whether to attach a sentence's context (section heading, previous sentence, page subject)
   at the same time. It decides X2 and X7, and the 10 retrieval misses.
5. **The first spike:** extraction-only on the 178 passages (section 6.2), with no comparison code
   and no change to the product.
