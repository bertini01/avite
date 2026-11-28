"""Passage-context probe (PO decision 4, 2026-11-28). See evaluation/r3/post/p3/context/README.md.

Question: does attaching the section heading and/or the immediately preceding sentence to a passage
help RETRIEVAL (the labelled passage is among the passages sent to the classifier) and/or the
information available for EXTRACTION (the claim's year or entity, missing from the passage, is
present in the context)?

The original passage and its offsets are never changed. Context is used only as extra scoring text
(ranking) and reported separately, with its own offsets. Nothing is implemented in the product.

Context rules (fixed before measuring, not tuned to labels):
  heading   - the nearest line above the passage that is a heading: a line followed by "[edit]"
              (Wikipedia), or a line of at most 80 characters that does not end with . , ; and is
              followed by a non-empty line (other sites; includes FAQ questions and infobox labels
              such as "Deaths", "Internet users:"). The "[edit]" marker and a trailing "¶" are stripped.
  previous  - the passage immediately before this one in passages() order, if it is not the heading.
  Neither may come from inside a reference span (P2).

MiniLM only; no Qwen is loaded.

Usage: py scripts/r3_context_probe.py --out data/eval/r3/post/context/probe.json
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.config import Settings  # noqa: E402
from avite.hands.research.evidence import (MAX_SOURCES, Passage, evidence_passages, rank_passages,  # noqa: E402
                                           reference_spans)
from avite.hands.research.sources import ResearchLibrary, SourceRepository  # noqa: E402
from avite.intelligence.model_manager import ModelManager  # noqa: E402
from avite.intelligence.model_registry import get_model  # noqa: E402
from avite.memory.database import Database  # noqa: E402

_YEAR = re.compile(r"\b(1[89]\d\d|20\d\d)\b")
_CAP = re.compile(r"\b([A-Z][A-Za-z-]{2,})")


def headings(document: str) -> list[tuple[int, int, str]]:
    lines = document.split("\n")
    out, pos = [], 0
    offs = []
    for line in lines:
        offs.append(pos)
        pos += len(line) + 1
    for i, line in enumerate(lines):
        text = line.strip()
        if not text or text == "[edit]":
            continue
        nxt = next((x.strip() for x in lines[i + 1:i + 3] if x.strip()), "")
        if nxt == "[edit]" or (len(text) <= 80 and not text.endswith((".", ",", ";")) and nxt):
            clean = text.rstrip("¶").strip()
            start = offs[i] + line.find(text)
            out.append((start, start + len(clean), clean))
    return out


def context(document: str, plist: list[Passage], idx: int, heads, spans) -> dict:
    p = plist[idx]
    inside = lambda s, e: any(a <= s and e <= b for a, b in spans)  # noqa: E731
    head = next(((s, e, t) for s, e, t in reversed(heads) if e <= p.start and not inside(s, e)), None)
    prev = plist[idx - 1] if idx > 0 else None
    if prev is not None and (inside(prev.start, prev.end) or (head and prev.start <= head[0] < prev.end + 1)):
        prev = None
    return {"heading": {"start": head[0], "end": head[1], "text": head[2]} if head else None,
            "previous": {"start": prev.start, "end": prev.end, "text": prev.text} if prev else None}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--snapshot", default=str(ROOT / "data" / "eval" / "r3" / "avite.db"))
    args = ap.parse_args()
    labels = {name: {c["id"]: c for c in json.loads((ROOT / "evaluation" / "r3" / f"{name}.json").read_text(encoding="utf-8"))}
              for name in ("cases_proposed", "cases_blind_labels")}
    embedder = ModelManager(get_model("minilm-l6"), Settings.load().models_dir, idle_unload_seconds=0, memory_check="warn")
    modes = ("none", "heading", "previous", "both")
    rows = []
    calls_total = {m: 0 for m in modes}  # classifier calls each mode would cause, over all 58 cases
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(args.snapshot, Path(tmp) / "s.db")
        db = Database(Path(tmp) / "s.db")
        library = ResearchLibrary(SourceRepository(db), None)
        docs = {}
        for cid, case in labels["cases_proposed"].items():
            print(f"{cid} ...", flush=True)
            sources = [library.get(i) for i in case["sources"]]
            sources = [s for s in sources if s is not None and s.status == "ok"][:MAX_SOURCES]
            for s in sources:
                if s.id not in docs:
                    text = library.document(s.id).text
                    plist = evidence_passages(text)
                    spans = reference_spans(text)
                    heads = headings(text)
                    docs[s.id] = (text, plist, [context(text, plist, i, heads, spans) for i in range(len(plist))])
                text, plist, ctx = docs[s.id]
                ranked = {}
                for mode in modes:
                    aug = []
                    for p, c in zip(plist, ctx):
                        extra = []
                        if mode in ("heading", "both") and c["heading"]:
                            extra.append(c["heading"]["text"])
                        if mode in ("previous", "both") and c["previous"]:
                            extra.append(c["previous"]["text"])
                        aug.append(Passage(p.start, p.end, " ".join(extra + [p.text])))
                    ranked[mode] = [(p.start, p.end) for p, _ in rank_passages(case["claim"], aug, embedder)]
                    calls_total[mode] += len(ranked[mode])
                for annot, lab in labels.items():
                    v = lab[cid]["per_source"].get(str(s.id)) or {}
                    gold = (v.get("passage") or "").strip()
                    if not gold:
                        continue
                    at = text.find(gold[:200])
                    if at < 0:
                        continue
                    span = (at, at + len(gold))
                    over = lambda r: r[0] < span[1] and span[0] < r[1]  # noqa: E731
                    first = next(i for i, p in enumerate(plist) if p.end > span[0]) if any(p.end > span[0] for p in plist) else None
                    c = ctx[first] if first is not None else {"heading": None, "previous": None}
                    claim_years = set(_YEAR.findall(case["claim"]))
                    claim_names = {w for w in _CAP.findall(case["claim"]) if w.lower() not in {"the", "in", "about", "you", "support"}}
                    ctxt = " ".join(x["text"] for x in (c["heading"], c["previous"]) if x)
                    rows.append({
                        "case": cid, "source": s.id, "annotator": annot[6:], "relation": v.get("relation"),
                        "found": {m: any(over(r) for r in ranked[m]) for m in modes},
                        "ranked_count": {m: len(ranked[m]) for m in modes},
                        "context": c,
                        "claim_years_missing_from_passage": sorted(y for y in claim_years if y not in gold),
                        "of_those_in_context": sorted(y for y in claim_years if y not in gold and y in ctxt),
                        "claim_names_missing_from_passage": sorted(n for n in claim_names if n.lower() not in gold.lower()),
                        "of_those_in_context_or_title": sorted(n for n in claim_names if n.lower() not in gold.lower()
                                                               and (n.lower() in ctxt.lower() or n.lower() in (s.title or "").lower())),
                    })
        db.close()
    embedder.close()
    summary = {}
    for annot in ("proposed", "blind_labels"):
        rs = [r for r in rows if r["annotator"] == annot]
        summary[annot] = {"pairs": len(rs),
                          **{f"found_{m}": sum(r["found"][m] for r in rs) for m in modes},
                          **{f"gained_{m}": sorted(f"{r['case']}#{r['source']}" for r in rs if r["found"][m] and not r["found"]["none"]) for m in modes[1:]},
                          **{f"lost_{m}": sorted(f"{r['case']}#{r['source']}" for r in rs if r["found"]["none"] and not r["found"][m]) for m in modes[1:]}}
    summary["classifier_calls_all_58_cases"] = calls_total
    Path(args.out).write_text(json.dumps({"summary": summary, "rows": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
