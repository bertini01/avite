# R3 post-validation investigation (2026-11-28)

A focused investigation after the R3 validation (`../README.md`, commit `fe32fe4`). **Not** an
implementation milestone and not R4. Everything here runs locally; no provider, service, key or
dependency was added.

> **Label status (unchanged).** All labels are still the two AI annotators' provisional labels. They
> are not human-validated. The 5 disagreements (C03, C07, C14, C21, C31) are **not** resolved, the
> 41-case review queue (`../review_queue.json`) is unchanged, and no rule or threshold was tuned to
> any label. Metrics below are agreement with AI-proposed labels.

**Baseline preserved.** Commit `fe32fe4` is untouched. The original label files, disagreements,
manifest and the results in `../results/` were not modified. Every new run is a new file in
`results/` next to this README.

Measured values are stated as measured. Anything not measured is marked *estimate*.

## 1. P2: citation and reference lines were used as evidence

### The defect

On the snapshot sources, the "supports" behind three of the false supports was not the source's own
text. It was a line in the page's reference list:

| Case | Claim | Line that was judged "supports" | Where it is |
|---|---|---|---|
| C55 | Volcanoes National Park … expansion | "Rwanda: Volcanoes Park to be expanded by 23% with $255 million investment" | title of a cited news article, References |
| C57 | Rwanda banned plastic bags in 2008 | "↑ … Archived from the original on 9 December 2008." and similar | citation entries |
| C26, C28 | Rwanda internet users / 5G launch | "Rwanda launches 5G internet" | title of a cited news article, References |

### Why these lines were accepted

Nothing in R3 separated a page's body from its bibliography:
1. `passages()` splits **all** stored text into sentences. It has no structural filter.
2. **Ranking:** a cited article's title usually repeats the claim's subject ("Rwanda", "5G",
   "Volcanoes Park"), so it passes the keyword filter and the semantic top-k.
3. **Checks:** the downgrade checks look for the claim's capitalised entities and years. A
   citation carries both: the subject is in the title, and the publication, retrieval or archive
   dates are years. So the scope and year checks pass. In C57, "Archived … 9 December 2008"
   satisfies the year check for "in 2008".
4. **Model:** qwen2.5-1.5b judges topical text as "supports" (see section 3).

### Why the fix is justified without the labels

- A bibliography entry **describes another document**. Its title is that document's claim, which
  Avite has not read. Its dates are publication or access dates, not facts about the subject.
- Accepting it also misattributes provenance: the quote is shown as coming from the stored source,
  but the source only cites it.
- This holds whatever any annotator wrote. It is the reason P2 was implemented. The label-based
  numbers in section 2 are reported, but they were not used to design or adjust the rule.

### The change (isolated; separate local commit)

`avite/hands/research/evidence.py`:
- `reference_spans(document)` returns the character ranges that are reference material:
  - **(A) reference sections.** A heading such as References, Notes and references, Bibliography,
    Works cited, Further reading or External links (13 names). The section ends at the next
    Wikipedia heading (a heading line followed by "[edit]"). Under a heading recognised by title
    only (other sites), it ends at the first prose line of 200 characters or more that neither
    starts like a list entry nor carries citation metadata.
  - **(B) single citation entries elsewhere.** A line that starts with the backlink arrow "↑" **and**
    carries citation metadata: Retrieved …, Archived from the original, ISBN, doi, PMID, or a
    trailing URL. Arrow lines without metadata are explanatory notes and are kept.
- `evidence_passages(document)` is `passages()` minus passages wholly inside those ranges.
- The extractor now ranks `evidence_passages(doc.text)` instead of `passages(doc.text)`. That is the
  only behavioural change.
- `passages()`, passage offsets, quote verification and provenance are unchanged. A kept passage
  has exactly the same offsets as before (tested).

8 new tests are in `tests/test_evidence.py`:
- a section ends at the next heading;
- explanatory notes are kept;
- a single citation entry is excluded;
- numeric infobox lines are kept;
- a title-only heading ends at prose (the NASA case);
- a long quotation inside a citation does not end the list;
- offsets are unchanged;
- the extractor never judges a citation line.

### Audit of what is excluded (independent of labels; measured)

