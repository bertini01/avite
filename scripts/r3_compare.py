"""Before/after comparison for the R3 post-validation investigation (see evaluation/r3/post/README.md).

Merges result files (later files override earlier ones per case id) into a BEFORE and an AFTER set and
reports, against one label file:
  * 4x4 confusion matrices (rows = label, columns = Avite) and per-class precision / recall
  * claim-level rates   (denominator = cases):          false support, false contradiction
  * source-level misses (denominator = (case, source) pairs labelled "contradicts"), by stage
  * every case whose status changed, and whether a citation/reference item was involved
    (a change with no citation item in either run cannot come from P2: it is run-to-run variation
    or a changed passage set)

Usage: py scripts/r3_compare.py --labels L.json --before a.json [b.json ...] --after c.json [...] [--out x.json]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

STATUSES = ("supported", "contradicted", "contested", "insufficient")
CITATION = re.compile(r"^\s*↑|Retrieved (?:\d|[A-Z][a-z]+ \d)|Archived from the original|\bISBN\b|\bdoi(?::|\.org/)")


def load(paths: list[str]) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    for p in paths:
        data = json.loads(Path(p).read_text(encoding="utf-8"))
        for r in data["rows"] if isinstance(data, dict) else data:
            rows[r["id"]] = r
    return rows


def metrics(rows: dict[str, dict], labels: dict[str, dict]) -> dict:
    ids = [i for i in labels if i in rows and labels[i].get("expected")]  # unreviewed human entries have none
    cm = {e: {p: 0 for p in STATUSES} for e in STATUSES}
    for i in ids:
        cm[labels[i]["expected"]][rows[i]["predicted"]] += 1
    per_class = {}
    for s in STATUSES:
        tp = cm[s][s]
        fp = sum(cm[e][s] for e in STATUSES if e != s)
        fn = sum(cm[s][p] for p in STATUSES if p != s)
        per_class[s] = {"precision": f"{tp}/{tp + fp}", "recall": f"{tp}/{tp + fn}"}
    no_sup = [i for i in ids if labels[i]["expected"] in ("contradicted", "insufficient")]
    no_con = [i for i in ids if labels[i]["expected"] in ("supported", "insufficient")]
    pairs = [(i, s) for i in ids for s, v in labels[i]["per_source"].items() if v.get("relation") == "contradicts"]
    found = sum(rows[i]["per_source_predicted"].get(s) == "contradicts" for i, s in pairs)
    return {
        "cases": len(ids),
        "accuracy": f"{sum(rows[i]['predicted'] == labels[i]['expected'] for i in ids)}/{len(ids)}",
        "confusion (rows=label, cols=Avite)": cm,
        "per_class": per_class,
        "claim_level": {
            "false_support": f"{sum(rows[i]['predicted'] in ('supported', 'contested') for i in no_sup)}/{len(no_sup)}"
                             " (cases labelled contradicted or insufficient)",
            "false_contradiction": f"{sum(rows[i]['predicted'] in ('contradicted', 'contested') for i in no_con)}"
                                   f"/{len(no_con)} (cases labelled supported or insufficient)",
            "contradicted_recall": f"{cm['contradicted']['contradicted']}/{sum(cm['contradicted'].values())}"
                                   " (cases labelled contradicted)",
        },
        "source_level": {
            "contradicts_found": f"{found}/{len(pairs)} ((case, source) pairs labelled contradicts)",
        },
        "evidence_items": sum(rows[i]["items"] for i in ids),
        "quotes_verified": f"{sum(rows[i]['verified'] for i in ids)}/{sum(rows[i]['items'] for i in ids)}",
        "citation_items": sum(1 for i in ids for e in rows[i].get("evidence", []) if CITATION.search(e["quote"])),
    }


def excluded_quotes(rows: dict[str, dict], snapshot: str) -> dict[str, list[str]]:
    """Per case: the evidence quotes that lie inside a span P2 excludes (exact test on the stored source text)."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from avite.hands.research.evidence import reference_spans
    from avite.hands.research.sources import ResearchLibrary, SourceRepository
    from avite.memory.database import Database

    import shutil
    import tempfile
    out: dict[str, list[str]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(snapshot, Path(tmp) / "s.db")  # never open the evaluation snapshot itself for writing
        db = Database(Path(tmp) / "s.db")
        library = ResearchLibrary(SourceRepository(db), None)
        cache: dict[str, tuple[str, list]] = {}
        for cid, r in rows.items():
            for e in r.get("evidence", []):
                sid = str(e["source"])
                if sid not in cache:
                    text = library.document(int(sid)).text
                    cache[sid] = (text, reference_spans(text))
                text, spans = cache[sid]
                q = e["quote"][:400]
                at = text.find(q)
                while at >= 0:
                    if any(s <= at and at + len(q) <= t for s, t in spans):
                        out.setdefault(cid, []).append(q[:120])
                        break
                    at = text.find(q, at + 1)
        db.close()
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--labels", required=True)
    ap.add_argument("--before", nargs="+", required=True)
    ap.add_argument("--after", nargs="+", required=True)
    ap.add_argument("--snapshot", help="evaluation DB: attribute changes by testing quotes against P2's excluded spans")
    ap.add_argument("--out")
    args = ap.parse_args()
    labels = {c["id"]: c for c in json.loads(Path(args.labels).read_text(encoding="utf-8"))}
    before, after = load(args.before), load(args.after)
    report = {"labels": Path(args.labels).name, "before": metrics(before, labels), "after": metrics(after, labels),
              "changed_cases": []}
    changed = [i for i in labels if labels[i].get("expected") and i in before and i in after
               and before[i]["predicted"] != after[i]["predicted"]]
    excl = excluded_quotes({i: before[i] for i in changed}, args.snapshot) if args.snapshot else None
    for i in changed:
        if excl is not None:
            # Exact: P2 can only have changed a case by removing a passage the BEFORE run judged.
            cit_b, cit_a = excl.get(i, []), []
        else:
            cit_b = [e["quote"][:120] for e in before[i].get("evidence", []) if CITATION.search(e["quote"])]
            cit_a = [e["quote"][:120] for e in after[i].get("evidence", []) if CITATION.search(e["quote"])]
        report["changed_cases"].append({
                "id": i, "label": labels[i]["expected"], "before": before[i]["predicted"], "after": after[i]["predicted"],
                "excluded_items_before" if excl is not None else "citation_items_before": cit_b,
                "citation_items_after": cit_a,
                "attributable_to_P2": bool(cit_b or cit_a),
                "better": after[i]["predicted"] == labels[i]["expected"],
                "worse": before[i]["predicted"] == labels[i]["expected"]})
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    for side in ("before", "after"):
        m = report[side]
        print(f"== {side.upper()}  accuracy {m['accuracy']}  items {m['evidence_items']}  citation items "
              f"{m['citation_items']}  quotes {m['quotes_verified']}")
        print(f"   {'label \\ Avite':<14}" + "".join(f"{s[:12]:>14}" for s in STATUSES))
        for e in STATUSES:
            print(f"   {e:<14}" + "".join(f"{m['confusion (rows=label, cols=Avite)'][e][p]:>14}" for p in STATUSES))
        print("   per class:", {s: f"P {v['precision']} R {v['recall']}" for s, v in m["per_class"].items()})
        print("   claim level:", m["claim_level"])
        print("   source level:", m["source_level"])
    print("\nchanged cases:")
    for c in report["changed_cases"]:
        tag = "P2" if c["attributable_to_P2"] else "not P2 (no removed passage was judged before)"
        verdict = "better" if c["better"] else "worse" if c["worse"] else "still wrong"
        print(f"   {c['id']} label={c['label']:<13} {c['before']} -> {c['after']}  [{verdict}; {tag}]")


if __name__ == "__main__":
    main()
