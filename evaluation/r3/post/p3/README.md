# P3: structured evidence extraction, design revision 3 (2026-11-29)

**Design only. P3 is not authorised for implementation.**
- **Revision 3** applies the PO's eleven decisions of 2026-11-29 (section 0), the splitter findings
  and the human gold-benchmark method.
- **Revision 2** applied the six decisions of 2026-11-28 (commit `13fc1e8`); revision 1 is commit
  `0809ed2`.
- **The only product change** in this round is the passage-splitter fix, authorised separately and
  reported in `../splitter/README.md`.

## 0. Revision 3: the PO's eleven decisions

| # | PO decision (2026-11-29) | Design change | Where |
|---|---|---|---|
| 1 | "Wrongly thought" and similar are source **characterizations**, not corrections | `characterization` is its own field. The fact stays a `reported_belief` (context). Only a separate clause in the source's voice is a `correction`. | §4.3, schema v3 |
| 2 | Context for **extraction only**, not ranking | Ranking stays on the passage text alone. | §4.4 |
| 3 | Round numbers have **unknown precision** unless the source says so | No rounding is inferred from trailing zeros. Unknown precision allows only exact equality or a stated comparator; otherwise the result is "not established". | §4.1 |
| 4 | **Maintained aliases** for single-topic titles (HIV/AIDS); no generic "/" or "and" | An explicit alias table (`benchmark/aliases.json`, proposed, needs PO approval), with origin `metadata:alias`. | §4.2 |
| 5 | Later cumulative totals support thresholds **only when metric, definition, scope and cumulative nature are compatible and revisions do not invalidate the inference; reporting dates kept** | The cumulative rule now has explicit compatibility conditions, plus a revision guard. The reporting date is always shown. | §4.5 |
| 6 | Search the **whole relevant section** for later disputes or qualifications; bounded; exact offsets | A section scan, bounded by the surrounding headings and a character cap. Matches become `context:section` notes with offsets. | §4.4 |
| 7 | **Cut-back isolation**, pinned library, startup self-check, full-reset fallback; never silently reuse an unverified state | Selected: the `prefix` mode. The self-check failure path is defined. | §6 |
| 8 | Hard **300-token** ceiling for the current classifier; over the limit = invalid/unverified, never a truncated accepted verdict | Recorded here. **Not applied in this round** (only the splitter was authorised); see §10 T16 for today's behaviour. | §10 |
| 9 | **Human-authored gold**, PO-approved; model output never its own gold | `benchmark/`: 15 blank templates, a validator, and no filled answers. | §8, `benchmark/` |
| 10 | Structured **list-item** and **attribution** fields; reported beliefs vs attributed statements vs corrections | Schema v3: `items`, `list_cue`, `attribution`, `statement_type` (6 values), `corrects`. | §3, schema v3 |
| 11 | **Fix the splitter first** | Done, measured, and committed separately. | `../splitter/README.md`, §10 T13 |

| File | Contents |
|---|---|
| `benchmark/` | decision 9: blank gold-extraction templates (15 examples, 17 passages), a passage view, the proposed alias table |
| `schema.json` | the model output schemas, the provenance record and the fields Python parses (version 3) |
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
source ─► segments (fixed splitter: every character classified) ─► passages (P2: reference lists
             excluded) ─► ranking (MiniLM + keywords, on passage text only; decision 2)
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

**Model output per passage (schema v3):**
- `about` (yes/no);
- up to 3 facts, each with:
  - `entity`, `measure`, `value`, `period`, `qualifiers` (up to 3);
  - `items` (up to 8 list items) and `list_cue`;
  - `statement_type`: asserted, negated, attributed_statement, reported_belief, correction or
    hypothetical;
  - `attribution`, `characterization`, `negation_cue` and `corrects`.
- **Length limits:** enforced by the grammar.

**Output size (measured** with the tokenizer, fields filled to their limits with real source text):

| Facts | Worst case | Typical |
|---|---|---|
| 1 | 280–332 tokens | 95 tokens (empty fields still cost tokens) |
| 2 | 559–654 tokens | |
| 3 | 846–986 tokens | |

Revision 2's smaller schema had a worst case of 462 tokens. The `max_tokens` setting is question
Q-R3-1.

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

