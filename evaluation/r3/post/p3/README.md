# P3: structured evidence extraction, design revision 2 (2026-11-28)

**Design only. Nothing in the product is implemented or changed.** This revision applies the PO's six
decisions of 2026-11-28. It replaces revision 1, which remains in git history at commit `0809ed2`.

| File | Contents |
|---|---|
| `schema.json` | the model output schemas, the provenance record and the fields Python parses (version 2) |
| `examples.json` | 22 worked examples: their expected extraction, provenance, comparison steps and result |
| `prompt-draft.txt` | the draft prompt used for token counts and the extraction probe. It still shows the full claim; the design now requires claim-blind prompts (§2) |
| `state-isolation/README.md` | decision 5: measurements of the isolation options, and the invalid C48 output |
| `context/README.md` | decision 4: passage-context probe, for retrieval and extraction |
| `../../human_review/` | decision 6: the separate human-reviewed label set (empty; review order set) |

**Label of every statement below:**
- **Measured:** run on this machine, with the file named.
- *Estimate:* calculated, not run.
- **Rule:** a design decision, fixed before measuring.
- **Question:** needs a PO or technical decision.

## 1. Decisions → design changes

| PO decision | Design change | Where |
|---|---|---|
| 1. No universal ±5% | Each value becomes an **interval derived from its stated precision** (wider when the source says about / approximately). Supports only if the passage interval lies inside the claim interval; contradicts only if they do not overlap; partial overlap means abstain. | §4.1 |
| 2. Title as subject only for single-subject pages | A fixed title-pattern rule, plus a lead check. Every entity carries its origin: `passage`, `context:*` or `metadata:title`. Ambiguous titles never supply a subject. | §4.2 |
| 3. Beliefs are context | `attributed` facts (belief or opinion verbs) are context only. An explicit correction is extracted as its **own** fact, in the source's voice. A source that only labels a belief as mistaken ("wrongly thought", "misconceptions such as") is flagged and shown, not used as a verdict. Reporting attributions ("according to NOAA") are not beliefs. | §4.3 |
| 4. Heading + previous sentence | Context is stored apart from the passage, with its own offsets. It may supply entity, measure or period, never the value. It is never shown as a quotation. **Measured:** no net retrieval gain; it supplies missing periods for extraction. The probe also exposed claim-copying and misbinding, which led to claim-blind prompts and span binding. | §4.4, §6, `context/` |
| 5. Identical isolated state per call | Measured: `reuse` (today), `reset`, cutting back to a clean `prefix`, `save_state` restore, and a fresh worker. Recommendation: **clean prefix**, with `reset` as the fallback. | §5, `state-isolation/` |
| 6. Human-reviewed labels | A separate set in your review order, kept apart from both AI label sets. Evaluation reports each label set separately, and only reviewed cases count for tuning. | `human_review/` |

## 2. Architecture

```text
claim ─► (A) claim record: model copies spans from the claim; Python verifies them, parses them and
             shows the user "I read your claim as …"
source ─► passages (P2: reference lists excluded) ─► ranking (MiniLM + keywords; context-aware
             scoring if adopted, §4.4)
ranked passage + context {heading, previous sentence}, each with its own document offsets
        ─► (B) fact extraction: one call per passage, each from the SAME clean model state (§5);
             grammar-bounded JSON, no free text, no verdict. CLAIM-BLIND: the prompt shows the claim's
             subject and measure only, never its value or year (the probe: 34 of 37 rejected spans
             were copies of the claim)
        ─► (C) provenance: Python locates every span: passage → heading → previous sentence;
             else rejected. The value and cue must come from the passage. An empty entity may be
             filled from the page title only under §4.2 (origin metadata:title)
        ─► (C2) span binding: value, measure, period and qualifiers taken from the passage must lie in
             the same clause; conflict-table words in the value's clause are added to the
             qualifiers (qualifier sweep). Otherwise the fact is dropped (the probe: C17 misbinding)
        ─► (D) parsing: number, scale, unit binding, precision → interval, comparator, period
        ─► (E) gates (§4): entity → measure/definition → unit → period → stance;
             any failure = abstain, with the reason
        ─► (F) interval comparison (§4.1) ─► per fact: consistent | inconsistent | not established
per source: supports / contradicts / insufficient (reasons) / context (beliefs)
        ─► (G) across sources: the existing compare(), with independent groups and syndication.
             Comparable facts that disagree make the claim CONTESTED, with every figure, period,
             origin and source shown. Different known dates are reported as change over time
             (both kept visible).
```

