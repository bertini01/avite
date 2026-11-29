"""Interactive gold annotation for the 15 extraction examples (human answers only).

Everything you type is checked immediately against the passage and its context (verbatim spans,
allowed origins) and saved ONLY to evaluation/r3/post/p3/benchmark/gold_human.json. No model is
loaded and nothing is pre-filled: this tool never proposes an answer.

  py scripts\\r3_annotate.py list              progress (annotated / approved)
  py scripts\\r3_annotate.py show G01          passage, context and what the example tests
  py scripts\\r3_annotate.py annotate G01      enter or redo the gold record(s) of G01
  py scripts\\r3_annotate.py approve G01       after reviewing: mark G01's records approved

Typing rules: press Enter to leave a field empty; copy text exactly as it appears (paste is fine).
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r3_gold_check import BENCH, PASSAGE_ONLY, TYPES, load, locate, validate_fact  # noqa: E402

STATUS = "Human-authored gold extraction records ONLY (PO decision C). Written by scripts/r3_annotate.py from " \
         "the annotator's input; never by a model or by Claude. Model outputs are stored elsewhere."


def ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        raise SystemExit("\ninput ended; nothing saved for this example")


def ask_span(field: str, p: dict, aliases: dict) -> dict:
    while True:
        text = ask(f"  {field}: ")
        if not text:
            return {"text": "", "origin": ""}
        origin = locate(text, p, aliases)
        if origin is None:
            print("    not found verbatim in the passage, context, title or alias table; check the exact text")
            continue
        if field in PASSAGE_ONLY and origin != "passage":
            print(f"    {field} must come from the passage itself (found only at {origin})")
            continue
        if origin != "passage":
            print(f"    (origin: {origin})")
        return {"text": text, "origin": origin}


def ask_verbatim(field: str, body: str, allowed: str) -> str:
    while True:
        text = ask(f"  {field}: ")
        if not text or text in body:
            return text
        print(f"    not found verbatim in the {allowed}")


def ask_list(field: str, ok) -> list[str]:
    out = []
    print(f"  {field} (one per line, empty line to finish):")
    while True:
        text = ask("    - ")
        if not text:
            return out
        if ok(text):
            out.append(text)
        else:
            print("      not verbatim; not added")


def show(e: dict) -> None:
    print(f"\n=== {e['id']} ({e['case']}) tests: {e['tests']}\nCLAIM: {e['claim']}")
    for p in e["passages"]:
        ctx = p["context"]
        print(f"\n--- source #{p['source']}: {p['title']}\nPASSAGE [{p['passage']['start']}-{p['passage']['end']}]:\n"
              f"{p['passage']['text']}")
        for name in ("heading", "previous"):
            c = ctx.get(name)
            print(f"context {name}: {c['text'][:300]!r}" if c else f"context {name}: none")
        sec = ctx["section"]
        print(f"section: {sec['chars']} characters" + (" (searchable)" if sec.get("text") else " (too long; not searchable)"))


def annotate_passage(e: dict, p: dict, aliases: dict) -> dict:
    print(f"\n### {e['id']} source #{p['source']}  (claim: {e['claim']})\n{p['passage']['text']}\n")
    about = ""
    while about not in ("y", "n"):
        about = ask("Does the passage state anything about the claim's subject? [y/n]: ").lower()
    facts = []
    while about == "y" and len(facts) < 3 and ask(f"Add fact {len(facts) + 1}? [y/n]: ").lower() == "y":
        f = {"entity": ask_span("entity", p, aliases), "measure": ask_span("measure", p, aliases),
             "value": ask_span("value", p, aliases),
             "items": ask_list("items (list entries)", lambda t: t in p["passage"]["text"]),
             "list_cue": ask_verbatim("list_cue", p["passage"]["text"], "passage"),
             "period": ask_span("period", p, aliases),
             "qualifiers": ask_list("qualifiers", lambda t: locate(t, p, aliases) is not None)}
        print("  statement_type: " + "  ".join(f"{i + 1}={t}" for i, t in enumerate(TYPES)))
        choice = ""
        while not (choice.isdigit() and 1 <= int(choice) <= len(TYPES)):
            choice = ask("  choose 1-6: ")
        f["statement_type"] = TYPES[int(choice) - 1]
        anywhere = " ".join([p["passage"]["text"], p["title"]] + [(p["context"].get(n) or {}).get("text", "")
                                                                   for n in ("heading", "previous")])
        f["attribution"] = ask_verbatim("attribution (who states/believes it)", anywhere, "passage or context")
        f["characterization"] = ask_verbatim("characterization (e.g. 'wrongly')", p["passage"]["text"], "passage")
        f["negation_cue"] = ask_verbatim("negation_cue", p["passage"]["text"], "passage")
        f["corrects"] = ask_verbatim("corrects (the belief a correction refers to)", anywhere, "passage or context")
        f["notes"] = ask("  notes (optional): ")
        problems = validate_fact(f, p, aliases)
        if problems:
            print("  NOT added:", "; ".join(problems))
            continue
        facts.append(f)
    quals = []
    section = p["context"]["section"].get("text") or ""
    if section:
        quals = ask_list("section qualifications: sentences in this section that dispute or qualify the passage",
                         lambda t: t in section)
    notes = ask("Notes for this passage (optional): ")
    status = "needs_discussion" if ask("Mark as needs_discussion? [y/N]: ").lower() == "y" else "annotated"
    return {"gold": {"about": about == "y", "facts": facts, "section_qualifications": quals}, "notes": notes,
            "status": status}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("list", "show", "annotate", "approve"))
    ap.add_argument("example", nargs="?")
    ap.add_argument("--gold", default=str(BENCH / "gold_human.json"))
    args = ap.parse_args()
    gold_path = Path(args.gold)
    data, human, aliases = load(BENCH / "gold_templates.json", gold_path, BENCH / "aliases.json")
    human.setdefault("_status", STATUS)
    examples = {e["id"]: e for e in data["examples"]}
    if args.action == "list":
        for e in data["examples"]:
            states = []
            for p in e["passages"]:
                r = human["records"].get(f"{e['id']}#{p['source']}")
                states.append("-" if r is None else ("approved" if r.get("approved") else r.get("status", "annotated")))
            print(f"{e['id']} {e['case']:<4} {', '.join(states):<24} {e['tests']}")
        return
    if args.example not in examples:
        raise SystemExit(f"unknown example; choose one of {', '.join(examples)}")
    e = examples[args.example]
    if args.action == "show":
        show(e)
        return
    if args.action == "approve":
        keys = [f"{e['id']}#{p['source']}" for p in e["passages"]]
        missing = [k for k in keys if k not in human["records"]]
        if missing:
            raise SystemExit(f"not annotated yet: {', '.join(missing)}")
        for k in keys:
            print(json.dumps(human["records"][k]["gold"], indent=1, ensure_ascii=False))
        if ask("Approve these records as gold? Type 'yes': ").lower() != "yes":
            raise SystemExit("not approved")
        for k in keys:
            human["records"][k].update(approved=True, approved_by=getpass.getuser(),
                                       approved_at=datetime.now().isoformat(timespec="seconds"))
    else:
        show(e)
        for p in e["passages"]:
            key = f"{e['id']}#{p['source']}"
            if key in human["records"] and ask(f"\n{key} already annotated. Redo it? [y/N]: ").lower() != "y":
                continue
            rec = annotate_passage(e, p, aliases)
            rec.update(annotator=getpass.getuser(), annotated_at=datetime.now().isoformat(timespec="seconds"),
                       approved=False)
            human["records"][key] = rec
            gold_path.write_text(json.dumps(human, indent=1, ensure_ascii=False), encoding="utf-8")
            print(f"saved {key} to {gold_path.name} (not yet approved)")
    gold_path.write_text(json.dumps(human, indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