| | Count |
|---|---|
| Sources in the snapshot | 26 |
| Passages before / kept / excluded | 8,975 / 5,595 / **3,380** (37.7%) |
| Labelled evidence passages (annotator A 87 + B 91) inside an excluded range | **0 / 178** |
| Citation-like passages still kept (same regex as the before/after report) | 18, in 4 sources |

The 18 kept are the conservative side of the rule, not decisions it got wrong:
- **#10, #14 and #20 (11 passages):** explanatory notes with no metadata, such as "↑ See for
  example: Harris, 1991." and "↑ From NISR 2012a, p. 6: 586,123 / …". The rule keeps these by
  design.
- **NASA #15 (7 passages):** the reference list contains a long prose note, the history of
  greenhouse-effect research. The rule ends the list there, so the numbered entries after it are
  kept.
  - One of them was judged in C50 (as "insufficient", so it had no effect).
  - A possible further rule would treat a numbered entry with a doi as a citation. **It is not
    implemented:** it was found after seeing results and has had no separate audit.

## 2. P2 before / after (measured)

### What was run

- **Before** is the `fe32fe4` engine. It combines two runs, both of which saved their evidence:
  - the committed targeted run 2 for 32 cases (`../results/model-run2-targeted-32.json`);
  - a new run of the other 26 cases with the same engine (`results/before-26.json`).
- **After** is the P2 engine. It is one full run of all 58 cases (`results/after-p2-model-58.json`).
- Both runs used the same snapshot, models, parameters and machine.
- Note on the earlier headline: the committed headline (run 1: 11/58, false support 15/33) differs
  from **Before** only in C50. That is the non-repeatable case, see section 4.
- Comparison: `scripts/r3_compare.py`.
- Attribution test: a status change counts as P2's only if a passage the **before** run judged now
  lies inside an excluded range. This is tested exactly on the stored text, with `--snapshot`.

### Annotator A labels, 58 cases (rows = label, columns = Avite)

Before (fe32fe4):

| label \ Avite | supported | contradicted | contested | insufficient |
|---|---|---|---|---|
| supported (17) | 7 | 0 | 2 | 8 |
| contradicted (25) | 7 | 2 | 3 | 13 |
| contested (8) | 7 | 0 | 0 | 1 |
| insufficient (8) | 4 | 1 | 0 | 3 |

After (P2):

| label \ Avite | supported | contradicted | contested | insufficient |
|---|---|---|---|---|
| supported (17) | 6 | 0 | 2 | 9 |
| contradicted (25) | 7 | 1 | 3 | 14 |
| contested (8) | 7 | 0 | 0 | 1 |
| insufficient (8) | 2 | 1 | 0 | 5 |

| Metric | Before | After |
|---|---|---|
| Accuracy | 12/58 | 12/58 |
| Supported precision / recall | 7/25 / 7/17 | 6/22 / 6/17 |
| Contradicted precision / recall | 2/3 / 2/25 | 1/2 / 1/25 |
| Contested precision / recall | 0/5 / 0/8 | 0/5 / 0/8 |
| Insufficient precision / recall | 3/25 / 3/8 | 5/29 / 5/8 |
| False support (cases labelled contradicted or insufficient) | 14/33 | **12/33** |
| False contradiction (cases labelled supported or insufficient) | 3/25 | 3/25 |
| Source-level contradictions found ((case, source) pairs labelled contradicts) | 5/39 | 4/39 |
| Evidence items / quotes verified | 347 / 347 | 327 / 327 |
| Items matching the citation regex | 16 | 1 |

### Agreed set (53 cases) and annotator B (58 cases)

| Metric | Agreed: before | Agreed: after | B: before | B: after |
|---|---|---|---|---|
| Accuracy | 12/53 | 12/53 | 16/58 | 16/58 |
| Supported precision / recall | 7/21 / 7/17 | 6/18 / 6/17 | 11/25 / 11/22 | 10/22 / 10/22 |
| Contradicted precision / recall | 2/3 / 2/25 | 1/2 / 1/25 | 2/3 / 2/25 | 1/2 / 1/25 |
| Insufficient precision / recall | 3/24 / 3/7 | 5/28 / 5/7 | 3/25 / 3/7 | 5/29 / 5/7 |
| Contested recall | 0/4 | 0/4 | 0/4 | 0/4 |
| False support | 13/32 | **11/32** | 13/32 | **11/32** |
| False contradiction | 3/24 | 3/24 | 3/29 | 3/29 |
| Source-level contradictions found | 5/34 | 4/34 | 5/35 | 4/35 |