- **No model text decides anything.** The model's only outputs are spans and two enums:
  `about` and `stance`.
- **The verdict is computed by Python** from verified spans. Every conclusion lists the spans it
  used, each with an origin and document offsets, or the page-title text for metadata.

## 3. Schema (summary; full schema in `schema.json`)

**Model output per passage:**
- `about` (yes/no);
- up to 3 facts, each with: `entity`, `measure`, `value`, `period`, `qualifiers` (up to 3),
  `stance` (asserted, negated, attributed or hypothetical) and `cue`.
- **Length limits:** fields are capped at 30–80 characters, enforced by the grammar. The worst case
  is 1,500 characters, which is **383–462 tokens (measured** with the tokenizer). `max_tokens` is
  512.

**Provenance record (Python), for every field:** `{text, origin, start, end}`.
- `origin` is `passage`, `context:heading`, `context:previous`, `metadata:title` or `claim`.
- Metadata has no offsets; it carries the title string instead.
- Display rule:
  - Only `passage` spans are ever shown inside quotation marks.
  - Context is shown as "from the section heading '…'".
  - Metadata is shown as "subject taken from the page title '…'".

**Grammar order is part of the schema.** The backend's `sort_keys=True` would reorder the
properties alphabetically; see technical conflict T1.

## 4. Comparison rules (fixed before measurement)

### 4.1 Values as intervals (decision 1)

**Precision step:** the place value of the last significant digit written.
- "77%" → 1; "10.6 million" → 0.1 million; "1.13 million" → 0.01 million.
- **Integers ending in zeros** count as rounded at the last non-zero digit: "579 000" → 1,000.
  *Rule; see question Q3.*

**Interval of a stated value:**

| How the value is stated | Interval |
|---|---|
| Plain | [v − step/2, v + step/2] |
| With an approximation word: about, approximately, around, roughly, nearly, circa, ~, some, close to | [v − step, v + step] |
| "estimated" | recorded as a qualifier only, not widened, because almost every statistic is an estimate |
| Explicit range ("0.8 °C to 1.3 °C") | [A − stepA/2, B + stepB/2] |
| Count of discrete things written as an integer without approximation (5 species) | exact [v, v] |
| "at least X" in a passage | [X, ∞) |

**Claim comparators.** Thresholds are taken exactly as stated.

| Comparator | Interval |
|---|---|
| more than / over X | (X, ∞) |
| at least X | [X, ∞) |
| less than / under X | (−∞, X) |
| at most X | (−∞, X] |
| almost / nearly X | [X − step, X) |

**Conversions:** both ends of an interval are converted through the fixed unit table. Temperature
**differences** use °F = °C × 1.8 with no offset. A parenthetical conversion ("8 inches (20
centimeters)") must agree with its primary value within both intervals, otherwise abstain.

**Result:**

| Passage interval P against claim interval C | Result |
|---|---|
| P ⊆ C | **consistent** |
| P ∩ C = ∅ | **inconsistent** |
| anything else | **not established at the stated precision** → abstain |

**Dates, years, categorical values, ranks and cardinalities** must be equal.
- Ranks: "3rd largest" = 3.
- Cardinalities: "one of only two" = 2 against "the only" = 1.

**Worked against the examples:**
- 77% [76.5, 77.5] against 84% [83.5, 84.5]: inconsistent.
- "about 10.7 million" [10.6, 10.8] against "10.6 million" [10.55, 10.65]: **not established**.
  Revision 1 called this "consistent" under ±5%.
