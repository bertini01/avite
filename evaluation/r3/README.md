# R3 validation on real sources (2026-11-28)

The goal is to measure how well R3 evidence extraction and comparison work on real public pages,
with expected answers that were **not** produced by Avite.

> **Label status.** All labels here were written by two AI annotators working independently. They
> are **not** human-validated, so the metrics below are agreement with AI-proposed labels, not
> independent validation. 41 cases are queued for Product Owner review (`review_queue.json`). Both
> annotators' original labels are kept unchanged, including the 5 cases where they disagree.

## 1. Dataset

| | |
|---|---|
| Claims | 58 (`cases_proposed.json`) |
| Sources | 26 real pages: 15 Wikipedia, 6 WHO, CDC, Python docs, NASA, NOAA climate.gov, ReliefWeb (`manifest.json`). A 27th, Wikipedia "Climate change", was refused as too large and is not used. |
| Subjects | public health 18, environment 13, technology 12, economics 9, education 6 |
| Labels (annotator A) | contradicted 25, supported 17, contested 8, insufficient 8 |
| Sources per claim | 1 source: 23 claims, 2 sources: 27, 3 sources: 8 |
| Phenomena (a claim can have several) | numeric 26, different period 24, negation 15, units/definitions 11, sources disagree 9, irrelevant passages 9, several sources agree 8, copied/syndicated text 4 (ReliefWeb copy of a WHO release), not establishable 2 |

The earlier 16 synthetic cases (`scripts/evidence_eval.py`) are not reused.

### How the sources were obtained

- Each page was added with Avite's own R1 command, `research add <url>`, which respects robots.txt,
  uses keyless HTTP and goes through the normal user-command path. The pages were stored in a
  separate data folder (`data/eval/r3/`, git-ignored).
- `manifest.json` records the URL, final URL, title, retrieval time and the SHA-256 of the extracted
  text.
- The full texts are not committed, because they are other people's pages. The repository holds
  URLs, hashes and short labelled passages only.
- `scripts/r3_validation.py` warns when a local snapshot differs from the manifest. Pages change
  over time: re-fetching them later gives different text, and so different results.

## 2. Labels and independence

| Step | Who | Could see | Output |
|---|---|---|---|
| Write claims, labels, per-source passages | Annotator A (AI subagent) | source texts only, not Avite's code, scripts or results | `cases_proposed.json` |
| Label the same claims blind | Annotator B (AI subagent) | claim, source ids, source texts; not A's labels | `cases_blind_labels.json` |
| Verify every quoted passage exists in the source text | code | | A: 87/87, B: 91/91 passages found |

- The briefs given to the annotators are in `annotator_briefs/`, verbatim.
- No label was derived from Avite's output.
- **Agreement:** 53/58 cases (0.91), Cohen's kappa 0.87, per-source relations 80/101.
- **Disagreements, A → B (kept as is):**
  - C03, C07, C14 and C31: contested → supported;
  - C21: insufficient → supported.
- `cases_consensus.json` holds the 53 cases where both annotators agree.

### Cases for PO review (`review_queue.json`, 41 cases)

1. **The 5 disagreements:** C03, C07, C14, C21, C31.
2. **3 more cases B marked low confidence:** C02, C22, C46. C31 is also low confidence and appears
   under the disagreements.
3. **33 cases where annotator A noted an ambiguity.** Examples: Wikipedia relaying WHO figures, so
   the sources are not fully independent; "about 10.7 million" against 10.6 million.

## 3. Method

- **Runner:** `py scripts/r3_validation.py --cases <labels> [--model] [--no-memory-check] [--only ids]`.
  - It runs `EvidenceExtractor.extract` and `compare` on a **copy** of the snapshot database.
  - Every result row is appended to `<out>.partial.jsonl` as soon as its case finishes.
- **Re-scoring:** `--rescore <results> --cases <labels>` scores saved predictions against another
  label set (the agreed set, or annotator B).
- **Failure analysis:**
  - `scripts/r3_analysis.py` lists the evidence behind each false support and assigns each missed
    contradiction to a cause.
  - `scripts/r3_counterfactual.py` replays the stored model judgements under variant checks, with
    no model calls.
- **Case status:**
  - Avite's `compare()` text is mapped to supported, contradicted, contested or insufficient.
  - A source's predicted relation is the strongest it produced, in this order: contradicts,
    supports, insufficient, context.
- **Metrics:**
  - accuracy, plus precision and recall per status;
  - contested accuracy;
  - false support: cases labelled contradicted or insufficient but reported supported or contested;
  - false contradiction: cases labelled supported or insufficient but reported contradicted or
    contested;
  - quotation verification: every stored quote re-checked at its offsets;
  - provenance: the quote is verified, comes from one of the case's sources, and that source's URL
    matches the manifest.