The full matrices are in `results/compare-p2-*.json`.

### Every status that changed (the same 5 under all three label sets)

| Case | Label (A) | Before → after | Cause | Effect |
|---|---|---|---|---|
| C55 | insufficient | supported → insufficient | **P2**: the only "supports" was a cited article title in References | fixed |
| C57 | insufficient | supported → insufficient | **P2**: the "supports" were citation entries | fixed |
| C26 | contradicted | supported → insufficient | **P2**: the only "supports" was the cited headline "Rwanda launches 5G internet" | false support removed; still not "contradicted" (the contradicting infobox line is a retrieval miss) |
| C28 | supported | supported → insufficient | **P2**: the same cited headline was the only "supports" | **regression against the label**, see below |
| C50 | contradicted | contradicted → supported | **not P2**: the same passage, "Global sea level rose about 8 inches (20 centimeters) in the last century.", was judged "contradicts" before and "supports" after | run-to-run variation, section 4 |

**C28 explained:**
- The claim is "Rwanda commercially launched 5G services in June 2025".
- Before, it was "supported" only because of the bibliography headline. That headline does not
  mention June 2025, and it is another document's claim.
- The source's own sentence, "5G services were commercially launched in June 2025.", was ranked and
  judged in **both** runs. The model called it "insufficient" both times.
- So P2 removed a correct answer reached for an unacceptable reason. The underlying failure is a
  model-interpretation miss.
- This regression is reported, not worked around. Re-admitting bibliography lines to keep it would
  re-admit C55 and C57.

**Net effect of P2 (only the 4 attributable changes):** false support −3 (C26, C55, C57); correct
statuses +2 −1; supported recall 7 → 6. If C50 is held at its before value, after accuracy would be
13/58. That is a *derived* figure, not a run.

### Rules-only path (measured)

- **Real 58 cases:** 9/58 before and after; no status changed. Evidence items 236 → 228.
- **Synthetic 16 cases** (`scripts/evidence_eval.py`): 9/16 before and after.
  - The architecture doc said 8/16. 9/16 is the result of the unchanged `fe32fe4` engine, so the
    doc was out of date. P2 did not cause the difference.

### Synthetic 16 cases with the model (measured)

- **Before:** run from a worktree at `fe32fe4`. **After:** the P2 tree. Same models and data folder.

| | Agreement | Overclaims | supports P / R | contradicts P / R | Quotes |
|---|---|---|---|---|---|
| Before (`fe32fe4`) | 13/16 | 0 | 4/4 / 4/4 | 2/2 / 2/5 | all verified |
| After (P2) | 13/16 | 0 | 4/4 / 4/4 | 2/2 / 2/5 | all verified |

- All 16 per-case results are identical. Raw outputs: `results/synthetic-{before,after}-model.*`.
- **What this does and does not show:** none of the 13 synthetic documents contains reference
  material, and `reference_spans()` returns nothing for any of them. So this set cannot exercise P2.
  It shows only that P2 has no side effect where there is nothing to exclude.
- The three misses are the known ones from R3: contradictions downgraded to "insufficient".

### Regression suite

`pytest`: **610 passed** (602 before, plus 8 P2 tests).

## 3. What still fails after P2 (annotator A labels; measured)

### Two kinds of denominator

- **Claim level** counts cases:
  - **false support** is the number of the 33 claims labelled contradicted or insufficient that
    Avite reported as supported or contested;
  - **contradicted recall** is the number of the 25 claims labelled contradicted that Avite reported
    as contradicted.
- **Source level** counts (case, source) pairs:
  - each pair where annotator A said this source contradicts this claim is one item: **39 pairs**;
  - a pair counts as found when Avite's per-source result for it is "contradicts";
  - some of the pairs belong to cases labelled contested.
