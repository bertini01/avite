"""Validates HUMAN-filled gold extraction records (evaluation/r3/post/p3/benchmark/gold_templates.json).

Checks only form and provenance, never correctness of judgement:
  * every filled text span occurs verbatim at its stated origin: passage, context:heading,
    context:previous, context:section (the bounded section), metadata:title, metadata:alias;
  * value, items, negation_cue and characterization come from the passage;
  * statement_type is one of the schema values; list items are verbatim;
  * examples still awaiting annotation are reported, not failed.
Exit code 1 on any provenance error.

Usage: py scripts/r3_gold_check.py [--file evaluation/r3/post/p3/benchmark/gold_templates.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TYPES = {"asserted", "negated", "attributed_statement", "reported_belief", "correction", "hypothetical"}
PASSAGE_ONLY = {"value", "items", "negation_cue", "characterization"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(ROOT / "evaluation/r3/post/p3/benchmark/gold_templates.json"))
    ap.add_argument("--aliases", default=str(ROOT / "evaluation/r3/post/p3/benchmark/aliases.json"))
    args = ap.parse_args()
    data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    aliases = json.loads(Path(args.aliases).read_text(encoding="utf-8")) if Path(args.aliases).exists() else {}
    errors, pending, checked = [], [], 0
    for e in data["examples"]:
        for p in e["passages"]:
            gold = p["gold"]
            if gold.get("about") is None:
                pending.append(f"{e['id']} #{p['source']}")
                continue
            where = {"passage": p["passage"]["text"], "metadata:title": p["title"]}
            for name in ("heading", "previous"):
                if p["context"].get(name):
                    where[f"context:{name}"] = p["context"][name]["text"]
            if p["context"]["section"].get("text"):
                where["context:section"] = p["context"]["section"]["text"]
            for i, f in enumerate(gold.get("facts", [])):
                checked += 1
                tag = f"{e['id']} #{p['source']} fact {i}"
                if f.get("statement_type") not in TYPES:
                    errors.append(f"{tag}: statement_type {f.get('statement_type')!r}")
                for field in ("entity", "measure", "value", "period"):
                    span = f.get(field) or {}
                    text, origin = span.get("text", ""), span.get("origin", "")
                    if not text:
                        continue
                    if field in PASSAGE_ONLY and origin != "passage":
                        errors.append(f"{tag}: {field} must come from the passage")
                    if origin == "metadata:alias":
                        ok = text in aliases.get(p["title"], [])
                    else:
                        ok = origin in where and text in where[origin]
                    if not ok:
                        errors.append(f"{tag}: {field} {text!r} not found at {origin!r}")
                for field in ("negation_cue", "characterization", "list_cue", "attribution", "corrects"):
                    text = f.get(field) or ""
                    if text and text not in p["passage"]["text"] and not (field in ("attribution", "corrects")
                                                                         and any(text in v for v in where.values())):
                        errors.append(f"{tag}: {field} {text!r} is not verbatim")
                for item in f.get("items", []):
                    if item not in p["passage"]["text"]:
                        errors.append(f"{tag}: list item {item!r} is not verbatim in the passage")
                for q in f.get("qualifiers", []):
                    if q not in p["passage"]["text"] and not any(q in v for v in where.values()):
                        errors.append(f"{tag}: qualifier {q!r} is not verbatim")
    print(f"facts checked {checked}; passages awaiting annotation {len(pending)}; errors {len(errors)}")
    for x in errors:
        print("  ERROR", x)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
