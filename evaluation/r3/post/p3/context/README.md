# Passage context: heading and previous sentence (PO decision 4, 2026-11-28)

**Question:** does attaching the section heading and the immediately preceding sentence to an
evidence passage improve **retrieval**, **extraction**, or both?

**Experiment only. Nothing in the product changed.** The original passage and its offsets were never
modified. Context was used only as extra ranking text, or shown to the model as separate,
non-quotable input.

## 1. Retrieval (`scripts/r3_context_probe.py`, MiniLM only; `retrieval-probe.json`)

**Method:**
- Every labelled (case, source) pair of both AI annotators, ranked with the production
  `rank_passages`.
- The P2 passage set, scored with four texts: the passage only (today), heading + passage,
  previous + passage, and both + passage.
- **Found** means a ranked passage overlaps the labelled passage. The labels only define what to
  look for, and no rule was changed after seeing them.
- **Context rules,** fixed before measuring:
  - **heading:** the nearest line above that is followed by "[edit]", or a line of at most 80
    characters that does not end in `.`, `,` or `;` and is followed by text;
  - **previous:** the passage just before.

**Results (measured):**

| Ranking text | A: labelled passages found (87) | A: "contradicts" pairs found (39) | B: labelled passages found (91) | Classifier calls, all 58 cases |
|---|---|---|---|---|
| Passage only (today) | 67 | 29 | 70 | 360 |
| + heading | 66 | 30 | 67 | 369 |
| + previous sentence | 67 | 28 | 69 | 375 |
| + both | 65 | 28 | 68 | 378 |