**Precision step:** the place value of the last digit written, when it is known.
- "77%" → 1; "10.6 million" → 0.1 million; "1.13 million" → 0.01 million.
- **Integers ending in zeros have UNKNOWN precision** ("579 000", "2,000"), unless the source states
  it. *PO decision 3, revision 3.*
  - Such a value matches only by exact equality, or against a stated comparator. For example,
    "more than 500 000" is established by 579 000, whatever its rounding.
  - Any other comparison is **not established**.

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

**Maintained aliases (PO decision 4, revision 3):**
- A title that fails rule 2 may still supply a subject through an **explicit entry** in the alias
  table: `benchmark/aliases.json`, **proposed**; each entry needs PO approval.
- The entries so far: "HIV/AIDS - Wikipedia" → HIV/AIDS, HIV or AIDS; "HIV and AIDS" → HIV or AIDS.
- The origin is `metadata:alias`, with the entry recorded.
- There is no generic permission for "/" or "and". Rules 3–5 still apply.

### 4.3 Beliefs, reports and corrections (decision 3)

Revision 3 (decisions 1 and 10) uses schema v3 `statement_type`:

| Form in the source | `statement_type` and fields | Used for |
|---|---|---|
| The source's own statement, "People cannot become infected … kissing" | `asserted` / `negated` (needs a verbatim `negation_cue`: cannot, not, never, no …) | comparison |
| A named party's statement or report: "According to NOAA …", "WHO estimates …", "the result of the paper was that …" | `attributed_statement`, with `attribution` = the verbatim name | comparison, with the attribution shown; subject to section qualifications (§4.4) |
| A belief or opinion: "some … thought", "believed", "is said to" | `reported_belief`, `attribution` = who | **context only** |
| A belief the source characterizes: "**wrongly** thought", "**misconceptions** …, such as the belief that …" | `reported_belief`, with `characterization` = "wrongly" / "misconceptions" | **context only.** Displayed as "the source calls this belief mistaken". **Never a correction by itself** (decision 1). |
| An explicit correction: a separate clause in the source's voice stating the proposition is false or true ("HIV is not transmitted by kissing") | `correction` (or asserted/negated), with `corrects` = the verbatim belief, if stated | comparison, as **its own fact** |
| Hypothetical, conditional or projected | `hypothetical` | context |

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

**Use (decision 2, revision 3): extraction only.** Ranking uses the passage text alone, because
context-aware ranking gave no net gain (§6).

**Section scan (decision 6, revision 3):**
- **The section:** the text between the nearest heading above the passage and the next heading
  below it, as classified by the fixed splitter. It is capped at 6,000 characters on each side of
  the passage; a larger section is scanned only within that window, and the cap is reported.
- **Python searches it for qualification markers** from a fixed list: contested, disputed,
  criticised/criticized, challenged, retracted, corrected, revised, refuted, flawed, "however …
  (finding|result|study|estimate)", "has been questioned".
- **A match** is attached to every fact from that section as a `context:section` note, with exact
  offsets. Example: C21 "However, these findings … have been contested in a 2019 paper".
- **Effect:** a qualified `attributed_statement` or finding **cannot support or contradict on its
  own**. The result is "supported/contradicted by a finding that the same section reports as
  disputed", and it is shown as **contested within source**.
- **The model is not involved;** the scan is deterministic.
- *Recall risk:* the marker list may miss disputes worded differently. Measured in the spike,
  against human gold `section_qualifications`.

### 4.5 Other gates

| Gate | Rule |
|---|---|
| Measure / definition | Content-word overlap of at least 0.5 after the fixed synonym groups, and no pair from the fixed conflict table: one / both doses; cases / deaths; infection / disease; users / subscriptions; 20th-century / pre-industrial baseline; countries / countries and territories; trade partner / export destination. |
| Unit | Same unit or a fixed-table conversion. Never % against percentage points, never currencies. |
| Period | **Specific claim year:** needs the same year or an overlapping range. **Generic rate claim ("a year"):** any stated single year is comparable and reported; different years across sources = change over time. **Present-tense claim:** needs "to date", "as of" or "currently" plus a known date (the source date or the latest year in the passage). |
| Cumulative totals (decision 5, revision 3) | A later cumulative total may support a threshold claim ("more than X deaths") only when **all** of these hold: the same metric and definition (deaths vs lives claimed via the synonym table; never deaths vs cases); the same scope (worldwide vs worldwide); both are explicitly cumulative ("to date", "cumulative since", "total … since", "in total"); and **no revision guard fires**, meaning no source in the evidence set gives a later-dated cumulative value **below** an earlier one for the same metric. If the guard fires, a revised series cannot be assumed monotonic, so the result is **contested** with all values and dates shown. The **reporting date** of each value (source date or latest year stated) is always shown. A lower value of unknown date never contradicts; it is shown as "reported earlier or undated; may have grown since". |
| Lists (schema v3 `items`, `list_cue`) | Completeness comes from `list_cue` via a fixed table: "only", "all", "exactly" → complete; "include", "such as", "expanded to", "among", or no cue → not complete. Absence from an incomplete list never contradicts. Absence from a complete list contradicts only if the gates pass for the list as a whole. |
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
14. **Isolation self-check failed**, or a full reset failed (§6): no verdicts are produced at all.
15. **Unknown precision** (round integers, decision 3): no exact equality and no stated
    comparator, so the result is "not established".
