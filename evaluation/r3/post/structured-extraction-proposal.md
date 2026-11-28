# Proposal: structured evidence extraction with deterministic comparison

Status: **design only, not implemented.** This is written for a PO decision after the R3 validation.

> **Superseded in part by `p3/README.md` (P3 investigation, 2026-11-28).** That document gives the
> concrete schema, 15 worked examples, abstention conditions and testing strategy. It also corrects
> the cost estimate in section 10: about 0.7–1.1× today's model time per claim, not 1.5–2.5×.
Statements marked *estimate* have not been measured.

## 1. Problem being solved

Measured in the R3 validation (`evaluation/r3/README.md`):
- **The model's verdict decides the result, and it is biased.** In 32 re-run cases, qwen2.5-1.5b gave
  109 "supports" and 12 "contradicts". On 20 of 21 missed contradictions that reached the model, it
  answered "supports". Examples: "77% received both doses" for a claim of 84%; "one of only two
  countries" for "the only country".
- **The deterministic checks only downgrade.** They turn many false "supports" into "insufficient",
  but they cannot detect a contradiction.

The proposal moves the decision from the model to code. The model only **reads**: it copies out, word
for word, what a passage states about the claim's subject. Python then **compares**, and only when
the two statements are genuinely comparable. When it cannot be sure, it says "insufficient" and names
the reason.

## 2. Pipeline

```text
claim ──► (A) claim record   model proposes, Python verifies, user can correct ("I read your claim as …")
passage ─► (B) fact records  model extracts; every text field must be a verbatim substring of the passage
(A)+(B) ─► (C) comparability gates (Python): entity → metric/definition → unit → period → polarity
        ─► (D) value comparison (Python, stated tolerance)  ─► supports | contradicts | insufficient(reason)
all sources ─► (E) aggregation: existing compare() (independent groups, periods, duplicates) ─► status
```

The model never states a relation for claims that the records can express, never does arithmetic and
never converts units.

## 3. Records

One grammar-constrained JSON call per passage replaces today's single judgement call. The claim
record uses the same shape.

```json
{
  "about_subject": true,
  "entity":     {"text": "the WHO African Region", "kind": "place|organisation|population|thing|person"},
  "scope":      {"text": "worldwide", "kind": "geographic|population|none"},
  "metric":     {"text": "children received both doses of the measles vaccine"},
  "value":      {"text": "77%", "comparator": "exact|about|more_than|less_than|at_least|at_most|almost|range"},
  "period":     {"text": "In 2025", "kind": "year|range|as_of|cumulative|unspecified"},
  "qualifiers": ["both doses", "by their first birthday", "estimated", "compared to pre-industrial"],
  "polarity":   "affirmed|negated|attributed_belief|hypothetical|disputed",
  "quote":      "In 2025, 77% of children received both doses of the measles vaccine"
}
```

**Verification by code**, as for quotations today:
- Every `text` field, qualifier and quote must be found verbatim in the passage. Otherwise the field
  is dropped. A fabricated number therefore cannot enter.
- Numbers, scale words (thousand, million, billion), units and years are parsed by Python from the
  verbatim `value.text` and `period.text`. The model's reading of a number is never used directly.
- A **qualifier sweep** by Python: the content words within a few words of the number in the passage
  are compared with the claim's metric words. Unmatched defining words, such as "one" against "both"
  or "deaths" against "cases", are added to the qualifiers even if the model left them out.

## 4. Comparability gates

Each gate either passes or ends the comparison with **insufficient** and a stated reason. A gate
failure is never turned into a contradiction.

| Gate | Passes when | Otherwise: insufficient, because |
|---|---|---|
| Entity and scope | the same entity after normalisation (case, possessives, aliases from the source title such as "TB" = "tuberculosis"), and the same geographic or population scope | "about a different entity or area" |
| Metric and definition | metric words match and no defining qualifier conflicts (cases/deaths, one dose/both doses, users/subscriptions, baseline "20th-century average"/"pre-industrial") | "different definition: <passage qualifier> vs <claim qualifier>" |
| Unit | same unit, or a conversion in a small fixed table: thousand/million/billion, % vs percentage points (never mixed), °C/°F **differences** (×1.8, no +32 for anomalies), km²/sq mi, ha | "different or unknown unit" (currencies are never converted) |
| Period | the same year or overlapping range; "as of" claims ("current", "has now") need the source's own date | "different period: 2024 vs 2025" or "the source's date is unknown" |
| Polarity | affirmed or negated statements only | attributed beliefs ("some wrongly thought…"), hypotheticals and disputed findings are **context**, never support |

## 5. Value comparison (only after all gates pass)

- **Tolerance comes from the comparators.** "about"/"roughly" allows ±5% relative. "more than X"
  needs v > X; "almost X" means v < X; ranges must overlap. When both sides are exact, the passage's
  rounding precision is used. The tolerance used is always shown.