- "approximately 94%" [93, 95] against "95%" [94.5, 95.5]: not established.

### 4.2 Subject from the page title (decision 2)

An empty `entity` may be filled from the title only when **all** of these hold. Otherwise the field
stays empty, and the entity gate abstains with the reason "subject not stated".
1. **The title has a single-subject form**, after removing a site suffix such as " - Wikipedia":
   - a bare name: "M-PESA";
   - "<topic> of | in <entity>": "Economy of Kenya", "Telecommunications in Rwanda";
   - "Fact sheet about <entity>".
2. **It contains no** "and", ",", "/", ";", " vs ", and no verb. Headline titles such as "New tools
   saved a million lives …" or "World Malaria Day: WHO launches …" never qualify.
3. **The subject appears in the page lead,** the first two non-boilerplate passages.
4. **The subject matches the claim's entity** after normalisation.
5. **Neither the passage nor its context names a different entity** of the claim's kind. This is
   the multi-topic guard.

**Recorded:** `origin: metadata:title`, with the title string. The display says so.

*Recall cost:* "HIV and AIDS" and "HIV/AIDS" are single topics but fail rule 2. This is conservative
on purpose; see Q4.

### 4.3 Beliefs, reports and corrections (decision 3)

| Form in the source | Stance | Used for |
|---|---|---|
| The source's own statement, "People cannot become infected … kissing" | asserted / **negated** (needs a verbatim cue: cannot, not, never, no …) | comparison |
| A reporting attribution, "According to NOAA …", "WHO estimates …" | asserted, with qualifier "according to X" | comparison |
| A belief or opinion: "some … thought", "believed", "claimed", "argued", "is said to" | **attributed** | **context only** |
| A belief the source labels as mistaken: "wrongly thought", "misconceptions …, such as the belief that …" | attributed, flag `source_marks_belief_false` | **context only**, displayed as "the source calls this belief mistaken" |
| An explicit correction, a separate clause in the source's voice stating the proposition's truth ("HIV is not transmitted by kissing") | asserted / negated, its **own fact** | comparison |
| A finding attributed to a study that the same section says is disputed | attributed | context, with the dispute shown |

### 4.4 Passage context (decision 4)

**What it is:**
- **heading:** the nearest heading line above the passage. That is a Wikipedia "[edit]" heading, or
  a short line with no final punctuation followed by text; FAQ questions and infobox labels such as
  "Deaths" or "Internet users:" count.
- **previous:** the passage immediately before.
- Neither may come from a reference span (P2).

**How it is stored:** separately from the passage, with its own document offsets. The passage and
its offsets are unchanged.

**What it may supply:** entity, measure or period, with origin `context:*`. **Never the value or
the cue**; the fact must be in the passage.

**What it is never:** shown as a quotation, or counted as a separate piece of evidence.

**Measured effect:** see `context/README.md` and §6.

### 4.5 Other gates

| Gate | Rule |
|---|---|
| Measure / definition | Content-word overlap of at least 0.5 after the fixed synonym groups, and no pair from the fixed conflict table: one / both doses; cases / deaths; infection / disease; users / subscriptions; 20th-century / pre-industrial baseline; countries / countries and territories; trade partner / export destination. |
| Unit | Same unit or a fixed-table conversion. Never % against percentage points, never currencies. |
| Period | **Specific claim year:** needs the same year or an overlapping range. **Generic rate claim ("a year"):** any stated single year is comparable and reported; different years across sources = change over time. **Present-tense claim:** needs "to date", "as of" or "currently" plus a known date (the source date or the latest year in the passage). |
| Cumulative totals | A total "to date" or "since 1981" never decreases. A value above a "more than" threshold supports it, whatever its date. A lower value with an unknown date cannot contradict it, and is shown as "may have grown since". *Rule; see Q5.* |
| Lists | A non-exhaustive list ("include", "such as", "expanded to") never contradicts by leaving something out. An infobox list counts as non-exhaustive. |
| **Span binding** | The passage spans of one fact (value, measure, period, qualifiers) must lie in **one clause**. A clause is delimited by `;`, by a sentence end, or by `, and` / `, but` / `, while` followed by a new number. The measure occurrence nearest the value is used. **Qualifier sweep:** every conflict-table word in the value's clause is added to the qualifiers, whether or not the model copied it. A fact that fails is dropped. *Rule, added after the extraction probe: C17's "84%" (one dose) was paired with "received both doses" from the other clause, both verbatim.* |