- **Different denominators in other label sets:** the agreed set has 34 such pairs and annotator B
  has 35. The earlier README's "34 source-level misses" is a **different quantity**: misses out of
  A's 39, that is 39 − 5 found. The two 34s are a coincidence.

### Missed contradictions

- **Claim level:** contradicted recall is **1/25**. Of the 24 misses, 7 were reported as supported,
  3 as contested and 14 as insufficient.
- **Source level:** **35 of the 39 pairs are missed** (4 found). Before P2 it was 34 of 39. The one
  extra miss is C50, which is not caused by P2.

| Stage where the pair was lost (`scripts/r3_analysis.py`) | After P2 | Before |
|---|---|---|
| Model interpretation | **22** | 21 |
| … the model said "supports", and the claim stayed supported | 5 | 4 |
| … the model said "supports", then the scope check downgraded it | 12 | 12 |
| … the model said "supports", then the year check downgraded it | 3 | 3 |
| … the model said "supports", then the trend check downgraded it | 1 | 1 |
| … the model said "context" | 1 | 1 |
| Retrieval / ranking: the labelled passage was not extracted | **10** | 10 |
| The model said "contradicts", and the scope check removed it (C27, C42, C54) | **3** | 3 |
| Source coverage: the labelled passage is not in the stored text | 0 | 0 |

- **The dominant failure is unchanged.** On 21 of the 22 contradicting passages the model saw, it
  answered "supports".
- **The checks** turn 16 of those 21 into "insufficient". That is safe, but it is not detection.
- **The retrieval misses** are C07 (2 pairs), C14, C15, C19, C24, C26, C31, C32 and C48.
  - C07, C14 and C31 are among the unresolved disagreements.
  - The other script, `r3_validation.py`'s diagnosis, puts C48 #16 under model interpretation,
    because a neighbouring sentence containing part of the labelled passage was judged.
  - **Correction (found later, during the P3 context investigation):** 3 of these 10 are not
    ranking misses but **segmentation** failures. The labelled text of C26 #23 and C32 #12 is in no
    passage at all, and only 6% of C14 #22 is covered.
    - `passages()` never matches a line without a final `.`, `!` or `?`, and it splits at decimal
      points.
    - 9.0% of the non-space text in the 25 sources is in no passage.
    - Details are in `p3/context/README.md` and conflict T13 of `p3/README.md`. The numbers above
      are left as measured.
- **What each contradiction turns on** (numbers, dates, definitions, negation, a different entity):
  the hand tags in `../contradiction_misses.json` still apply. P2 did not change any of these pairs.

### Remaining false supports: 12/33 cases, all from model judgements

All 21 "supports" items behind them were classified by the model. None came from the numeric rule.

| Pattern | Cases |
|---|---|
| A contradicting passage read as support | C17 (one dose vs both doses), C37 ("one of only two countries" vs "the only"), C48 (different baseline), C50 (8 inches vs 20), C51 (trend direction), C30 ("Python 3.x is the recommended version" for "Python 2 support ended in 2015") |
| A topical but irrelevant passage | C24 (FAQ headings such as "What is Python?"), C32 ("chief exports are … tea" for "largest producer"), C44 ("reduced significantly in 20 years" for "fallen steadily since 1950"; reported contested), C04 (a sentence about pilot programmes, for "first recommended in 2019"; reported contested) |
| The label needs PO review | C21 (an annotator disagreement: A insufficient, B supported); C29 (a 2013 ranking for "currently") |

## 4. Repeatability (C50)

### Measured

**Status flips.** Across all model runs, C50 is the only case whose status changed for the same
engine and passages:
- against run 1: the stopped re-run, 42/42 identical; the targeted run 2, 31/32 identical (C50); this
  investigation's before-26, 26/26 identical;
- the 16 synthetic cases, run twice (before and after P2), were identical;
- the after-P2 run changed only the 4 P2-attributable cases and C50.

C50's verdict follows the case that ran just before it:

| Run | Engine | Case before C50 | C50 status | Verdict on "Global sea level rose about 8 inches (20 centimeters) in the last century." |
|---|---|---|---|---|
| Run 1 (committed) | fe32fe4 | C49 | supported | supports |
| Run 2, targeted (committed) | fe32fe4 | **C48** | **contradicted** | **contradicts** |
| After-P2, 58 cases | P2 | C49 | supported | supports |
| In-process copy, C50 alone (`r3_repeatability.py`, reuse) | P2 | none | supported | supports |