- **Machine:** 8 GB RAM, qwen2.5-1.5b and MiniLM-L6. The model ran with `--no-memory-check`, so
  memory paging was expected. Run 1 took 4,542 s, a median of 75 s per case.

## 4. Results (measured)

### Full set, 58 cases, annotator A labels

| Metric | Rules only | MiniLM + Qwen + checks (run 1) |
|---|---|---|
| Accuracy | 9/58 (0.155) | **11/58 (0.190)** |
| Supported: precision / recall | 0/0 / 0/17 | 7/26 / 7/17 |
| Contradicted: precision / recall | 1/1 / 1/25 | 1/2 / **1/25** |
| Insufficient: precision / recall | 8/57 / 8/8 | 3/25 / 3/8 |
| Contested accuracy | 0/8 | 0/8 |
| False support rate | 0/33 | **15/33** |
| False contradiction rate | 0/25 | 3/25 |
| Quotation verification | 236/236 | 347/347 |
| Provenance accuracy | 236/236 | 347/347 |

### Agreed set, 53 cases

| Metric | Rules only | Model (run 1) |
|---|---|---|
| Accuracy | 8/53 (0.151) | 11/53 (0.208) |
| Supported: precision / recall | 0/0 / 0/17 | 7/22 / 7/17 |
| Contradicted: precision / recall | 1/1 / 1/25 | 1/2 / 1/25 |
| Insufficient: precision / recall | 7/52 / 7/7 | 3/24 / 3/7 |
| Contested accuracy | 0/4 | 0/4 |
| False support rate | 0/32 | 14/32 |
| False contradiction rate | 0/24 | 3/24 |
| Quotation verification and provenance | 206/206 | 308/308 |

**Against annotator B's labels (58 cases):** rules only 0.138; model 0.259, with supported recall
11/22, false support 14/32 and false contradiction 3/29.

**Correct with the model (11):** C01, C11, C16, C22, C25, C28, C38, C40, C49, C53, C58.

**False contradictions (3):**
- C08 and C23 were reported contested where the label is supported: one source was recorded as
  contradicting.
- C18 was reported contradicted where the label is insufficient: source #13 was recorded as
  contradicting.
- Run 1 did not save evidence, so whether the model or the rule produced these is not recorded.

**Repeatability (measured):**
- 74 cases were executed a second time: 42 in a re-run stopped by the OS for low memory, and 32 in
  the targeted re-run.
- 73 gave the same status. **C50 changed** from supported (run 1) to contradicted (run 2).
- So the model path is not fully deterministic on this machine, even at temperature 0. All headline
  numbers come from run 1.

### Cross-source check through R2 (3 claims, `cross_source/`)

- **Discovery:** R2 discovery ran in a separate scratch data folder. Each plan was approved, each
  run approved, and each fetch approved only after checking that the confirmation listed the chosen
  pages' URLs. Six Wikipedia pages were stored.
- **Ranking drift:** Wikipedia's ranking changed between sessions, so candidates were chosen by
  title. In a first scripted attempt, two pages were selected by number and the wrong pages were
  fetched; they were deleted.

| Claim (same as) | Label (evaluator, from the pages) | Rules only | Model |
|---|---|---|---|
| X1 Rwanda banned plastic bags in 2008 (C57) | supported | insufficient | **supported** |
| X2 Forest cover grew about 10% 2010–2020 (C58) | insufficient | insufficient | insufficient |
| X3 M-Pesa full launch in 2005 (C19) | contradicted | insufficient | insufficient (retrieval miss) |

- Model mode: 2/3, with 0 false supports and 17/17 quotes verified.
- With the snapshot sources, C57 was a **false support**: the "support" was a citation line. With the
  R2 pages that state the ban, the same claim is correctly supported.
- X3 fails exactly like C19. The decisive sentence, "The full commercial launch was initiated in March
  2007.", does not name M-Pesa or Kenya.

## 5. Why contradictions are missed (34 source-level misses)

The table counts each miss once by **stage** (where the pipeline lost it) and once by **what the
contradiction turns on**. Tagging is by the evaluator (AI) and pending PO review; see
`contradiction_misses.json`.

| Stage \ turns on | negation | dates | numbers | definitions | different entity | total |
|---|---|---|---|---|---|---|
| Retrieval / passage ranking | 1 | 1 | 5 | 1 | 2 | **10** |
| Model interpretation | 2 | 5 | 11 | 2 | 1 | **21** |
| Model said "contradicts"; the scope check removed it | 0 | 1 | 2 | 0 | 0 | **3** |
| Source coverage (labelled passage not in stored text) | | | | | | **0** |
| **Total** | 3 | 7 | 18 | 3 | 3 | 34 |

Measured facts behind the table:
- **The model almost never says "contradicts".**
  - In the 32 re-run cases its raw verdicts were 109 supports, 12 contradicts, 35 insufficient and
    19 context.
  - In 20 of the 21 model-interpretation misses it judged a contradicting passage as **supports**.
    One example is "77% of children received both doses" for a claim of 84%.