### 4.6 Conflicting sources

- **Comparable facts that disagree** make the claim **contested**. All figures are listed with
  their period, origin and source. Python never picks one.
- **Dated facts that differ only because time passed** (C46: as of 2022, 2020 was tied for warmest;
  as of 2025, 2024 was warmest) are reported as **contested: changed over time**, with both kept
  visible and the newer date noted.
- **Syndicated copies** count once, as today.

## 5. Abstention conditions (complete list; the result is insufficient with the reason)

1. `about = no`, or no fact survives verification.
2. **Model output** is invalid, truncated or outside the schema. This is a model failure, shown as
   such.
3. **The value or cue was not found in the passage,** for example only in the context: the fact is
   dropped.
3a. **Span binding failed:** the value, measure, period or qualifiers come from different clauses.
    The fact is dropped.
4. **Entity** unstated and not inheritable under §4.2, or a different named entity, place or
   population.
5. **Measure** overlap below 0.5, or a pair from the conflict table.
6. **Unit** unknown or unconvertible, % against percentage points, or a currency.
7. **Value** unparseable, a primary and parenthetical value that disagree, or several numbers with no
   unit binding.
8. **Intervals** that partly overlap: "not established at the stated precision".
9. **Period:**
   - the claim states one and neither the passage nor its context does;
   - different periods;
   - a present-tense claim with no date;
   - a generic-rate passage against a specific-year claim.
10. **Stance:** attributed or hypothetical (shown as context); negated without a cue.
11. **Lists:** absence from a non-exhaustive list.
12. **Comparison claim** without both values comparable (the same period and definition).
13. **Claim record** fails verification, or its kind is `other` (causal, naming, origin claims).
    The fallback is "possible support, unverified", and a model-only "supports" never makes a claim
    supported.
14. **Isolation self-check failed** (§5): no verdicts are produced at all.

## 6. Measured inputs from this round

### Decision 5, state isolation (`state-isolation/README.md`)

Production backend; 14 calls (C48, C49, C50) in 2 case orders:

| Mode | Order-independent | Time to first token (median) | Time per call (median) | Peak working set | Note |
|---|---|---|---|---|---|
| `reuse` (today) | **No**: 12/14 identical; C50 changes verdict | 0.79 s | 13.1 s | 1,829 MB | |
| `reset` (empty cache every call) | Yes: 14/14 | 2.70 s | 15.6 s | 1,834 MB | identical to a fresh worker, 10/10 |
| **`prefix`** (cut back to a clean system-prompt prefix) | Yes: 14/14 | **1.12 s** | **12.6 s** | 1,823 MB | 141-token prefix evaluated once at load (1.8 s) |
| Fresh worker per call | Yes (= `reset`) | 3.1 s | ≈24 s with load | 1,815 MB | |
| `save_state` / `load_state` | not measured | | | **2,204 MB** | **unsafe**: available memory fell to 145 MB; the watchdog stopped it |

- **`prefix` and `reset` agree on only 5/14 outputs.** Both are order-independent, but they follow
  different numerical paths, so the chosen mode changes some verdicts. Every evaluation must use one
  fixed mode.
- **Recommendation: `prefix`.** It is the fastest, adds no memory, and its state is identical by
  construction.
  - **Requirements:** a pinned llama-cpp-python version, and a determinism self-check at worker
    start (abstention 14). It relies on library internals (T2).
  - **Fallback:** `reset`, about 24% slower per call on today's prompt.

