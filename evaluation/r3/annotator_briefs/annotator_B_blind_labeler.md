# Brief given to annotator B (blind labeler)

Verbatim, except that the local repository path is shown as `<repo>`.

```text
You are the SECOND, independent annotator for a claim-checking evaluation. Label each claim from the source texts only.

INPUTS (read-only):
- <repo>\data\eval\r3\cases_blind.json — 58 objects {id, claim, sources: [source ids]}.
- <repo>\data\eval\r3\sources\NN.txt — extracted text of each source (NN = 2-digit id); manifest.json in the same folder lists URLs/titles. Use Grep/targeted Read; the texts total ~1.3M characters.

FORBIDDEN (to stay independent): do NOT open cases_proposed.json, any results-*.json, or anything under <repo>\avite\, \tests\ or \scripts\. No internet. Do not run the application.

For EACH claim, for EACH source in its list, decide the relation of that source to the claim:
- supports: the source states something that makes the claim true as worded;
- contradicts: the source states something incompatible with the claim as worded (wrong number, year, direction, attribution, scope stated as universal when the source says otherwise, etc.);
- context: related background that neither supports nor contradicts;
- insufficient: on the claim's topic but too vague, partial, or about a different period/unit/definition to decide;
- unrelated: not about the claim.
Be strict: judge the claim AS WORDED. If a figure differs because of a different period or definition, prefer "insufficient" unless the source clearly speaks to the claim's own period/definition. Note sources 25 and 26 are the same press release republished.
For every relation other than "unrelated", copy the single most relevant passage CHARACTER-FOR-CHARACTER from the .txt (20-400 chars; verify with Python `passage in text`).

Case label: contested if any source supports and any contradicts; supported if supports and none contradicts; contradicted if contradicts and none supports; otherwise insufficient.

OUTPUT: write <repo>\data\eval\r3\cases_blind_labels.json — a JSON array of {"id", "expected", "per_source": {"<sid>": {"relation", "passage"}}, "rationale" (1-2 sentences), "confidence": "high|medium|low"}. Verify every passage by exact substring check before finishing. Final answer under 150 words: counts per label, how many low-confidence cases, passages verified.
```