For C50, P2 removes nothing: the same 6 passages were judged in the same order.

**Where the outputs part.** The output, as stored:
- Run 2: reason "The passage **states that the sea level rose by 8 inches, which is less than the
  claimed 20 inches**, contradicting the claim." Relation: contradicts.
- Run 1, after-P2 and the in-process copy: reason "The passage **directly states the amount of sea
  level rise over the last century, which is exactly what the claim claims**." Relation: supports.
  - The in-process copy reproduces this output character for character. It is therefore a faithful
    copy of the production call.

**Why the reason decides.** The JSON grammar is built from the schema with `sort_keys=True`, so the
keys come out in alphabetical order: `quote`, `reason`, `relation`. The model writes its free-text
reason **before** the verdict, and the verdict follows the reason.
- Margin pass: given that the reason has been written, "supports" leads the next value by
  **7.8 nats** on this passage. So the verdict token is not a near tie. The two runs had already
  parted inside the reason, a few tokens after "The passage".
- On the other 6 passages of C50, the leading value's margin over the next-best ranged from 0.79 to
  10.4 nats. The best value matched the greedy verdict in 7 of 7.

### Causes, as far as established

| Candidate cause | Finding | Basis |
|---|---|---|
| Model sampling | **Ruled out** | temperature 0.0 → llama-cpp-python 0.3.38 uses `add_greedy()`; the seed is unused (code read) |
| Prompt construction | **Ruled out** | same claim, same passage text and order, same messages (stored evidence) |
| Model file or parameters | **Ruled out** | the same registered file (Avite refuses a size or SHA-256 mismatch), n_ctx and thread count |
| **Execution order (state carried in the worker)** | **Confirmed by the follow-up experiment, `c50-order/`** | identical prompts; after C48 → contradicts (reproduced twice); after C49, a fresh worker, or after C48 with a fresh worker per call → supports |

**Follow-up experiment (PO-approved; full write-up in `c50-order/README.md`).**
- **Set-up:** one production Qwen worker only, no MiniLM loaded, and a memory watchdog.
- **Measured:**
  - With identical prompts, C50's verdict depends on what the same worker processed before it.
  - A fresh worker for every call removes the dependence.
  - The same order reproduces exactly.
  - It also changed the validity of another output: C48 call 1 ran past `max_tokens` in a fresh
    worker.
- **Still a hypothesis:** the numerical cause. The likely candidate is floating-point accumulation
  order under the different batch shapes that KV-cache prefix reuse produces.
- **The first attempt was stopped.** It used an in-process script (2.5 GB working set) and was
  stopped for low memory, with no result. The follow-up used the production worker (1.8 GB).

**Possible remedy (not implemented; decision pending).**
- A full evaluation for every call, with `llm.reset()`, would make each verdict independent of call
  order on this machine.
  - *Estimate* from the measured timings: about +2.6 s per call, roughly 20%.
  - It would not make verdicts more accurate, or identical across machines or thread counts.
- This should be decided together with P3, which changes the output format anyway.

## 5. Memory and runtime (measured on this machine: 8 GB RAM, CPU only)

**Method:** `memsample.ps1` (in `data/eval/r3/post/`, git-ignored) sampled every python process every
2 seconds. It recorded the working set, the OS-reported peak working set and private bytes, and free
system memory.

| Process | Peak working set | Peak private bytes |
|---|---|---|
| Qwen 2.5-1.5B worker (llama.cpp, n_ctx 4096) | 1,806 MB (before-26) / 1,809 MB (after-58) | 1,835 / 1,842 MB |
| MiniLM-L6 embedding worker | 124 MB | 398 MB |
| Main process (pipeline, SQLite) | 52 MB | 41 MB |
| **Avite total** | **about 1.99 GB resident** | **about 2.28 GB committed** |

