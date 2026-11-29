"""Builds the human gold-extraction benchmark templates (PO decision C, 2026-11-29). Text only; no model.

For each selected example it takes the EVIDENCE PASSAGE exactly as the current splitter produces it,
plus its context (nearest heading, previous text segment, page title, section bounds), all with exact
document offsets, and writes a BLANK gold record for a human annotator. No gold answer is filled in.
Every passage and context span is verified against the stored text (exit code 1 on any mismatch).

Usage: py scripts/r3_gold_templates.py --out evaluation/r3/post/p3/benchmark/gold_templates.json
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.hands.research.evidence import TEXT_KINDS, evidence_passages, reference_spans, segments  # noqa: E402
from avite.hands.research.sources import ResearchLibrary, SourceRepository  # noqa: E402
from avite.memory.database import Database  # noqa: E402

# (id, case, claim source of truth = cases_proposed, [(source, a phrase that occurs in the passage)], what it tests)
SELECTION = [
    ("G01", "C17", [(6, "77% of children received both doses")], "numbers; definitions: one dose vs both doses in one sentence"),
    ("G02", "C13", [(2, "10.6 million people fell ill with TB")], "numbers and stated precision; 'estimated'"),
    ("G03", "C02", [(1, "95% (579 000) of malaria deaths")], "round numbers (579 000); several facts in one sentence; cases vs deaths"),
    ("G04", "C12", [(2, "1.13 million people died from tuberculosis"), (5, "caused 1.23 million deaths")],
     "different measurement periods; conflicting sources; subject from the title"),
    ("G05", "C50", [(15, "Global sea level rose about 8 inches")], "units: a value with a parenthetical conversion"),
    ("G06", "C48", [(16, "The global average surface temperature was 2.32 Fahrenheit")],
     "units (°F/°C) and definitions (two baselines); period available only from context"),
    ("G07", "C15", [(21, "cannot become infected with HIV")], "negation in the source's own voice"),
    ("G08", "C15", [(22, "wrongly thought one could get HIV from kissing")],
     "historical belief with a source characterization ('wrongly')"),
    ("G09", "C46", [(16, "According to the annual report from NOAA")], "attribution: 'according to NOAA'"),
    ("G10", "C22", [(7, "It has since expanded to Tanzania")], "list of places; subject 'It' from context or title"),
    ("G11", "C31", [(12, "Kenya is the dominant trade partner for Uganda")], "multiple entities with values in one sentence"),
    ("G12", "C19", [(7, "The full commercial launch was initiated in March 2007")], "subject available only from title/context"),
    ("G13", "C26", [(23, "5.5 million individual users")],
     "infobox label + value (recovered by the splitter fix); subject from the title"),
    ("G14", "C14", [(21, "claimed an estimated 44.2 million lives to date"), (22, "43.2 million total deaths")],
     "conflicting sources; cumulative totals; an infobox label as context"),
    ("G15", "C21", [(7, "The much cited result of the paper was that")],
     "a reported study finding; a later qualification elsewhere in the same section"),
]

FACT_TEMPLATE = {
    "entity": {"text": "", "origin": ""},
    "measure": {"text": "", "origin": ""},
    "value": {"text": "", "origin": "passage"},
    "items": [],
    "list_cue": "",
    "period": {"text": "", "origin": ""},
    "qualifiers": [],
    "statement_type": "",
    "attribution": "",
    "characterization": "",
    "negation_cue": "",
    "corrects": "",
    "notes": "",
}


def context_for(document: str, segs, passage) -> dict:
    spans = reference_spans(document)
    inside = lambda s, e: any(a <= s and e <= b for a, b in spans)  # noqa: E731
    before = [s for s in segs if s.end <= passage.start and not inside(s.start, s.end)]
    heading = next((s for s in reversed(before) if s.kind == "heading"), None)
    previous = next((s for s in reversed(before) if s.kind in TEXT_KINDS), None)
    after_heads = [s for s in segs if s.kind == "heading" and s.start >= passage.end]
    sec_start = heading.end if heading else 0
    sec_end = after_heads[0].start if after_heads else len(document)
    span = lambda s: {"start": s.start, "end": s.end, "text": document[s.start:s.end]} if s else None  # noqa: E731
    section = {"start": sec_start, "end": sec_end, "chars": sec_end - sec_start}
    if sec_end - sec_start <= 3000:
        section["text"] = document[sec_start:sec_end]
    return {"heading": span(heading), "previous": span(previous), "section": section}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--snapshot", default=str(ROOT / "data" / "eval" / "r3" / "avite.db"))
    args = ap.parse_args()
    cases = {c["id"]: c for c in json.loads((ROOT / "evaluation/r3/cases_proposed.json").read_text(encoding="utf-8"))}
    problems, examples = [], []
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(args.snapshot, Path(tmp) / "s.db")
        db = Database(Path(tmp) / "s.db")
        lib = ResearchLibrary(SourceRepository(db), None)
        for gid, cid, picks, tests in SELECTION:
            entry = {"id": gid, "case": cid, "claim": cases[cid]["claim"], "tests": tests, "passages": [],
                     "status": "awaiting human annotation", "annotator": None, "annotated_at": None,
                     "po_review": {"approved": False, "reviewer": None, "notes": ""}}
            for sid, needle in picks:
                doc = lib.document(sid).text
                plist = evidence_passages(doc)
                hit = [p for p in plist if needle in p.text]
                if len(hit) != 1:
                    problems.append(f"{gid} #{sid}: {len(hit)} evidence passages contain {needle!r}")
                    continue
                p = hit[0]
                if doc[p.start:p.end] != p.text:
                    problems.append(f"{gid} #{sid}: offsets do not reproduce the passage")
                ctx = context_for(doc, segments(doc), p)
                for name in ("heading", "previous"):
                    c = ctx[name]
                    if c and doc[c["start"]:c["end"]] != c["text"]:
                        problems.append(f"{gid} #{sid}: {name} offsets wrong")
                entry["passages"].append({
                    "source": sid, "title": lib.get(sid).title,
                    "passage": {"start": p.start, "end": p.end, "text": p.text},
                    "context": ctx,
                    "gold": {"about": None, "facts": [], "section_qualifications": []},
                })
            examples.append(entry)
        db.close()
    out = {
        "status": "BLANK gold templates for human annotation (PO decision C). No gold answer has been filled in; "
                  "no model output is used as gold. Passages are exactly as the current splitter produces them, "
                  "with document offsets; check them with the stored sources before annotating.",
        "fact_template": FACT_TEMPLATE,
        "examples": examples,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    md = ["# Gold extraction benchmark: passages for review",
          "",
          "Generated by `scripts/r3_gold_templates.py` from the R3 snapshot with the current splitter. Offsets are "
          "document character offsets. **No gold answers are filled in.** Context is shown for reference and is never "
          "part of the passage.", ""]
    for e in examples:
        md += [f"## {e['id']} ({e['case']}): {e['tests']}", "", f"**Claim:** {e['claim']}", ""]
        for p in e["passages"]:
            ctx = p["context"]
            md += [f"**Source #{p['source']}**: {p['title']}", "",
                   f"Passage, offsets {p['passage']['start']}-{p['passage']['end']}:", "", "```text",
                   p["passage"]["text"], "```", ""]
            for name in ("heading", "previous"):
                c = ctx[name]
                md.append(f"- context {name}: " + (f"`{c['text'][:300]}` ({c['start']}-{c['end']})" if c else "none"))
            sec = ctx["section"]
            md.append(f"- section: offsets {sec['start']}-{sec['end']} ({sec['chars']} characters"
                      + ("; text in gold_templates.json)" if "text" in sec else "; too long to inline, read from the source)"))
            md.append("")
    (Path(args.out).parent / "passages.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"examples {len(examples)}, passages {sum(len(e['passages']) for e in examples)}, problems {len(problems)}")
    for x in problems:
        print("  PROBLEM", x)
    for e in examples:
        for p in e["passages"]:
            print(f"{e['id']} #{p['source']} [{p['passage']['start']}-{p['passage']['end']}] {p['passage']['text'][:90]!r}"
                  f" | heading={((p['context']['heading'] or {}).get('text') or '')[:40]!r}")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
