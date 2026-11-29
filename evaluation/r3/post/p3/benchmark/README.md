# Gold extraction benchmark: blank templates for human annotation (PO decision C, 2026-11-29)

**Status:** prepared, **not annotated**. No gold answer has been filled in, no model output is used
as gold, and nothing has been evaluated. The PO reviews and approves every record before use.

| File | Contents |
|---|---|
| `passages.md` | the 15 examples (17 passages), for reading |
| `gold_templates.json` | per passage: the exact passage with offsets, its context (heading, previous segment, bounded section) with offsets, the page title, and an **empty** `gold` record |
| `aliases.json` | the **proposed** maintained alias table (decision 4); needs PO approval |
| `../schema.json` | schema revision 3, which the gold records follow (`fact_template` in `gold_templates.json`) |

**Tooling:**
- `scripts/r3_gold_templates.py` builds the templates. Every passage is exactly what the current
  splitter produces, and every offset is verified.
- `scripts/r3_gold_check.py` validates filled-in records: form and provenance only. Every span must
  be verbatim at its stated origin.

## The 15 examples

| # | Case | Source(s) | What it tests (the PO's categories) |
|---|---|---|---|
| G01 | C17 | #6 | **the one-dose / two-dose trap**; numbers |
| G02 | C13 | #2 | numbers and stated precision ("an estimated 10.6 million") |
| G03 | C02 | #1 | round numbers ("579 000", precision unknown under decision 3); several facts in one sentence (cases vs deaths) |
| G04 | C12 | #2, #5 | **different measurement periods** (2025 vs 2024); **conflicting sources**; subject from the title |
| G05 | C50 | #15 | **units**: a value with a parenthetical conversion |
| G06 | C48 | #16 | **units and definitions** (°F/°C, two baselines); the period only in the heading |
| G07 | C15 | #21 | **negation** in the source's own voice |
| G08 | C15 | #22 | **historical belief**, with the source's characterization "wrongly" (decision 1: not a correction) |
| G09 | C46 | #16 | **attribution**: "According to the annual report from NOAA …" |
| G10 | C22 | #7 | **a list** ("expanded to …"); subject "It" from context or title |
| G11 | C31 | #12 | **multiple entities**: Uganda and Rwanda, each with values |
| G12 | C19 | #7 | **subject from title or context** only (the splitter keeps this sentence together with the one before it) |
| G13 | C26 | #23 | an infobox label + value (**recovered by the splitter fix**); subject from the title |
| G14 | C14 | #21, #22 | **conflicting sources**: cumulative totals with different reporting dates (decision 5); an infobox label as context; HIV/AIDS via the alias table |
| G15 | C21 | #7 | a reported study finding (attributed statement); a **later qualification in the same section** (decision 6) |

**Sources of the passages:**
- All passages are from the 26-source R3 snapshot.
- All 15 cases also appear among the P3 design examples (`../examples.json`). The design examples
  carry no gold extraction records, only rule-based expectations.
- **Expected results in `../examples.json` must not be copied into gold records.** The annotator
  works from the passage alone.

## How to annotate (for the human annotator)

1. **Read the claim, then the passage.** The context and section are reference material only.
2. **Record `about`:** does the passage state anything about the claim's subject (yes/no)?
3. **For each fact the passage states about the claim's subject** (up to 3), fill a copy of
   `fact_template`:
   - **Text fields:** copy every text field exactly from where it appears, and set its `origin` to
     `passage`, `context:heading`, `context:previous`, `context:section`, `metadata:title` or
     `metadata:alias`.
   - **Passage-only fields:** `value`, `items`, `negation_cue` and `characterization` must come
     from the passage.
   - **`statement_type`:** one of `asserted`, `negated`, `attributed_statement`, `reported_belief`,
     `correction` or `hypothetical`. The definitions are in `../schema.json`, under
     `field_meaning`.
   - **Lists:** each item goes in `items`, and the words that say whether the list is complete go
     in `list_cue`.
   - **Multiple entities** (G11): one fact per entity.
   - **Beliefs:** a characterization such as "wrongly" goes in `characterization`; it is **not** a
     correction. Only a separate clause in the source's own voice is a `correction`.
4. **Section qualifications (G15, and any other example where they apply):** copy into
   `section_qualifications` any sentence of the bounded section that disputes or qualifies the
   passage, with its offsets.
5. **Unclear cases:** write the reason in `notes`, and set `status` to `needs_discussion`.
6. **Validate** with `py scripts\r3_gold_check.py`. The PO then reviews the record and sets
   `po_review.approved`.

## Annotating with the tool (recommended)

```powershell
py scripts\r3_annotate.py list            # progress
py scripts\r3_annotate.py show G01        # read the example first
py scripts\r3_annotate.py annotate G01    # type the answers; every span is checked as you type
py scripts\r3_annotate.py approve G01     # after review
```

**Where the answers go:** only to `gold_human.json`, with the annotator's user name and a timestamp.
That file is created by the first annotation. No model output and nothing pre-filled ever goes
there. `gold_templates.json` stays blank.

## Conventions (formatting rules, not answers; decide any change once and apply it everywhere)

1. **Facts:** record each fact the passage states about the claim's **subject** (up to 3), not only
   facts about the claim's exact measure. Comparing measures is the comparison layer's job, not the
   annotator's.
2. **value:** copy the number with its unit or scale words. Include an approximation or comparator
   word directly before it ("about 84%", "more than 1.2 million"). Include a parenthetical directly
   after it **only** if it restates the same quantity in another unit ("8 inches (20
   centimeters)"). Treat any other parenthetical figure as a separate fact, if you record it.
3. **"estimated", "an estimated":** a qualifier, not part of the value.
4. **entity:** the shortest phrase naming who or what, copied as written ("children", "the WHO
   African Region"). Leave it empty if the passage does not state it, unless the context or the
   title supplies it; the tool records the origin.
5. **period:** the time words as written, including a leading preposition ("In 2025", "in the last
   century").
6. **Empty means not stated.** Never type words that are not in the source.
7. **When unsure:** choose the reading you would defend, explain it in `notes`, and mark the passage
   `needs_discussion`.

## How the gold records will be used (after PO approval; not started)

- **Extraction accuracy only:** per field and per origin, against the approved gold records. This
  uses the chosen isolation mode, with every passage run in two orders, and outputs must be
  byte-identical.
- **Comparison accuracy is measured separately,** with the approved gold records as input to the
  comparison rules. No model is involved.
- **Never used:**
  - Claude- or model-generated outputs as gold;
  - unapproved records;
  - the AI annotators' case labels, as a substitute for extraction gold.
- **Size:** 15 examples are enough for a first spike, but not to estimate accuracy precisely. A
  larger set (for example, all 178 labelled passages) can be built with the same tooling once the PO
  approves the method.