16. **Section qualification** (decision 6): the bounded section disputes or qualifies the finding.
    The result is contested within the source; it never supports or contradicts on its own.
17. **Cumulative inference not allowed** (decision 5): the metric, definition, scope or cumulative
    nature differ, or the revision guard fires.
18. **Subject from a title that is neither single-subject nor in the approved alias table**
    (decision 4).
19. **Output over the token limit:** invalid, so unverified; never a truncated verdict
    (decision 8, applied to P3 by design).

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
- **Decided (PO decision 7, revision 3): `prefix` (cut-back) isolation.** It is the fastest, adds no
  memory, and its state is identical by construction.
  - **Pinned:** llama-cpp-python 0.3.38. The mode relies on the writable `n_tokens` and on prefix
    matching followed by `kv_cache_seq_rm` (T2).
  - **Startup self-check:**
    - at worker start, after the clean prefix is evaluated, a fixed probe call runs twice from the
      clean prefix;
    - its outputs must be byte-identical to each other, and to the stored expected output for this
      machine, model file and library version.
  - **Fallback:** if the check fails, the worker switches to full `reset`, runs the same check
    again, and reports the switch.
  - **If `reset` also fails:** no verdicts at all (abstention 14).
  - **Never silently reuse an unverified state:**
    - before every call, the worker verifies `n_tokens` = the prefix length and that the cached
      token prefix equals the stored prefix tokens;
    - on any mismatch, it resets fully before the call and logs it;
    - production `reuse` mode is not used by P3.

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

**0. Segmentation** (pure Python; in the pytest suite since the splitter fix)
- **Coverage invariant:** every non-whitespace character is classified as text, heading, markup or
  reference.
- **Offsets:** every passage's text equals the document at its offsets.
- **Coverage:** these run on edge cases, on 300 generated documents, and on the 26-source snapshot
  when it is present.

**1. Retrieval** (separable: `scripts/r3_splitter_retrieval.py`, `scripts/r3_context_probe.py`)
- **Metric:** the labelled passage is among the passages sent to extraction. Reported per label
  set.
- **Cost:** the number of classifier calls it causes.

**2. Extraction** (model only; no comparison code)
- **Gold records (PO decision 9, revision 3):**
  - **Human-authored, and approved by the PO record by record.** Claude- or model-generated output
    never serves as gold.
  - **First set:** the 15 examples (17 passages) in `benchmark/`, which are blank templates with
    passages and context at exact offsets.
  - **Validation:** `scripts/r3_gold_check.py` validates form and provenance only.
  - **Later:** the 178 labelled passages plus ranked distractors, with the same tooling, once the
    method is approved.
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

**Estimates, revision 2 schema** (kept for comparison). These assume 6 calls per claim (measured
mean 5.8): 2 "not about", 3 with one fact and 1 with two facts.

| | `prefix` mode (decided) | `reset` mode | Today (measured median wall time per case) |
|---|---|---|---|
| Clean prefix, once per worker start (461 tokens) | about 6.4 s | none | |
| Prompt per call (claim + context + passage, about 130–210 tokens; full prompt about 590–670 under `reset`) | about 1.8–2.9 s | about 8.2–9.3 s | |
| Output per claim | about 44 s | about 44 s | |
| Claim record | about 10 s | about 12 s | |
| **Model time per claim** | **about 68 s** | **about 109 s** | 63–86 s |
| Worst case per call (462 output tokens) | about 63 s | about 69 s | |

**Estimates, revision 3 schema (v3).**
- **Inputs:** the typical one-fact output is 95 tokens (measured); a two-fact output is about 175
  (*estimate*).
