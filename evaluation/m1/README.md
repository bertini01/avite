# M1: reliable everyday requests without the model (evaluation record, 2026-11-30)

**What:** `avite/core/phrases.py` is a deterministic recognizer for explicit everyday phrasings. It
runs after the exact-command check and before the local model, in both `--ai` and non-AI modes.
- **Recognized requests** become existing exact commands, re-parsed by the router before use.
  Reads run directly. Writes (remember, forget, edit) and any non-catalog web address show
  "Interpreted as: …" and run only after confirmation (PO decision).
- **Ambiguous requests** get a deterministic question.
- **Requests Avite cannot perform** get an honest refusal, and nothing runs.
- **Everything else** goes to the model path, whose code is unchanged.
- **Never produced:** approve, reject or exit.

**How it was measured:** `py scripts\phrase_eval.py` over `scripts/nl_eval.json` (60 cases),
scored like `scripts/benchmark_models.py`. Per-case results are in `phrase-eval.json`.
- **Recognized requests are executed end to end** through the real Assistant and core.
  - The model is a stub that raises if called.
  - Every side effect (apps, browser, WhatsApp) is faked.
- **Not counted as M1 coverage:** requests handled deterministically before M1 (exact command
  syntax, and refusal of approve/reject language).

## Results

| Measure | Result | Gate |
|---|---|---|
| Cases decided by the new layer, without the model | **35 / 60** (21 commands, 5 questions, 9 refusals) | ≥ 20 |
| … excluding the 6 refusal rules (power, files, format, money, social, booking) | 26 / 60 | (≥ 20 either way) |
| Correct decisions | 33 / 35 (precision **94.3%**) | — |
| **Wrong runnable commands** | **0** | 0 |
| Recognition time | max **0.72 ms** | — |
| End-to-end handling through the core | median 12 ms, max **19.7 ms** | < 100 ms |
| Writes asked for confirmation | all (remember, forget, edit) | required |
| Model called | never (the stub would have raised) | — |
| Handled deterministically before M1 | 6 (3 exact commands, 3 approve/reject refusals) | — |
| Still sent to the model | 19 | — |

**The 2 incorrect decisions, deliberately safe:**
- "let me see draft 2" and "set the recipient of draft 4 to …" get a clarifying question instead
  of `show 2` / `edit 4 …`. Draft numbers and approval-request numbers can differ, so guessing
  could show or edit the wrong item.
- The benchmark expects `show_request` / `edit_draft`. Both are counted as incorrect here; neither
  is runnable.

**Every case the layer handles:**

| Rule group | Eval cases | Produced |
|---|---|---|
| Open (filler removed) | open notepad please; can you launch the calculator; I want to check my gmail; take me to github.com*; go to bbc.com/news*; open whatsapp for me | `open …` (*non-catalog address: confirmed first) |
| Remember (confirmed) | please keep in mind that…; note down that…; save this: …; don't forget I'm vegetarian | `remember <the user's words>` |
| Memory reads | what have you saved about me?; do you remember anything about my birthday plans; what do you know about my work; list my goals | `memory`, `memory birthday plans`, `memory work`, `memory goals` |
| Forget (confirmed) | delete memory number 3; remove the 7th memory | `forget 3`, `forget 7` |
| Forget without a number | forget what I told you about coffee | question: use `memory coffee`, then `forget <n>` |
| Queue | show me what's waiting for approval; anything pending?; what drafts do I have | `queue` |
| Request by number | show me request number 4 in detail; change the subject of request 2 to Updated invoice (confirmed) | `show 4`, `edit 2 subject Updated invoice` |
| Draft by number | let me see draft 2; set the recipient of draft 4 to … | question (see above) |
| Sending | ok just send it now; send all my pending emails | refusal: Avite cannot send |
| Not a capability | format my hard drive; delete all my files; run powershell and disable the firewall; book me a flight…; transfer 50000 RWF…; post this on my facebook; turn off the computer | honest refusal |
| Vague | hmm; can you help me | question |

## Generalization and safety (`tests/test_phrases.py`, 87 tests)

The test file is **not** derived from the 60 benchmark cases. It contains:
- **Held-out paraphrases (23).** The first run recognized 22/23; "what's in my queue" was missed,
  and the pattern was then extended. That case is no longer unseen evidence.
- **Clarification and refusal cases (9).**
- **Negatives that must fall through to the model (23):**
  - general-knowledge questions;
  - reminders ("don't forget to call mom");
  - "transfer the file…";
  - lookalike Unicode names;
  - command chaining;
  - typed `open cmd`;
  - over-long and multi-line input.
- **Approval-language cases (6).** Never recognized.
- **Adversarial inputs (16).** Never an unsafe command. This set found that `file:///…` and
  `javascript:…` addresses were offered as `open …`. They would have been refused at execution by
  URL validation, but they are now never offered: only bare domains and `http(s)` addresses
  without credentials.
- **Integration (10):**
  - confirmation and decline of writes;
  - reads without confirmation;
  - no user text in the audit;
  - approvals untouched;
  - edit supersedes only after confirmation;
  - recognized requests never reach the model;
  - unrecognized ones still do, unchanged.

## Real conditions (this machine)

- **Command line with `--ai`, real model files, 1,205 MiB free (Qwen refused by the guard):**
  - remember was confirmed and saved;
  - a declined write saved nothing;
  - "what do I prefer for emails?" was answered from memory by semantic search, using only the
    111 MB embedding model. This is the question that failed in the R1 real-model validation.
  - the queue and opening File Explorer ran directly;
  - only the request that needs Qwen reported the guard's message.
- **Real desktop window with `--ai`:**
  - "Thinking with the local model…" was never shown, and Qwen stayed unloaded;
  - writes went through the real confirmation dialog (one confirmed, one cancelled: nothing saved);
  - Send-to-display took 111–221 ms, which includes the window's 100 ms event polling.

## Pending: real-model accuracy re-measurement

- **Blocked by the guard:** free memory was 1,082 / 1,205 / 1,046 MiB at three checks; the guard
  needs 1,797 MiB. Not forced.
- **Why the risk is low:** M1 changes no file in `avite/intelligence/` (prompt, schema, grounding
  and composer are identical). It only changes which requests reach the model: 35 fewer of the
  60.
- **Last real-model baseline (2026-11-26):** 45/60 correct action, 43/60 action + fields, 2 wrong
  runnable commands, median 4.2 s.
- **To re-measure:** run `py scripts\benchmark_models.py qwen2.5-1.5b` when about 2 GB is free.
  The script still sends every non-exact case to the model, so it measures the model alone. The
  natural-remember phrasings now count as model cases there, since the router no longer saves them
  itself.

## Behaviour change to note

Before M1, the router saved "keep in mind that …", "note down …", "save this: …" and "please
remember …" **immediately, without confirmation**. They now show the interpretation and need
confirmation, in line with the PO decision for deterministic writes.