**Gains and losses** (under annotator A's labels):

| Ranking text | Gained | Lost |
|---|---|---|
| + heading | C07#25, C15#22, C22#7 | C04#4, C12#5, C30#9, C30#10 |
| + previous | C02#27, C15#22, C21#7, C22#7, C35#11, C37#19 | C03#4, C08#1, C08#26, C12#5, C51#18, C53#24 |
| + both | C02#27, C15#22, C22#7, C35#11 | C03#3, C03#4, C08#1, C30#9, C51#18, C53#24 |

**The 10 contradiction pairs** the post-validation analysis classed as retrieval misses:

| Pair | Found with context? | Why |
|---|---|---|
| C07#25 | heading only ("WHO malaria-free certification") | |
| C15#22 | all three context variants ("Misconceptions" heading) | |
| C48#16 | **already found without context** | The splitter merges this sentence into a larger passage with the "According to …" sentence. It was never a true retrieval miss; the earlier classification came from comparing exact sentences. |
| C19#7 | no, in any mode | |
| C07#26, C24#9, C31#11 | no | |
| **C14#22, C26#23, C32#12** | no, and cannot be | **Segmentation:** the labelled text is in no passage at all (section 3) |

**Conclusion for retrieval: no net improvement.**
- Context changes *which* passages are found: 3–6 gained and 4–6 lost per variant. Up to 5% more
  classifier calls.
- Not recommended for ranking on this evidence (question Q2).

## 2. Extraction

### 2.1 What the context contains (measured, deterministic; annotator A's 87 pairs)

**Year:**
- In 14 pairs, a year in the claim is missing from the labelled passage.
- The heading or previous sentence contains it in **4**: C02#27, C09#25, C09#26, C48#16.

**Name:**
- In 42 pairs, a capitalised name in the claim is missing from the passage.
- The context **or the page title** contains it in 29.
- This is an upper bound: it uses a plain title match, not the stricter single-subject rule of
  decision 2.

### 2.2 Extraction probe (`scripts/r3_extraction_probe.py`; `extraction-probe.json`)

**What this is:** one draft prompt (`../prompt-draft.txt`) on 8 passages, each with and without
context. It is **not an accuracy measurement**, and no rule was set from it.

**Set-up:**
- qwen2.5-1.5b with the production load parameters; `reset` before every call; temperature 0.
- The schema v2 grammar, built order-preserving; `max_tokens` 512.
- The passages: C48#16, C19#7, C26#23, C14#22, C32#12 and C07#25, plus the controls C17#6 and
  C50#15.
- The labelled passage text is given directly, which bypasses segmentation.
- **Context:** the hand-verified sentence-level context from `../examples.json` where it exists
  (C48, C19, C26, C14); otherwise the probe's heuristic context.
- **Span origins:** Python searches the context only when the model was shown it.

**Results (measured):**

| | Without context | With context |
|---|---|---|
| Valid JSON (`finish_reason` stop) | 8/8 | 8/8 |
| Facts returned | 10 | 13 |
| Facts whose value is found in the passage | 6 | 9 |
| Spans rejected by the verbatim check | 20 | 17 |
| **…of which copied from the claim, not the passage** | **19** | **15** |
| Spans taken from context | n/a | 6 |
| Passages with at least one usable fact (value from the passage + measure verified) | 3 / 8 | 1 / 8 |
| Output tokens (mean) / seconds per call (mean) | 78 / 18.6 | 100 / 23.4 |
| Prompt tokens | 507–669 (both) | |

Peak working set 1,868 MB; lowest available memory 1,244 MB.

**Per passage:**

| Pair | Without context | With context |
|---|---|---|
| C48#16 | Value copied from the claim ("1.46°C"), rejected: no usable fact, so it abstains | The period "2024" now comes from the heading (origin context:heading), but the value is still the claim's: no usable fact |
| C19#7 | The right value "2007", but no measure | "2007" plus "March"; still no measure, so it would abstain |
| C26#23 | "5.5 million" and "Mid-2025" from the passage; the measure "internet users" copied from the claim and rejected | the same; the infobox label "Internet users:" was available in context but not used |
| C32#12 | the value "492 thousand tons", not the decisive rank "3rd largest" | the period "2018" from the heading |
| C07#25 | "47" copied from the claim, rejected | the right value "39 countries and territories" |
| C14#22 | usable | usable, unchanged |
| C50#15 | usable ("about 8 inches", "rose") | value with the parenthetical conversion; the measure "rise" was not verbatim, so rejected |
| **C17#6** | **value "84%" + measure "received both doses": both verbatim, but from different clauses (84% is the ONE-dose figure)** | measure empty: it would abstain |

**What the probe shows:**
1. **Context reaches extraction.** It supplied periods in 2 cases: C48 from the heading, C32 from an
   infobox heading.
2. **But extraction itself is the weak point.** The 1.5B model mostly copied the claim's own words,
   in 34 of 37 rejected spans. Verbatim verification blocked every one, so none would have entered
   as evidence, but usable facts were rare.
3. **Misbinding is the dangerous failure (C17).** Both spans are verbatim, so verification passes,
   yet the value belongs to a different clause. Without a binding check this would be a **false
   support**.

**Design changes made because of this probe** (see `../README.md`, §4.5 and §5):
- **(a) Claim-blind extraction:** the extractor is shown the claim's subject and measure only, never
  its value or year. That removes the main copying target.
- **(b) A mandatory span-binding check:** the value, measure, period and qualifiers must lie in the
  same clause of the passage. On top of that, a qualifier sweep: conflict-table words within the
  value's clause are added to the qualifiers.

**Answer to the PO's question:**
- **Retrieval:** context gives no net improvement.
- **Extraction:** context can supply missing periods. Whether that turns into usable facts depends
  on fixing extraction itself, with (a) and (b), and must be measured in the extraction spike with
  gold records.

## 3. Segmentation finding (measured; affects retrieval more than context does)

**How `passages()` splits text:**
- It splits at every `.`, `!` or `?`, **decimal points included**. "2.32 Fahrenheit" becomes "… 2."
  + "32 Fahrenheit (1." + …
- It then merges short fragments within a line, which hides the error for prose.
- Its regular expression only matches text that **ends** with `.`, `!` or `?` (or the end of the
  document). A line ending in `;`, `)`, a citation marker or nothing at all **never becomes a
  passage**. That is exactly what infobox lines and hard-wrapped text look like.

**Measured over the 25 sources used by the 58 cases:**
- **9.0%** of the non-space text is in no passage.
- Of the 178 labelled passages (A and B), **6 are in no passage at all**: C23 (A), C26 (A and B),
  C32 (A and B) and C45 (B).
- **9 are under 80% covered:** C08 (A, B), C14 (A, 6%), C23 (B, 8%), C24 (B), C38 (A and B, both
  sources).

**The heading heuristic shares this weakness.** A hard-wrapped prose line, or an infobox line with
no final punctuation, can be taken for a heading. That happened for C07#26, C24#9, C26#23 and
C31#11.

**Consequence:** segmentation is a prerequisite for retrieval on infobox-heavy and hard-wrapped
pages. Context cannot compensate for it. It is a separate change from P3 (question Q11).
