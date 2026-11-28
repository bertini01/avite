"""Failure analysis for the R3 validation (see evaluation/r3/README.md).

Reads saved result rows (a results JSON or a .partial.jsonl written case by case) plus the labels,
and explains:
  * every "supports" evidence item behind a false support (quote, who classified it, rationale);
  * every missed contradiction, assigned to ONE pipeline stage, using the stored rationale and the
    labelled passage (located in the local source snapshot):
      source coverage                    - the labelled passage cannot be found in the stored text
      retrieval/ranking                  - the labelled passage was not among the extracted passages
      model interpretation               - the model judged it supports/context/insufficient (a check may
                                           then have downgraded "supports"; that is not detection)
      check removed a model 'contradicts'- the model said contradicts and a deterministic check removed it
      no judgement (relevance only)      - extracted without a model (rules-only runs)
    What each contradiction turns on (negation, dates, numbers, definitions, a different entity) is
    tagged by hand in evaluation/r3/contradiction_misses.json.
Nothing here changes labels or predictions.

Usage: py scripts/r3_analysis.py --rows <results.json|partial.jsonl> --cases <labels.json> [--sources dir]
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path


def load_rows(path: Path) -> list[dict]:
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return json.loads(path.read_text(encoding="utf-8"))["rows"]


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def cause(gold_passage: str, doc: str, evidence: list[dict], categories: list[str]) -> tuple[str, str]:
    if not gold_passage or norm(gold_passage) not in norm(doc):
        return "source coverage", "labelled passage not found in the stored text"
    gold = norm(gold_passage)
    hits = [e for e in evidence if norm(e["quote"]) and (norm(e["quote"]) in gold or gold in norm(e["quote"])
                                                         or norm(e["quote"])[:60] in gold)]
    if not hits:
        return "retrieval/ranking", "labelled passage not among the extracted passages"
    e = hits[0]
    note = (e.get("rationale") or "").lower()
    detail = f"{e['by']}: {e['classification']} | {e.get('rationale') or ''}"
    if "downgraded from contradicts" in note:
        return "check removed a model 'contradicts'", detail
    if e["by"] == "rule" and e["classification"] == "context":
        return "no judgement (relevance only)", detail
    # The model judged the contradicting passage as supports/context/insufficient. A check may then have
    # downgraded a "supports" to "insufficient": that prevents a false support but is not detection.
    return "model interpretation", detail


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", required=True)
    parser.add_argument("--cases", required=True)
    parser.add_argument("--sources", default="data/eval/r3/sources")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    cases = {c["id"]: c for c in json.loads(Path(args.cases).read_text(encoding="utf-8"))}
    rows = [r for r in load_rows(Path(args.rows)) if r["id"] in cases]
    docs = {int(p.stem): p.read_text(encoding="utf-8") for p in Path(args.sources).glob("*.txt")}

    report: dict = {"false_support": [], "contradiction_misses": []}
    for r in rows:
        case = cases[r["id"]]
        if case["expected"] in ("contradicted", "insufficient") and r["predicted"] in ("supported", "contested"):
            report["false_support"].append({
                "id": r["id"], "claim": case["claim"], "expected": case["expected"], "predicted": r["predicted"],
                "support_items": [{"source": e["source"], "by": e["by"], "rationale": e.get("rationale"),
                                   "quote": e["quote"][:300]} for e in r.get("evidence", [])
                                  if e["classification"] == "supports"]})
        for sid, gold in case["per_source"].items():
            if gold.get("relation") != "contradicts" or r["per_source_predicted"].get(sid) == "contradicts":
                continue
            mine = [e for e in r.get("evidence", []) if str(e["source"]) == sid]
            c, detail = cause(gold.get("passage", ""), docs.get(int(sid), ""), mine, case.get("categories", []))
            report["contradiction_misses"].append({"id": r["id"], "source": int(sid), "cause": c, "detail": detail,
                                                   "claim": case["claim"], "labelled_passage": gold.get("passage", "")[:300]})
    report["summary"] = {
        "cases_analysed": len(rows),
        "false_support_cases": len(report["false_support"]),
        "support_items_behind_false_support_by": dict(Counter(i["by"] for f in report["false_support"]
                                                              for i in f["support_items"])),
        "contradiction_misses_by_cause": dict(Counter(m["cause"] for m in report["contradiction_misses"])),
    }
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    for f in report["false_support"]:
        print(f"\n{f['id']} expected={f['expected']} predicted={f['predicted']}: {f['claim']}")
        for i in f["support_items"]:
            print(f"   #{i['source']} [{i['by']}] {i['quote'][:160]!r}")
    print()
    for m in report["contradiction_misses"]:
        print(f"{m['id']} #{m['source']:<3} {m['cause']:<22} {m['detail'][:150]}")


if __name__ == "__main__":
    main()
