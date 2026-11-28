# Brief given to annotator A (case builder)

Verbatim, except that the local repository path is shown as `<repo>`.

```text
You are building an independent evaluation dataset for a claim-checking system. You are acting as a careful human-style annotator. Work ONLY from the source texts provided.

INPUTS (read-only):
- <repo>\data\eval\r3\manifest.json — 26 sources: id, url, title, retrieval time.
- <repo>\data\eval\r3\sources\NN.txt — the extracted text of each source (NN = 2-digit id). Total ~1.3M characters: use Grep/targeted Read, do not read everything.

FORBIDDEN (to keep the dataset independent of the system under test): do NOT open anything under <repo>\avite\, <repo>\tests\ or <repo>\scripts\, and do not look at any evaluation results. Do not use the internet. Do not run the application.

TASK: write 52-58 research claims, each checkable against a SET of 1-4 of these sources. Write them as a person would state a claim (natural wording, not copied phrases). Cover subjects: public health (sources about malaria, TB, measles, HIV), technology (M-Pesa, mobile money, Python, internet in Rwanda), economics (Rwanda, Kenya), education (Rwanda, literacy), environment (NASA/NOAA climate, deforestation, renewable energy, Volcanoes National Park, Kigali).

Include a realistic mix (don't force exact counts if the texts don't support it):
- clearly supported; clearly contradicted (the text states something incompatible, e.g. wrong year, wrong number, wrong direction of change, wrong attribution);
- contested (one source supports, another contradicts — only if the texts genuinely disagree, e.g. different figures/periods);
- insufficient (topic is covered but the texts don't settle the claim) and not-establishable (no source addresses it);
- conflicting statistics; different reporting periods; different units or definitions; negation/misleading context (e.g. a sentence that mentions the claim's words but says the opposite or something narrower);
- multiple independent sources agreeing (e.g. WHO + CDC + Wikipedia);
- copied content: sources 25 (ReliefWeb) and 26 (WHO) are the SAME press release republished — include at least 2 claims whose evidence sits in both, and note that they are not independent;
- irrelevant sources deliberately included in a claim's source set.
Aim for at least 12 contradicted cases and at least 6 contested cases if the texts allow; record honestly if they don't.

For EACH claim, record per source in its set: the relation of that source to the claim (supports | contradicts | context | insufficient | unrelated) and, when not "unrelated", the single most relevant passage COPIED CHARACTER-FOR-CHARACTER from the .txt file (a full sentence or clause, 20-400 characters; it will be verified by exact substring matching — copy exactly, including punctuation, spaces and non-ASCII characters such as non-breaking spaces or curly quotes; use Read/Grep output to copy precisely).

Then give the case-level expected label using these rules:
- supported: at least one source supports and none contradicts;
- contradicted: at least one source contradicts and none supports;
- contested: at least one supports AND at least one contradicts;
- insufficient: no source supports or contradicts.
Copied/republished sources count as ONE source for "independent" agreement, but still record each.

OUTPUT: write a JSON array to <repo>\data\eval\r3\cases_proposed.json with objects:
{"id": "C01", "subject": "...", "categories": ["contradicted", "numeric", ...], "claim": "...",
 "sources": [1, 4], "per_source": {"1": {"relation": "...", "passage": "..."}, "4": {...}},
 "expected": "supported|contradicted|contested|insufficient",
 "rationale": "why, in 1-3 sentences", "ambiguity": "any doubt or alternative reading, or empty"}
Use categories from: supported, contradicted, contested, insufficient, not_establishable, numeric, period, units_definitions, negation, multi_source_agree, disagree, copied, irrelevant.

Before finishing, re-read your file and check every passage is an exact substring of its source file (e.g. with a small Python check: for each case/source, assert passage in open(f'.../sources/{id:02d}.txt', encoding='utf-8').read()). Fix any that fail. Final answer: under 250 words — counts per expected label, per subject and per category, how many passages verified, and any category you could not fill honestly.
```