**The invalid C48 output:**
- **Cause:** the current schema leaves `reason` and `quote` unbounded. Under `reset`, the model wrote
  a repetitive reason and hit `max_tokens` 200.
- **With a limit of 300 or 400:** it completes at 225 tokens with the same verdict, "context", in
  30.6 s instead of 27.4 s.
- **Frequency:** 1 of 14 calls under `reset`; 0 under `prefix` or `reuse`.
- **For P3:** every field is grammar-bounded, and `max_tokens` 512 is above the measured worst case.
- **For the current classifier:** the limit is not raised; see Q8.

### Decision 4, passage context (`context/README.md`)

**Retrieval** (MiniLM only; all labelled pairs of both annotators):
- labelled passages found: 67/87 (passage only) → 66 (+ heading), 67 (+ previous), 65 (+ both);
- contradicting pairs found: 29/39 → 30, 28, 28;
- classifier calls over 58 cases: 360 → 369–378.

**No net gain.** Each variant gains 3–6 pairs and loses 4–6.
- Gained: C07#25 and C15#22.
- **C48 was never a true retrieval miss:** its sentence sits inside a larger merged passage.
- C19 is not retrieved in any mode.
- **C14, C26 and C32 are segmentation failures (T13)** that no context can fix.

**Extraction:**
- **What context contains:** for 4 of the 14 pairs where the claim's year is missing from the
  passage, the context has it.
- **Probe** (8 passages, one draft prompt, not an accuracy measurement):
  - context supplied periods (C48 "2024" from its heading; C32 "2018");
  - usable facts were rare with or without context (3/8 vs 1/8);
  - the model copied **the claim's** words in 34 of 37 rejected spans;
  - one dangerous **misbinding**: C17's "84%" (one dose) paired with "received both doses", both
    verbatim.
- **Two rules added because of this probe:** claim-blind extraction (§2) and span binding (§4.5).

**Answer:** context helps **extraction only** (periods, entities, infobox labels), and only once
extraction itself is reliable. It does not help retrieval. Recommended: use context for extraction,
not for ranking (Q2).

## 7. Examples (`examples.json`)

**Checked by `scripts/r3_p3_examples_check.py`:**
- 22 examples and 35 example sources, with **0 mismatches**: passages, context located before the
  passage, titles, stored dates, every fact span at its stated origin, and every claim span.
- The check also records exact offsets in `examples-offsets.json`.
- Two schema length findings (X20, X21) are listed as T14.

