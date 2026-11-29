"""Splitter audit (PO decision B, 2026-11-29). Text only; no model.

Compares the LEGACY passage splitter (verbatim copy of passages() at commit fe32fe4..13fc1e8) with the
current one on every source of the R3 snapshot:
  * source coverage: non-whitespace characters in an evidence passage (legacy) vs the classified
    coverage of the new splitter (text / heading / markup / reference / uncovered; uncovered must be 0);
  * offsets: every passage text == document[start:end];
  * labelled passages (both AI annotators): fully invisible, partly covered (<80%), recovered;
  * boundary audit: splits inside decimals, after abbreviations or initials; cross-line joins
    (hard-wrapped prose, label+value) and headings are written out in full for human review.

Usage: py scripts/r3_splitter_audit.py --out-dir data/eval/r3/post/splitter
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

from avite.hands.research.evidence import (MAX_PASSAGE, Passage, passages, reference_spans,  # noqa: E402
                                           segments, source_coverage)
from avite.hands.research.sources import ResearchLibrary, SourceRepository  # noqa: E402
from avite.memory.database import Database  # noqa: E402

_LEGACY_SENTENCE = re.compile(r"[^\n.!?]+(?:[.!?]+[\"')\]]*|$)")


def legacy_passages(document: str, max_chars: int = MAX_PASSAGE) -> list[Passage]:
    """passages() as it was before the segmentation fix (verbatim)."""
    out: list[Passage] = []
    for m in _LEGACY_SENTENCE.finditer(document):
        start, end = m.start(), m.end()
        while start < end and document[start].isspace():
            start += 1
        while end > start and document[end - 1].isspace():
            end -= 1
        if end - start < 3:
            continue
        prev = out[-1] if out else None
        if (prev and end - prev.start <= max_chars and "\n" not in document[prev.end:start]
                and (prev.end - prev.start < 60 or end - start < 60)):
            out[-1] = Passage(prev.start, end, document[prev.start:end])
        elif end - start <= max_chars:
            out.append(Passage(start, end, document[start:end]))
        else:
            pos = start
            while pos < end:
                cut = min(end, pos + max_chars)
                if cut < end:
                    space = document.rfind(" ", pos, cut)
                    cut = space if space > pos else cut
                out.append(Passage(pos, cut, document[pos:cut]))
                pos = cut + 1 if cut < end and document[cut] == " " else cut
    return out


def legacy_evidence_passages(document: str) -> list[Passage]:
    spans = reference_spans(document)
    return [p for p in legacy_passages(document) if not any(s <= p.start and p.end <= e for s, e in spans)]


def covered(document: str, plist) -> int:
    mark = bytearray(len(document))
    for p in plist:
        mark[p.start:p.end] = b"\x01" * (p.end - p.start)
    return sum(1 for i, ch in enumerate(document) if not ch.isspace() and mark[i])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--snapshot", default=str(ROOT / "data" / "eval" / "r3" / "avite.db"))
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((Path(args.snapshot).parent / "manifest.json").read_text(encoding="utf-8"))
    labels = [(name, c) for name in ("cases_proposed", "cases_blind_labels")
              for c in json.loads((ROOT / "evaluation" / "r3" / f"{name}.json").read_text(encoding="utf-8"))]
    report = {"sources": {}, "totals": {}, "labelled": [], "audit": {}}
    review = {"cross_line_joins": [], "headings": [], "abbreviation_or_initial_ends": [], "decimal_splits": []}
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(args.snapshot, Path(tmp) / "s.db")
        db = Database(Path(tmp) / "s.db")
        lib = ResearchLibrary(SourceRepository(db), None)
        docs = {m["id"]: lib.document(m["id"]).text for m in manifest}
        tot = {"nonspace": 0, "legacy_in_passage": 0, "new_text": 0, "new_heading": 0, "new_markup": 0,
               "new_reference": 0, "new_uncovered": 0, "legacy_passages": 0, "new_passages": 0,
               "offset_checks": 0, "offset_failures": 0}
        for sid, d in docs.items():
            legacy, new = legacy_passages(d), passages(d)
            cov = source_coverage(d)
            nonspace = sum(1 for ch in d if not ch.isspace())
            offs = [p for p in new if d[p.start:p.end] != p.text]
            segs = segments(d)
            seg_offs = [s for s in segs if not (0 <= s.start < s.end <= len(d))]
            report["sources"][sid] = {"nonspace": nonspace, "legacy_in_passage": covered(d, legacy),
                                      "new": cov, "legacy_passages": len(legacy), "new_passages": len(new),
                                      "offset_failures": len(offs) + len(seg_offs)}
            tot["nonspace"] += nonspace
            tot["legacy_in_passage"] += covered(d, legacy)
            for k in ("text", "heading", "markup", "reference", "uncovered"):
                tot[f"new_{k}"] += cov[k]
            tot["legacy_passages"] += len(legacy)
            tot["new_passages"] += len(new)
            tot["offset_checks"] += len(new) + len(segs)
            tot["offset_failures"] += len(offs) + len(seg_offs)
            for s in segs:
                text = d[s.start:s.end]
                if s.kind in ("sentence", "line", "label_value") and "\n" in text:
                    review["cross_line_joins"].append({"source": sid, "kind": s.kind, "start": s.start, "text": text})
                if s.kind == "heading":
                    nxt = d[s.end:s.end + 120].strip().split("\n")[0]
                    review["headings"].append({"source": sid, "start": s.start, "text": text, "next_line": nxt[:120]})
                if s.kind == "sentence" and re.search(r"(?:\b[A-Z]|\b(?:e\.g|i\.e|etc|al|vs|Dr|Mr|St|No))\.$", text):
                    review["abbreviation_or_initial_ends"].append({"source": sid, "start": s.start, "text": text[-120:]})
                if s.end < len(d) and d[s.end - 1:s.end] == "." and d[s.end:s.end + 1].isdigit():
                    review["decimal_splits"].append({"source": sid, "start": s.start, "text": text[-80:]})
            for p in legacy:
                if p.end < len(d) and d[p.end - 1] == "." and d[p.end:p.end + 1].isdigit():
                    report["audit"].setdefault("legacy_decimal_splits", 0)
                    report["audit"]["legacy_decimal_splits"] += 1
        for annot, c in labels:
            for s, v in c["per_source"].items():
                g = (v.get("passage") or "").strip()
                if not g:
                    continue
                d = docs[int(s)]
                a = d.find(g[:200])
                b = a + len(g)

                def frac(plist):
                    mark = bytearray(len(d))
                    for p in plist:
                        if p.end > a and p.start < b:
                            mark[p.start:p.end] = b"\x01" * (p.end - p.start)
                    ns = [i for i in range(a, b) if not d[i].isspace()]
                    return round(sum(mark[i] for i in ns) / max(len(ns), 1), 3)
                report["labelled"].append({"annotator": annot[6:], "case": c["id"], "source": int(s),
                                           "relation": v.get("relation"), "legacy_coverage": frac(legacy_passages(d)),
                                           "new_coverage": frac(passages(d)), "passage": g[:120]})
        db.close()
    lab = report["labelled"]
    report["totals"] = {**tot,
                        "legacy_coverage_pct": round(100 * tot["legacy_in_passage"] / tot["nonspace"], 2),
                        "new_text_pct": round(100 * tot["new_text"] / tot["nonspace"], 2),
                        "new_classified_pct": round(100 * (tot["nonspace"] - tot["new_uncovered"]) / tot["nonspace"], 2),
                        "labelled_passages": len(lab),
                        "legacy_invisible": sum(r["legacy_coverage"] == 0 for r in lab),
                        "legacy_under_80pct": sum(0 < r["legacy_coverage"] < 0.8 for r in lab),
                        "new_invisible": sum(r["new_coverage"] == 0 for r in lab),
                        "new_under_80pct": sum(0 < r["new_coverage"] < 0.8 for r in lab),
                        "recovered_fully": sum(r["legacy_coverage"] < 0.8 and r["new_coverage"] == 1 for r in lab)}
    report["audit"].update({k: len(v) for k, v in review.items()})
    (out_dir / "audit.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    (out_dir / "review.json").write_text(json.dumps(review, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report["totals"], indent=1))
    print("audit:", report["audit"])
    for r in lab:
        if r["legacy_coverage"] < 0.8 or r["new_coverage"] < 1:
            print(f"  {r['annotator']:<12} {r['case']} #{r['source']}: legacy {r['legacy_coverage']} -> new {r['new_coverage']}  {r['passage'][:70]!r}")


if __name__ == "__main__":
    main()
