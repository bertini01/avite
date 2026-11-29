# Passage splitter fix (PO decision B, 2026-11-29)

An isolated fix to `passages()` in `avite/hands/research/evidence.py`.

**Unchanged:** evidence judgement, the classifier, the downgrade checks, `compare()`, ranking
(`rank_passages`) and P2's reference exclusion. Historical R3 results are not modified; every new
measurement is a new file in this folder.

## The defect (found during the P3 context investigation)

The old splitter used `[^\n.!?]+(?:[.!?]+…|$)`, which caused three problems:

1. **It split at every `.`, including decimal points.** "2.32 Fahrenheit" became "… 2." + "32
   Fahrenheit (1." + …. Short fragments were then merged with neighbours, so unrelated sentences
   were glued together. This happened 559 times on the 26 sources.
2. **It never matched text that does not end in `.`, `!` or `?`.** Infobox lines, list items,
   headings and hard-wrapped lines vanished silently.
3. **It dropped any fragment shorter than 3 characters.**

## The fix

| Requirement | How |
|---|---|
| Decimal points | A sentence ends only at `.`, `!` or `?` **followed by whitespace**; closing quotes, brackets and citation markers such as `[5]` may come in between. "2.32", "Climate.gov" and URLs never split. |
| Abbreviations, numbered material | No sentence end after: a fixed abbreviation list (e.g., i.e., U.S., Dr., No., Jan., et al. …); single-letter initials ("P. falciparum", "B.D."); a list number at the start of a line ("1. ", "10. "). |
| Punctuation-free lines | Each becomes its own `line` segment; nothing is dropped. |
| Headings | Classified as `heading`: a line followed by "[edit]"; a line ending with the "¶" permalink; a short title line (≤ 80 characters, no final punctuation, not a URL or cited value) followed by prose. **Kept and counted, not evidence candidates.** |
| Lists | Lower-case lines after a line ending in ":" are separate `list_item` segments, never joined to the lead-in or to each other. |
| Paragraphs | Never joined across a blank line. |
| Hard-wrapped prose | Joined across **one** line break when the line above stops mid-sentence and the next continues in lower case. Not after ":", ";", "]" or ")", not onto a URL line, not inside a list. |
| Infobox label + value | A short label line (no digits, no final punctuation) is joined with the value line that follows, if that line starts with a number: `label_value`, e.g. "Deaths\n43.2 million total deaths …". |
| Structural material | "[edit]" and symbol-only lines are classified as `markup`. Reference material (P2) is classified as `reference` by `source_coverage()`. |
| Exact offsets | Every segment is `document[start:end]`, with no leading or trailing whitespace, no overlaps, and document order. |
| Unchanged rule | Sentences shorter than 60 characters still merge with a neighbour on the same line (the existing behaviour). |
| **Coverage invariant** | `source_coverage(document)` counts every non-whitespace character as text, heading, markup or reference. **`uncovered` must be 0.** Tested. |

## Results (measured; `audit.json`, `review.json`; `scripts/r3_splitter_audit.py`)

### Coverage: 26 sources, 1,141,710 non-whitespace characters

| | Before (old splitter) | After |
|---|---|---|
| Characters in a passage | 1,038,072 (**90.92%**, reference lists included) | evidence text **678,714** (59.45%); reference material (inside P2 reference spans, excluded from evidence) **446,262** (39.09%) |
| Headings (classified, not candidates) | silently dropped | 14,546 (1.27%) |
| Markup ("[edit]", symbol lines) | silently dropped | 2,188 (0.19%) |
| **Silently lost** | **103,638 (9.08%)** | **0** |
| Passages (before P2 exclusion) | 8,975 | 11,186 |

- **Worst-covered sources before:** the Python FAQ (#9, hard-wrapped) at 44.5%, the WHO 2021
  release (#26) at 75.8%, Education in Rwanda (#13) at 77.5%, the CDC (#3) at 77.8%, Volcanoes
  National Park (#19) at 80.1%, and the Economy of Rwanda (#11) at 84.7%.
- After the fix, all are 100% classified.

### Labelled passages (both AI annotators, 178)

| | Before | After |
|---|---|---|
| In no passage at all | 6: C23 (A), C26 (A, B), C32 (A, B), C45 (B) | **0** |
| Under 80% covered | 9: C08 (A, B), C14 (A), C23 (B), C24 (B), C38 (A, B, two sources each) | **0** |
| **Recovered to 100%** | | **15** |
| Still partial | C22 (B), 81.9%, unchanged: its infobox label "Operating area" has a text value, so it reads as a heading. The label is classified, not lost. | |

### Offsets

- **0 failures in 23,485 checks** (every passage and every segment), on the snapshot.
- **0 failures** on 300 generated documents built from decimals, abbreviations, citation markers,
  URLs, "¶", "[edit]", tabs, non-breaking spaces, "\r" and blank lines (pytest).

### False splits and merges (audit on the snapshot; the review was done by the AI, and the sample lists are in `review.json`)

| Check | Result |
|---|---|
| Splits inside a decimal number | **0** (old splitter: 559) |
| Sentences ending in an abbreviation or initial | 2, both genuine sentence ends ("… sciences, etc."; an author list ending "Julia E.") |
| Hard-wrap joins (67) | **64 correct** (57 in the hard-wrapped Python FAQ, 5 in the WHO 2021 release, 2 elsewhere). **3 false merges:** list items without bullets ending in "," (NOAA #16, Education in Rwanda #13) and a table cell joined to a code line (#10). Residual; question Q-R3-6. |
| Label + value joins (187) | In a random sample of 30, **29 are correct** infobox or table rows. 1 is doubtful: "(bil. US$ PPP)\n1980" is a table header followed by a year column. |
| Headings (705) | In a random sample of 50: **43** section headings or navigation lines, **7** image or chart captions (structure; 1 is a fragment of a wrapped caption), **0** factual statements hidden as headings. **Known misclassification:** an infobox label whose value is text, not a number, followed by a long sentence ("Operating area", C22), or an infobox value such as "HIV disease, HIV infection" before prose. These are counted as headings, not lost. |
| List items | Now separate (e.g. "fever", "running nose", "red and watery eyes"). Before: dropped, or merged with neighbours. |

## Effect on the existing pipeline (measured separately)

### Retrieval candidates (`retrieval.json`; `scripts/r3_splitter_retrieval.py`)

Same `rank_passages` and MiniLM, same 58 cases; old vs new passages after P2:

| | Before | After |
|---|---|---|
| Classifier calls (candidates), 58 cases | 360 | **367** |
| Case-source pairs whose candidate list changed | | 71 / 101 |
| Annotator A, labelled passages retrieved | 67 / 87 | **70 / 87** |
| Annotator A, labelled "contradicts" retrieved | 29 / 39 | **32 / 39** |
| Annotator B, labelled passages retrieved | 70 / 91 | **74 / 91** |
| Annotator B, labelled "contradicts" retrieved | 28 / 35 | **30 / 35** |

**Gained:**
- **A:** C07#26, C24#9, C26#23, C32#12, all "contradicts". C26 and C32 were segmentation failures,
  and C24's passage was hard-wrapped.
- **B:** C07#26, C25#9, C26#23, C32#12, C34#11.

**Lost, under both label sets: C51#18 ("The deforestation rate was estimated at 10.9 million ha per
year …").**
- **Before:** the decimal bug had fused this sentence with "An estimated 489 million ha of forest
  has been lost … the rate of loss has slowed", and that merged chunk ranked in the top-k.
- **After:** the correct single sentence ranks just below the (unchanged) cut-off.
- This is a ranking consequence of correct segmentation, not a segmentation error. Ranking was not
  changed.

### Evidence judgement path, rules only (`rules-58.json`)

`scripts/r3_validation.py` without a model on the same 58 cases:
- **58/58 statuses identical** to the P2 rules-only run, and accuracy is unchanged (9/58).
- Evidence items go from 228 to 233; quotes verified 233/233.
- The model path was **not** re-run: that needs Qwen, and was not part of this authorisation.
  Candidates changed for 71 of 101 case-source pairs, so model-mode results may differ (*not
  measured*).

## Tests

11 new tests in `tests/test_evidence.py`:
- decimal points, URLs and domains;
- abbreviations, initials and list numbers;
- lines without final punctuation;
- label + value;
- hard wraps, paragraphs and lists;
- headings and markup classified, not candidates;
- citation markers after a sentence end;
- reference classification;
- invariants on 300 generated documents;
- long unpunctuated runs;
- the coverage invariant and the 15 recovered labelled passages on the 26-source snapshot (skipped
  when the local snapshot is absent).

All 8 P2 tests and the earlier passage tests pass unchanged.

**Full suite: 622 passed.**
