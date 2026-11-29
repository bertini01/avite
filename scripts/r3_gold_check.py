"""Validates HUMAN gold extraction records against the blank templates (form and provenance only).

Human answers live ONLY in evaluation/r3/post/p3/benchmark/gold_human.json (written by
scripts/r3_annotate.py from the annotator's own typing); the templates stay blank and model outputs
are written elsewhere. Checks:
  * every filled text span occurs verbatim at its origin: passage, context:heading, context:previous,
    context:section, metadata:title, metadata:alias (approved alias table entry);
  * value, items, negation_cue and characterization come from the passage;
  * statement_type is one of the schema values.
Never checks whether an answer is "right": that is the annotator's and the PO's judgement.
Exit code 1 on any provenance error.

Usage: py scripts/r3_gold_check.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "evaluation" / "r3" / "post" / "p3" / "benchmark"
TYPES = ("asserted", "negated", "attributed_statement", "reported_belief", "correction", "hypothetical")
PASSAGE_ONLY = {"value", "items", "negation_cue", "characterization"}
SPAN_FIELDS = ("entity", "measure", "value", "period")


def places(p: dict) -> dict[str, str]:
    """Where a span may come from, for one template passage, in search order."""
    where = {"passage": p["passage"]["text"]}
    for name in ("heading", "previous"):
        if p["context"].get(name):
            where[f"context:{name}"] = p["context"][name]["text"]
    if p["context"]["section"].get("text"):
        where["context:section"] = p["context"]["section"]["text"]
    where["metadata:title"] = p["title"]
    return where


def locate(text: str, p: dict, aliases: dict) -> str | None:
    """The first origin where ``text`` occurs verbatim, or None."""
    for origin, body in places(p).items():
        if text in body:
            return origin
    if text in aliases.get(p["title"], []):
        return "metadata:alias"
    return None


def validate_fact(f: dict, p: dict, aliases: dict) -> list[str]:
    errors = []
    where = places(p)
    if f.get("statement_type") not in TYPES:
        errors.append(f"statement_type {f.get('statement_type')!r}")
    for field in SPAN_FIELDS:
        span = f.get(field) or {}
        text, origin = span.get("text", ""), span.get("origin", "")
        if not text:
            continue
        if field in PASSAGE_ONLY and origin != "passage":
            errors.append(f"{field} must come from the passage")
        ok = (text in aliases.get(p["title"], [])) if origin == "metadata:alias" else (origin in where and text in where[origin])
        if not ok:
            errors.append(f"{field} {text!r} not found at {origin!r}")
    for field in ("negation_cue", "characterization", "list_cue"):
        if f.get(field) and f[field] not in p["passage"]["text"]:
            errors.append(f"{field} {f[field]!r} is not verbatim in the passage")
    for field in ("attribution", "corrects"):
        if f.get(field) and not any(f[field] in v for v in where.values()):
            errors.append(f"{field} {f[field]!r} is not verbatim")
    for item in f.get("items", []):
        if item not in p["passage"]["text"]:
            errors.append(f"list item {item!r} is not verbatim in the passage")
    for q in f.get("qualifiers", []):
        if not any(q in v for v in where.values()):
            errors.append(f"qualifier {q!r} is not verbatim")
    return errors


def load(templates: Path, gold: Path, alias_file: Path):
    data = json.loads(templates.read_text(encoding="utf-8"))
    human = json.loads(gold.read_text(encoding="utf-8")) if gold.exists() else {"records": {}}
    raw = json.loads(alias_file.read_text(encoding="utf-8")) if alias_file.exists() else {}
    aliases = {k: v for k, v in raw.items() if not k.startswith("_")}
    return data, human, aliases


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--templates", default=str(BENCH / "gold_templates.json"))
    ap.add_argument("--gold", default=str(BENCH / "gold_human.json"))
    ap.add_argument("--aliases", default=str(BENCH / "aliases.json"))
    args = ap.parse_args()
    data, human, aliases = load(Path(args.templates), Path(args.gold), Path(args.aliases))
    errors, pending, approved, checked = [], [], 0, 0
    for e in data["examples"]:
        for p in e["passages"]:
            key = f"{e['id']}#{p['source']}"
            rec = human["records"].get(key)
            if rec is None:
                pending.append(key)
                continue
            approved += bool(rec.get("approved"))
            for i, f in enumerate(rec["gold"].get("facts", [])):
                checked += 1
                errors += [f"{key} fact {i}: {x}" for x in validate_fact(f, p, aliases)]
            section = p["context"]["section"].get("text") or ""
            for q in rec["gold"].get("section_qualifications", []):
                if q not in section:
                    errors.append(f"{key} section qualification not verbatim in the section: {q[:60]!r}")
    print(f"annotated {sum(len(e['passages']) for e in data['examples']) - len(pending)}, approved {approved}, "
          f"pending {len(pending)}; facts checked {checked}; errors {len(errors)}")
    for x in errors:
        print("  ERROR", x)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