| # | Case | Decisions covered | Expected result | AI labels (A / B, provisional) |
|---|---|---|---|---|
| X1 | C17 | 1 | contradicted: 77% [76.5, 77.5] vs 84%, both doses; the one-dose 84% is not comparable | contradicted / contradicted |
| X2 | C48 | 1, 4 | without context: insufficient (no year); **with the heading "Global temperature in 2024": contradicted** (1.29 vs 1.46 °C, same baseline) | contradicted / contradicted |
| X3 | C50 | 1 | contradicted: about 8 in [7, 9] vs about 20 in [19, 21] | contradicted / contradicted |
| X4 | C12 | 1 | contested, change over time: 2024 1.23 m > 1.2 m; 2025 1.13 m | contested / contested |
| X5 | C13 | 1 | **insufficient**: [10.55, 10.65] vs [10.6, 10.8] not established | contradicted / contradicted |
| X6 | C15 | 3 | contradicted via #21 "cannot"; #22 "wrongly thought" and "misconceptions" are context | contradicted / contradicted |
| X7 | C19 | 2, 4 | contradicted with the subject from the title "M-PESA" (2007 vs 2005); the context names no subject | contradicted / contradicted |
| X8 | C39 | 1 | contradicted: 2007 vs 2001 | contradicted / contradicted |
| X9 | C32, C37 | 1, 2 | both contradicted (rank 3 vs 1; cardinality 2 vs 1); the C32 subject comes from "Economy of Kenya" | contradicted / contradicted |
| X10 | C02 | 1 | supported (#1, 95% ⊆); #4 "approximately 94%" not established; the deaths figures are not comparable | contested / contested |
| X11 | C38 | 2 | insufficient: 2016 vs 2022 | insufficient / insufficient |
| X12 | C07 | 1, 2 | supported (#27, 47 = 47); #25/#26 not comparable (headline title; "countries and territories"; undated) | **contested / supported** |
| X13 | C51 | 1 | contradicted: 17.6 → 13.6 → 10.9, a decreasing series | contradicted / contradicted |
| X14 | C03 | 1 | contested: 5 vs 6 species; Python does not choose | **contested / supported** |
| X15 | constructed | 1 | insufficient: % vs percentage points | none |
| X16 | C14 | 1, 2 | supported (#21, 44.2 m ⊆ (44, ∞), cumulative); #22's lower 43.2 m is shown as "undated cumulative, may have grown"; the "HIV/AIDS" title cannot supply a subject | **contested / supported** |
| X17 | C26 | 2, 4 | contradicted: 5.5 m vs more than 10 m. The measure "Internet users" comes from the infobox-label heading (origin context); the subject Rwanda from "Telecommunications in Rwanda" | contradicted / contradicted |
| X18 | C21 | 3, 4 | supported by a reported study finding, BUT the dispute three sentences later is invisible to heading-plus-previous context. Shown as a limitation (Q6) | **insufficient / supported** |
| X19 | C31 | 4.5 | insufficient: "include" is non-exhaustive; "dominant trade partner" ≠ "main export destination" | **contested / supported** |
| X20 | C46 | 4.6 | contested, change over time: as of 2022 tied (2016, 2020); as of 2025, 2024 warmest | contested / contested |
| X21 | C22 | 4.5 | insufficient: absence from "expanded to …" proves nothing | insufficient / insufficient |
| X22 | C50, C48 | 5 | invariant: byte-identical output for the same input after any predecessor, in the chosen mode | n/a |

- All 5 cases of review group 1 (C03, C07, C14, C21, C31) and all 3 of group 2 (C02, C22, C46) are
  covered.
- **Agreement with the AI labels is not a goal.**
  - The rules decide; X5, X18 and X19 differ from at least one label.
  - Nothing here resolves a disagreement: the human-reviewed set will decide.

## 8. Test plan

**Each layer has its own data and metric. No layer is tuned on unreviewed labels.**

**1. Retrieval** (already separable: `scripts/r3_context_probe.py`)
- **Metric:** the labelled passage is among the passages sent to extraction, with and without
  context. Reported per label set.
- **Cost:** the number of classifier calls it causes.

**2. Extraction** (model only; no comparison code)
- **Gold records:**
  - for the 178 labelled passages plus as many ranked distractors;
  - written by a human, not the comparison-rule author, and reviewed by the PO on a sample.
- **Metrics per field:** span exact match; origin correct (passage / context / title); parsed
  number, unit, interval and period correct; stance; `about`; verbatim-rejection rate;
  invalid-output rate.
- **Also counted:** claim-copy rate (rejected spans equal to claim text) and binding errors
  (verbatim spans paired across clauses, such as the C17 probe case). These are the two failures
  the probe showed.
- **Context A/B:** every passage with and without context.
- **Determinism:** every passage in two orders and two processes, in the chosen isolation mode.
  Outputs must be byte-identical.

**3. Comparison** (pure Python; no model; runs in the normal pytest suite)
- **Coverage:** unit tests for every rule in §4 and every abstention in §5.
- **Fixtures:** the 22 examples, with their records as input and their results as expected output.
- **Invariants:**
  - a failed gate never yields supports or contradicts;
  - comparable conflicting facts always yield contested, with all figures listed;
  - every result carries the provenance of every span it used;
  - context and metadata spans are never rendered as quotations.

**4. Oracle split**
- Run the comparison on gold records and on extracted records.
- Errors present with gold records are comparison errors; additional ones are extraction errors.

**5. End to end**
- **Only on human-reviewed cases** (`human_review/labels.json`, `status: reviewed`). The AI label
  sets are reported separately, for reference only.
- **Reported:**
  - claim level and source level, each with its denominator;
  - coverage (the share not abstained);
  - precision of supports and of contradicts;
  - the distribution of abstention reasons.

**6. Discipline**
- Rules and tables are frozen before the end-to-end run.
- Every later change is logged and re-measured on reviewed cases not used to make it.

**7. Resources**
- Memory watchdog: stop below 600 MB available, or if the worker exceeds 2.0 GB.
- Time and peak working set are recorded per run.

## 9. Runtime and memory on the 8 GB CPU-only machine

**Measured rates:**

| Quantity | Measured value |
|---|---|
| Prompt evaluation | 72 tokens/s |
| Generation | 7.7 tokens/s |
| Worker peak working set | 1.80–1.83 GB |
| MiniLM worker | 124 MB |
| Main process | about 52 MB |

**Measured with the tokenizer:**

| Text | Tokens |
|---|---|
| Draft system prompt (revision 2), the clean prefix | 461 |
| Rest of the prompt with context, C48 (a long passage) | 208 |
| Expected outputs | 62 (one fact), 131 (two), 183 (three) |
| Worst case | 462 |

**Estimates.** These assume 6 calls per claim (measured mean 5.8): 2 "not about", 3 with one fact
and 1 with two facts.

| | `prefix` mode (recommended) | `reset` mode | Today (measured median wall time per case) |
|---|---|---|---|
| Clean prefix, once per worker start (461 tokens) | about 6.4 s | none | |
| Prompt per call (claim + context + passage, about 130–210 tokens; full prompt about 590–670 under `reset`) | about 1.8–2.9 s | about 8.2–9.3 s | |
| Output per claim | about 44 s | about 44 s | |
| Claim record | about 10 s | about 12 s | |
| **Model time per claim** | **about 68 s** | **about 109 s** | 63–86 s |
| Worst case per call (462 output tokens) | about 63 s | about 69 s | |

**Memory:**
- No change from today: one 1.8 GB worker, the 124 MB MiniLM worker and the main process, about
  2.0 GB resident in total.
- The clean prefix adds nothing measurable (1,823 MB peak). `save_state` would add about 0.4 GB and
  is rejected.
- With other applications open, the measured minimum available memory was 617–1,271 MB.
- Context makes ranking embed longer texts: more MiniLM time, *estimated* up to about 2× for
  ranking, with no memory change.

**No larger model and no new package is needed.**

## 10. Technical conflicts found

| # | Conflict | Consequence |
|---|---|---|
| T1 | The backend builds grammars with `json.dumps(schema, sort_keys=True)`, so properties come out alphabetically. | P3 needs an order-preserving grammar build. This is a small backend change, to be made with the P3 build. |
| T2 | `save_state` copies the whole context state: measured unsafe on 8 GB. The `prefix` mode relies on llama-cpp-python internals: the writable `n_tokens` and prefix matching followed by `kv_cache_seq_rm`. | Pin the library version, and add a startup determinism self-check. If that check fails, fall back to `reset`. |
| T3 | Isolation modes agree on only 5/14 outputs. | Every R3 number so far was measured under `reuse`. Under any new mode, results must be measured again; they cannot be compared directly with history. |
| T4 | Adopting isolation for **today's** classifier would change today's verdicts, and you asked that production inference not be changed on this experiment alone. | Isolation should arrive with P3, or by its own PO decision. |
| T5 | Integer precision is ambiguous: is "2,000" exact or rounded? | The rounded reading can make an exact count "not established", so it abstains more often (Q3). |
| T6 | Reporting attributions are everywhere ("according to NOAA"). If they counted as beliefs, almost all evidence would become context. | A fixed list of belief and opinion verbs, separate from reporting verbs. The boundary cases need review. |
| T7 | Decision 3 against sources that label a belief as mistaken in their own voice ("misconceptions …, such as the belief that"). | Default: context, flagged (Q1). |
| T8 | Disputes often come **after** the passage. In C21, the "contested in a 2019 paper" sentence is 3 sentences later. | Heading-plus-previous context cannot see it (Q6). |
| T9 | The sentence splitter keeps citation markers ("[23] There are …") and merges sentences across ".[5]". | The "previous sentence" can contain several sentences. Spans are still exact. |
| T10 | Page leads start with boilerplate ("From Wikipedia, the free encyclopedia", "Key facts", "Attachments"). | The title lead check must skip known boilerplate lines. |
| T11 | The current classifier's `reason` and `quote` have no `maxLength`. | Unbounded outputs and truncation (C48). P3 avoids this; the current classifier keeps the risk until replaced. |
| T12 | The human-reviewed set is empty. | The end-to-end P3 evaluation cannot start until reviewed cases exist. Extraction gold records also need a human annotator. |
| **T13** | **Passage segmentation drops text (measured, `context/README.md`).** `passages()` splits at every `.`, decimal points included, merges short fragments, and **never matches a line without `.`, `!` or `?` at its end**. 9.0% of the non-space text in the 25 sources used by the cases is in no passage. 6 of 178 labelled passages are invisible and 9 are under 80% covered, including C26, C32 and C14. | **3 of the 10 "retrieval/ranking" misses in the post-validation analysis are segmentation failures.** No ranking or context can recover them. A segmentation fix (line-aware for infobox lines and hard-wrapped text, decimal-aware) is a prerequisite for P3 on infobox-heavy pages (Q11). |
| **T15** | **Extraction reliability with the 1.5B model is the main risk (probe, `context/README.md`).** It copied claim text in 34 of 37 rejected spans; usable facts in 1–3 of 8 passages; one cross-clause misbinding that verbatim checks alone would accept. | Claim-blind prompts and span binding are now in the design. Their effect is **not yet measured**: the extraction spike must measure it before any comparison code is written. If extraction stays weak, P3 abstains on most claims: safe, but of little use. |
| T14 | Some legitimate spans exceed the schema limits: a 96-character list value (X21), an 87-character attribution qualifier (X20). | The grammar would cut them to a prefix. Lists and attributions need their own representation (Q10). |

## 11. Unresolved questions

1. **(Decision 3)** Does a source's own label of a belief as mistaken ("wrongly thought",
   "misconceptions … such as the belief that X") count as an explicit correction? The current
   default is no: context, flagged.
2. **(Decision 4)** Use context for ranking? **Recommended: no.** Measured: no net retrieval gain,
   with 3–6 gained and 4–6 lost, and up to 5% more calls. Use it for extraction only.
3. **(Decision 1)** Are integers with trailing zeros rounded ("579 000" → ±500), or exact?
4. **(Decision 2)** Should titles of the form "X and Y" / "X/Y" that name one topic (HIV/AIDS) be
   allowed? Only with a curated alias list, which would need maintenance.
5. **Cumulative totals** never decrease (§4.5, C14): accept as a rule?
6. **Disputes after the passage** (C21): scan the same section for dispute markers ("contested",
   "disputed", "criticised", "however … findings") and attach them as context? This goes beyond
   decision 4.
7. **Isolation mode:** `prefix` (recommended) or `reset`? Either way, it should be adopted only
   with P3 (T4).
8. **The current classifier:** bound `reason` and `quote` with `maxLength` now, which changes
   production outputs? Or leave it until P3 replaces it?
9. **The first spike:** an extraction-only run on the 178 labelled passages (test plan step 2), in
   the chosen isolation mode, with a human writing the gold records. Who writes the gold records?
10. **Lists and attributions in the schema:** add a list field with an explicit exhaustive /
    non-exhaustive flag, and a separate `attribution` field ("according to NOAA's annual report"),
    instead of over-long `value` and `qualifiers`?
11. **Segmentation (T13):** fix passage segmentation first, as its own small change measured by
    passage coverage? It changes which passages the current R3 judges, so it needs its own PO
    decision and a re-measurement.