- **Free system memory** during the runs:
  - before-26: minimum 429 MB, median 1,330 MB;
  - after-58: minimum 342 MB, median 1,818 MB.
  - Free memory is set mostly by the other applications open at the time, not by Avite.
  - In an earlier session, a run was stopped for low memory. In this investigation, Claude Code
    stopped the order experiment (section 4) and the sampler at 21:33 for critically low memory.
    That was after the after-58 run had finished at 21:17, so the figures above are complete.
- **Runtime per case:**

  | Run | Median | Range | Total |
  |---|---|---|---|
  | before-26 | 86.3 s | 34.8–221.4 s | 2,369 s |
  | after-58 | 62.6 s | 21.5–206.9 s | 3,962 s, 66 min |
  | Run 1 (committed) | 75 s | | |

  - The after-58 run judged fewer passages: 327 items against 347.
  - Run-to-run timing also depends on paging. P2 is not claimed as a speed-up.
- **Larger model:** none is recommended.
  - The 1.5B worker alone takes about 1.8 GB.
  - On this machine, with ordinary applications open, free memory fell to 0.3–0.4 GB.
  - A 3B Q4 model would need roughly twice the worker memory (*estimate*, not measured). That is not
    shown to fit.
  - Section 6's proposal needs no larger model.

## 6. Structured evidence extraction (design only)

The design is in `structured-extraction-proposal.md`:
- the model extracts entity and scope, metric, value and unit, period, qualifiers and polarity, each
  as a verbatim span;
- Python gates comparability and compares the values;
- anything not comparable is "insufficient" with a stated reason, never a manufactured contradiction.

The follow-up investigation is in `p3/` (PO decision: investigate only). It contains the concrete
schema, 15 examples verified against the sources, abstention conditions, a cost estimate from
measured rates, and a testing strategy.

It addresses the dominant measured failure above: 21 of 22 model-interpretation misses were
"supports" on contradicting passages. It does not address the 10 retrieval misses. It is not
implemented.

## 7. Evaluation integrity

- **Labels:** all are still provisional AI labels.
  - No label was changed, merged or resolved.
  - The 5 disagreements are reported under each label set separately: A, agreed, B.
- **Tuning:** no threshold or rule was adjusted after looking at label-based results.
  - P2's rule was built from the structure of the stored pages.
  - It was audited against the annotators' passages only to confirm it excludes none.
  - The possible extra NASA rule is recorded, not applied.
- **Historical results:** not overwritten.
  - New runs are in `results/`: `before-26`, `after-p2-model-58`, `after-p2-rules-58`, the merged
    before set, the comparisons, and the failure analyses.
  - Committed files in `../results/` are unchanged.

## 8. Remaining risks

1. **The model's verdict still decides most results.** It is biased to "supports": contradicted
   recall is 1/25 and false support 12/33. This is the main risk, and P2 does not change it.
2. **The results are not repeatable at temperature 0** (section 4). A single run can flip a case
   between "contradicted" and "supported".
3. **The labels are AI-made and unreviewed.** All accuracy numbers are agreement with them. 41 cases
   still await PO review.
4. **P2 is heuristic.**
   - It is audited on 26 sources, mostly Wikipedia, WHO, NASA and NOAA. Other sites may lay out
     references differently, either missing some (conservative) or, less likely, cutting body text.
   - The audit found 0 of 178 labelled passages excluded, but no other site layouts were tested.
5. **Memory headroom on 8 GB is thin** when other applications are open.

## 9. Recommendation on limited use

| Use | Responsible now? | Basis (measured) |
|---|---|---|
| Finding and quoting passages, with exact provenance (source, offsets, verified quote) | **Yes** | 327/327 quotes verified after P2, 347/347 before. Citation lines are now excluded. |
| "Here are passages that may be relevant; read them yourself" | **Yes, labelled as unverified** | Retrieval found the labelled passage in most pairs (10 of 39 contradicting pairs missed) |
| Automatic "supported" verdicts | **No** | Supported precision 6/22; false support 12/33 |
| Automatic "contradicted" / fact-checking | **No** | Contradicted recall 1/25 |
| "Contested" detection | **No** | 0/8 |

R3 can therefore responsibly be used as an **evidence finder with quotations and provenance**, with
the verdict shown as a non-binding hint marked "unverified", or hidden. It should not be used as a
fact checker until the dominant failure (section 3) is fixed and measured on PO-reviewed labels.