- **The deterministic checks mostly turn those false "supports" into "insufficient"**, with a
  "possible contradiction" note. That is the safe direction, but it is not contradiction detection.
- **The scope check has defects, independent of any label:**
  - Sentence-initial words are treated as names: "About", "You", "Since", "Foreign", "Support",
    "Five".
  - Possessives are not matched: "Rwanda's" against "Rwanda".
  - Because the passages are single sentences, the subject is often only implied, as in "It covers
    ... five of the eight volcanoes".
  - In C27, C42 and C54 it removed a correct model "contradicts".
- **Retrieval misses** happen when the contradicting sentence does not share the claim's words, or is
  an infobox fragment. Examples: "Monty Python's Flying Circus" for a claim about a snake; "3rd largest
  producer"; "5.5 million individual users".

## 6. Why false supports happen (15 cases)

All 24 "supports" items behind the false supports in the re-run were **model judgements**; none came
from the numeric rule. The patterns:

- **Topical but not relevant:**
  - reference-list or citation lines (C55, C57);
  - FAQ headings such as "What is Python?" (C24);
  - a news headline, "Rwanda launches 5G internet", for a claim about 10 million users (C26);
  - "Kenya's chief exports are horticultural products and tea" for "the world's largest producer of
    tea" (C32).
- **Contradicting passages read as support:**
  - "one of only two countries" for "the only country" (C37);
  - one dose against both doses (C17);
  - 1.29 °C against 1.46 °C, because of a different baseline (C48);
  - a trend over decades read as speeding up (C51).
- **Labels that need review:**
  - C21, where the annotators disagree;
  - C29, which concerns a 2013 ranking.

## 7. Proposed corrections (NOT applied; for PO decision)

No engine code was changed in this validation. Each proposal comes with its effect, measured by
replaying the stored model judgements (`scripts/r3_counterfactual.py`). The replay reproduces 32/32
recorded statuses before any change.

| # | Failure | Evidence | Change | Measured effect on the 32 re-run cases |
|---|---|---|---|---|
| P1 | The scope check misreads sentence-initial words and possessives | C13, C15, C30, C33, C34, C41 ("About", "You", "Support", "Foreign", "Rwanda's", "Since"); C27, C42 removed a correct "contradicts" | strip possessives; a first word is a name only if it is an acronym or the document capitalises it mid-sentence | contradicted recall 1→2, **false support 14→18**: worse. The defect currently hides the model's "supports" bias. **Do not apply alone.** |
| P2 | Citation and reference lines are judged as support | C55, C57: lines starting "↑ …", "Retrieved 2024-04-29", "Archived from the original" | do not treat reference-list lines as evidence passages | false support 14→12, no other change (2 cases fixed). Applies regardless of labels. |
| P3 | The model rarely says "contradicts" and reads different figures, dates or definitions as support | 20 of 21 model-interpretation misses; raw verdicts 109 supports vs 12 contradicts | design proposal: ask the model to **extract** the value, date or entity the passage gives for the claim's subject, and compare it in code; label the comparison clearly | not measured (needs a design and a new run) |
| P4 | Retrieval misses decisive sentences that do not repeat the claim's words | 10 misses, including C19/X3 and C24 | design proposal: give each passage its section heading or page subject as context (both for ranking and for the scope check), and include infobox lines that carry a figure | not measured |

**Estimate, not measured:** P2 on all 58 cases. The other 26 cases were not re-run with evidence
saved, so the effect of P2 on them is unknown. It can only remove items that are citation lines.

## 8. Reproducing

```text
# 1. the same sources: research add <url> for each manifest URL into a fresh data folder,
#    then compare the SHA-256 values with manifest.json (pages change; differences are reported)
# 2. rules only
py scripts\r3_validation.py --cases evaluation\r3\cases_proposed.json --snapshot <data dir>\avite.db
# 3. with the local models (slow on 8 GB: about 75 s per case)
py scripts\r3_validation.py --cases evaluation\r3\cases_proposed.json --snapshot <data dir>\avite.db --model --no-memory-check
# 4. re-score on the agreed set or annotator B; failure analysis; counterfactual replay
py scripts\r3_validation.py --rescore <results.json> --cases evaluation\r3\cases_consensus.json
py scripts\r3_analysis.py --rows <results.json> --cases evaluation\r3\cases_proposed.json --sources <dir with NN.txt>
py scripts\r3_counterfactual.py <results.json> evaluation\r3\cases_proposed.json
```

**Files:**
- `results/`: rules-only and model run 1 (58 cases), model run 2 (targeted 32 cases, with evidence
  excerpts), and the failure analysis.
- `cross_source/`: the R2 cases, their manifest and both runs.
