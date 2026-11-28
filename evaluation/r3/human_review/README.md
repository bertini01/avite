# Human-reviewed R3 labels (PO decision 6, 2026-11-28)

This is a **separate** label set, filled in by human review. Nothing in it is AI-written.
- **Not modified:** the two AI annotators' labels (`../cases_proposed.json`,
  `../cases_blind_labels.json`), their agreed subset (`../cases_consensus.json`) and the review
  queue (`../review_queue.json`).
- **Never replaced:** a reviewed label is added here; the original AI labels are not overwritten.
- **Status:** **no case reviewed yet.** All 58 entries are `not_reviewed`, with `expected: null`.

## Review order

| Group | Cases | Why |
|---|---|---|
| 1 | C03, C07, C14, C31, C21 | the annotators disagree |
| 2 | C02, C22, C46 | low confidence |
| 3 | the other 33 cases of `../review_queue.json` | annotator A noted an ambiguity |
| 4 | the 17 cases not in the queue | optional |

`labels.json` lists the cases in this order.

## Entry format (`labels.json`)

```json
{
  "id": "C07", "priority_group": 1, "claim": "…", "sources": [25, 26, 27],
  "status": "not_reviewed | reviewed | needs_discussion",
  "expected": "supported | contradicted | contested | insufficient | null",
  "per_source": {"27": {"relation": "supports", "passage": "<exact text from the stored source>"}},
  "review_notes": "why, including any policy the label depends on (e.g. a tolerance)",
  "supporting_evidence": [{"source": 27, "passage": "<exact text>", "note": "…"}],
  "reviewer": "<name or initials>", "reviewed_at": "YYYY-MM-DD"
}
```

- **Passages** must be copied exactly from the stored source text, as for the AI labels. They are
  checked by script before use.
- **A label that depends on an undecided policy** must say so in `review_notes`. Examples: the
  approximate-value rule, or a subject taken from the page title.

## How the label sets are used

- **Every evaluation is reported per label set:** AI annotator A, AI annotator B, the agreed set,
  and the human-reviewed set.
- **Only cases with `status: reviewed` count.** The denominators say how many cases that is.
- **Tuning is allowed only on human-reviewed cases.**
  - Any rule changed after looking at results is re-measured on reviewed cases that were not used
    to make the change.
  - Nothing is tuned to unreviewed cases.