- **Categorical values**, such as a year, a name holding a role or a count, are compared for equality.
- **Ranks and cardinality**, such as "3rd largest" against "the largest", or "one of only two" against
  "the only", are compared as ranks.
- **Result:** supports, contradicts, or "figures close within tolerance" (reported as supports, with
  both figures shown).
- **Negation:** when a negated passage matches the claim's predicate, the result is inverted. For
  example, "cannot become infected through … kissing" against "you can catch HIV by kissing" is a
  contradiction.

## 6. Cases that must return insufficient rather than a manufactured contradiction

Rows marked † are constructed to illustrate a gate. The others quote R3 sources (case ids in brackets).

| Claim | Passage | Correct result | Gate |
|---|---|---|---|
| 84% of children received both doses (2025) [C17] | "about 84% … received one dose … by their first birthday" | insufficient for this record | definition (one dose vs both) |
| 2024 temperature 1.46 °C above the 20th-century average [C48] | "1.46 °C above the pre-industrial average" | insufficient | definition (baseline) |
| † TB kills more than 1.2 million a year (2025) | "1.25 million died in 2023" | insufficient | period |
| Kenya has a lower poverty rate than Rwanda [C38] | Rwanda's rate only | insufficient | missing value for one entity |
| † Malaria deaths in the Greater Mekong fell by 97% | "malaria deaths fell sharply" (no figure) | insufficient (direction agrees, size unknown) | missing value |
| † Rwanda had more than 10 million internet users | "10.2 million mobile subscriptions" | insufficient | definition (users vs subscriptions) |
| † M-Pesa transactions worth more than half of GDP | "KSh2.1 trillion" with no GDP figure | insufficient | unit (no conversion to a GDP share) |
| WHO certified 47 countries malaria-free [C07] | 2021 release: "39 countries and territories" | insufficient for that record; it is older | period (2021 vs 2025) |
| You can catch HIV by kissing [C15] | "some … wrongly thought one could get HIV from kissing" | context | polarity (attributed belief) |

The same cases with a comparable record do produce contradictions: 77% against 84% for both doses in
2025; 1.29 °C against 1.46 °C, both above the 20th-century average; "joined the EAC in 2007" against
2001; "3rd largest producer" against "the largest".

## 7. Conflicting sources

Records from independent source groups are compared with each other through the same gates.
- **Comparable records that disagree** make the claim **contested**, and both figures, periods and
  sources are shown.
- **Records that differ only by period** are reported as "different periods", and the newer one is
  noted, as `compare()` does today.
- **Copied or syndicated text** counts once, using the existing independent-group logic.

## 8. Claims the records cannot express

Causal claims, names or origins ("named after the snake") and effect estimates ("lifted 2% of
households out of poverty") do not fit the records. For these, the current relation judgement stays,
with one policy change: **a model-only "supports" can no longer make a claim supported.** It is shown
as "possible support, unverified; needs your review".

This bounds false support from the model, at the cost of fewer automatic "supported" results. That
trade-off is a PO decision.

## 9. Policy questions this raises (for the PO; they affect labels too)

- **Tolerance:** with ±5% for "about", "about 10.7 million" against 10.6 million (C13) is
  *consistent*, while both annotators labelled it contradicted. "95%" against "approximately 94%"
  (C02) is a similar boundary case. The tolerance must be a product decision, not a value tuned to
  match these labels.
- **Present-tense claims:** "is the current minister" can only be contradicted by a source whose date
  is known and recent.

## 10. Cost, risk and how to evaluate before building

- **Calls:** the same number of model calls as today, one per ranked passage.
- **Time per call:** larger, because the output grows from about 60 to about 150 tokens. *Estimate:*
  about 1.5–2.5× the time per call. On this machine that is about 2–3 minutes per claim instead of
  75 seconds.
- **Memory:** unchanged, with the same qwen2.5-1.5b and MiniLM. No new dependency.
- **Main risk (not measured):** whether a 1.5B model extracts these fields reliably. Verbatim
  verification stops fabricated values, but not the model picking the wrong number from a passage.
  The qualifier sweep and the gates are designed to turn such errors into insufficient, not into a
  wrong verdict.
- **Spike to measure before any build decision:**
  1. extraction only, no comparison, on the labelled passages of the 58 cases;
  2. measure field accuracy against the passages by hand, on a sample the PO reviews;
  3. then run comparison accuracy on the reviewed labels only.
  This order keeps tuning away from unreviewed labels.
- **Retrieval misses** (10 of 34 source-level misses) are not addressed by this design. They need
  passage context: the section heading or page subject attached to each sentence, and infobox lines.
  That is a separate proposal (P4).