- **The v3 system prompt is not yet written.** It is *estimated* at about 600 tokens, because it
  has more field definitions.

| | `prefix` (decided) | `reset` (fallback) |
|---|---|---|
| Clean prefix, once per worker start (≈600 tokens) | ≈8 s | none |
| Prompt per call | ≈1.8–2.9 s | ≈10–11 s |
| Output per claim (2×12 + 3×95 + 175 ≈ 484 tokens) | ≈63 s | ≈63 s |
| Claim record | ≈12 s | ≈14 s |
| **Model time per claim** | **≈89 s** | **≈140 s** |
| Worst case per call: 3 facts at limits, 846–986 tokens (measured size) | ≈110–130 s | ≈120–140 s |

- **Calls per claim with the fixed splitter:** see `../splitter/README.md`. The number of
  candidates changed slightly.
- **The section scan** is Python only: negligible.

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
| T16 | **Decision 8 (300-token hard ceiling for the current classifier) is not applied in this round.** Today's classifier already stops at **200** tokens (`max_tokens=200`). Output cut off at the limit is invalid JSON: it is rejected by validation, counted as an unusable model judgement, and the passage is recorded as "context (relation not judged)". A truncated verdict is never accepted. Raising the limit to 300 changes outputs: C48 call 1 under `reset` then completes as "context" (measured). | The behaviour is already "invalid, so unverified". The **300** value needs the PO's go-ahead as a production change (Q-R3-2). |
| T17 | Schema v3's list and attribution fields push the worst-case output to 846–986 tokens for 3 facts (measured). | Either cap the facts per call at 2 (worst case 559–654 tokens), or set `max_tokens` to about 1,000 and accept about 2 minutes for a worst-case call (Q-R3-1). |
| **T13 (RESOLVED 2026-11-29)** | **Passage segmentation dropped text (measured, `context/README.md`).** Fixed by the separately authorised splitter change: 100% of characters are now classified, and all 15 affected labelled passages are recovered (`../splitter/README.md`). The original finding follows. | `passages()` splits at every `.`, decimal points included, merges short fragments, and **never matches a line without `.`, `!` or `?` at its end**. 9.0% of the non-space text in the 25 sources used by the cases is in no passage. 6 of 178 labelled passages are invisible and 9 are under 80% covered, including C26, C32 and C14. | **3 of the 10 "retrieval/ranking" misses in the post-validation analysis are segmentation failures.** No ranking or context can recover them. A segmentation fix (line-aware for infobox lines and hard-wrapped text, decimal-aware) is a prerequisite for P3 on infobox-heavy pages (Q11). |
| **T15** | **Extraction reliability with the 1.5B model is the main risk (probe, `context/README.md`).** It copied claim text in 34 of 37 rejected spans; usable facts in 1–3 of 8 passages; one cross-clause misbinding that verbatim checks alone would accept. | Claim-blind prompts and span binding are now in the design. Their effect is **not yet measured**: the extraction spike must measure it before any comparison code is written. If extraction stays weak, P3 abstains on most claims: safe, but of little use. |
| T14 | Some legitimate spans exceed the schema limits: a 96-character list value (X21), an 87-character attribution qualifier (X20). | The grammar would cut them to a prefix. Lists and attributions need their own representation (Q10). |

## 11. Unresolved questions (revision 3)

The eleven questions of revision 2 were decided by the PO on 2026-11-29 (section 0). Open now:
- **Q-R3-1 (T17):** cap facts per call at 2, or allow 3 with `max_tokens` about 1,000? This is a
  resource versus recall trade-off. Trend series such as C51 need 3 values.
- **Q-R3-2 (T16):** apply the 300-token ceiling to today's classifier now? It changes production
  outputs; for example C48 call 1 completes instead of being unusable.
- **Q-R3-3:** approve the proposed alias table entries (`benchmark/aliases.json`)?
- **Q-R3-4:** who annotates the 15 gold templates? The PO approves each one. Should the set grow to
  the 178 labelled passages after the first round?
- **Q-R3-5:** the section-scan marker list (§4.4) is fixed in advance. Should it be extended only
  after the gold `section_qualifications` show misses?
- **Q-R3-6 (splitter):** three residual false merges, of list items without bullets ending in ","
  or of a table cell with code. Leave them, or treat lines ending in "," inside a list block as
  items? See `../splitter/README.md`.

### Revision 2 questions (decided 2026-11-29; kept for the record)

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
