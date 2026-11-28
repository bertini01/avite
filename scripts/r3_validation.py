"""R3 validation on real sources (see evaluation/r3/README.md).

Labels (expected answers) live in a separate file and are never written by this script.
Avite runs against a COPY of the snapshot database, so stored sources are not altered.

Usage:
  py scripts/r3_validation.py --cases data/eval/r3/cases_proposed.json [--model] [--no-memory-check]
  py scripts/r3_validation.py --rescore results.json --cases other_labels.json
      re-scores saved predictions against another label set (only the case ids present in both;
      per-source diagnoses are kept from the original run)
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.hands.research.evidence import (  # noqa: E402
    EvidenceExtractor, EvidenceStore, compare, locate, Passage, verify_quote,
)
from avite.hands.research.sources import ResearchLibrary, SourceRepository  # noqa: E402
from avite.memory.database import Database  # noqa: E402

LABELS = ("supported", "contradicted", "contested", "insufficient")
PRIORITY = ["contradicts", "supports", "insufficient", "context"]


def case_status(status_text: str) -> str:
    s = status_text.lower()
    if s.startswith("contested"):
        return "contested"
    if s.startswith("supported"):
        return "supported"
    if s.startswith("contradicted"):
        return "contradicted"
    return "insufficient"


def diagnose(doc: str, gold_passage: str, items, categories) -> str:
    """Why did Avite not record 'contradicts' for a source the labels say contradicts?"""
    span = locate(doc, gold_passage, Passage(0, len(doc), doc)) if gold_passage else None
    if span is None:
        return "label passage not found in source (label error or coverage)"
    overlapping = [e for e in items if e.start < span[1] and span[0] < e.end]
    if not overlapping:
        return "retrieval: the relevant passage was not among the extracted passages"
    e = overlapping[0]
    note = (e.rationale or "").lower()
    if "downgraded" in note:
        said = "contradicts" if "from contradicts" in note else "supports"
        for key, label in (("negation", "negation check"), ("not mention", "scope check"), ("majority", "majority check"),
                           ("level, not a change", "trend check (level)"), ("opposite movement", "trend check (opposite)"),
                           ("gives", "year check")):
            if key in note:
                return f"downgraded by {label} (model said {said}) [{e.rationale}]"
        return f"downgraded by a deterministic check (model said {said})"
    base = f"model interpretation: judged '{e.classification}'" if e.classified_by == "model" else \
        f"relevance only: no model judgement ('{e.classification}')"
    extra = [c for c in categories if c in ("numeric", "period", "units_definitions", "negation")]
    return base + (f" [case categories: {', '.join(extra)}]" if extra else "")


def summarize(rows: list[dict], mode: str, seconds: int) -> dict:
    n = len(rows)
    summary = {"mode": mode, "cases": n, "accuracy": round(sum(r["ok"] for r in rows) / n, 3), "seconds": seconds}
    for label in ("supported", "contradicted", "insufficient"):
        tp = sum(1 for r in rows if r["predicted"] == label and r["expected"] == label)
        fp = sum(1 for r in rows if r["predicted"] == label and r["expected"] != label)
        fn = sum(1 for r in rows if r["expected"] == label and r["predicted"] != label)
        summary[label] = {"precision": f"{tp}/{tp + fp}", "recall": f"{tp}/{tp + fn}"}
    contested = [r for r in rows if r["expected"] == "contested"]
    summary["contested_accuracy"] = f"{sum(r['ok'] for r in contested)}/{len(contested)}"
    no_support = [r for r in rows if r["expected"] in ("contradicted", "insufficient")]
    summary["false_support_rate"] = f"{sum(r['predicted'] in ('supported', 'contested') for r in no_support)}/{len(no_support)}"
    no_contra = [r for r in rows if r["expected"] in ("supported", "insufficient")]
    summary["false_contradiction_rate"] = f"{sum(r['predicted'] in ('contradicted', 'contested') for r in no_contra)}/{len(no_contra)}"
    items = sum(r["items"] for r in rows)
    summary["quotation_verification"] = f"{sum(r['verified'] for r in rows)}/{items}"
    summary["provenance_accuracy"] = f"{sum(r['provenance_ok'] for r in rows)}/{items}"
    misses = [d for r in rows for d in r["contradiction_misses"].values()]
    summary["per_source_contradiction_misses"] = dict(Counter(m.split(" [")[0].split(":")[0] for m in misses))
    supports_wrong = [e for r in rows if r["expected"] in ("contradicted", "insufficient")
                      for e in r.get("evidence", []) if e["classification"] == "supports"]
    if supports_wrong:
        summary["support_items_in_unsupported_cases_by"] = dict(Counter(e["by"] for e in supports_wrong))
    summary["errors_expected_to_predicted"] = dict(Counter(f"{r['expected']}->{r['predicted']}"
                                                           for r in rows if not r["ok"]))
    summary["model_unavailable_cases"] = sum(1 for r in rows if r["model_unavailable"])
    return summary


def rescore(results_path: str, cases_path: str) -> None:
    saved = json.loads(Path(results_path).read_text(encoding="utf-8"))
    labels = {c["id"]: c["expected"] for c in json.loads(Path(cases_path).read_text(encoding="utf-8"))}
    rows = [{**r, "expected": labels[r["id"]], "ok": r["predicted"] == labels[r["id"]]}
            for r in saved["rows"] if r["id"] in labels]
    mode = f"{saved['summary']['mode']} (re-scored against {Path(cases_path).name})"
    print(json.dumps(summarize(rows, mode, saved["summary"]["seconds"]), indent=2))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", required=True)
    parser.add_argument("--snapshot", default=str(ROOT / "data" / "eval" / "r3" / "avite.db"))
    parser.add_argument("--model", action="store_true")
    parser.add_argument("--no-memory-check", action="store_true")
    parser.add_argument("--out", default=None)
    parser.add_argument("--rescore", default=None, help="saved results file to re-score against --cases")
    parser.add_argument("--only", default=None, help="comma-separated case ids to run (default: all)")
    args = parser.parse_args()
    if args.rescore:
        rescore(args.rescore, args.cases)
        return
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    out = Path(args.out) if args.out else ROOT / "data" / "eval" / "r3" / \
        f"results-{'model' if args.model else 'rules'}-{datetime.now():%Y%m%d-%H%M%S}.json"
    partial = out.with_suffix(".partial.jsonl")  # one row per finished case: a stopped run keeps its work
    partial.write_text("", encoding="utf-8")
    manifest = {m["id"]: m for m in json.loads((Path(args.snapshot).parent / "manifest.json").read_text(encoding="utf-8"))}

    embedder = classifier = None
    managers = []
    if args.model:
        from avite.config import Settings
        from avite.intelligence.evidence_classifier import LLMEvidenceClassifier
        from avite.intelligence.model_manager import ModelManager
        from avite.intelligence.model_registry import get_model

        models = Settings.load().models_dir
        check = "warn" if args.no_memory_check else True
        embedder = ModelManager(get_model("minilm-l6"), models, idle_unload_seconds=0, memory_check=check)
        classifier = LLMEvidenceClassifier(ModelManager(get_model("qwen2.5-1.5b"), models, idle_unload_seconds=0,
                                                        memory_check=check))
        managers = [embedder, classifier.manager]

    rows, started = [], time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "eval.db"
        shutil.copy(args.snapshot, db_path)
        db = Database(db_path)
        repo = SourceRepository(db)
        library = ResearchLibrary(repo, None)
        store = EvidenceStore(db)
        extractor = EvidenceExtractor(store, library, embedder=embedder, classifier=classifier)
        drift = [sid for sid, m in manifest.items() if m.get("content_sha256")
                 and (library.get(sid) is None or library.get(sid).content_sha256 != m["content_sha256"])]
        if drift:  # results would not be comparable with the published ones
            print(f"WARNING: snapshot differs from manifest for sources {drift}", flush=True)
        for case in cases:
            claim = store.add_claim(case["claim"])
            t = time.perf_counter()
            report = extractor.extract(claim.id, case["sources"])
            items = store.for_claim(claim.id)
            info = {sid: {"sha": library.get(sid).content_sha256} for sid in case["sources"]}
            status = case_status(compare(items, info).status)
            per_source, verified, provenance, diagnoses = {}, 0, 0, {}
            for sid in case["sources"]:
                doc = library.document(sid).text
                mine = [e for e in items if e.source_id == sid]
                labels = {e.classification for e in mine}
                per_source[str(sid)] = next((p for p in PRIORITY if p in labels), "none")
                gold = case["per_source"].get(str(sid), {})
                if gold.get("relation") == "contradicts" and per_source[str(sid)] != "contradicts":
                    diagnoses[str(sid)] = diagnose(doc, gold.get("passage", ""), mine, case.get("categories", []))
            for e in items:
                doc = library.document(e.source_id).text
                ok = verify_quote(doc, e.quote, e.start, e.end)
                verified += ok
                provenance += ok and e.source_id in case["sources"] and \
                    library.get(e.source_id).url == manifest[e.source_id]["url"]
            rows.append({"id": case["id"], "expected": case["expected"], "predicted": status,
                         "ok": status == case["expected"], "categories": case.get("categories", []),
                         "per_source_predicted": per_source, "contradiction_misses": diagnoses,
                         "items": len(items), "verified": verified, "provenance_ok": provenance,
                         "model_unavailable": report.model_unavailable, "seconds": round(time.perf_counter() - t, 1),
                         "evidence": [{"source": e.source_id, "classification": e.classification,
                                       "by": e.classified_by, "rationale": e.rationale, "quote": e.quote[:400]}
                                      for e in items]})
            with partial.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rows[-1]) + "\n")
            print(f"  {'ok' if status == case['expected'] else 'XX'} {case['id']:<5} expected={case['expected']:<13} "
                  f"predicted={status:<13} {case['claim'][:60]}", flush=True)
        db.close()
    for m in managers:
        m.close()

    summary = summarize(rows, "MiniLM + Qwen + checks" if args.model else "rules only",
                        round(time.perf_counter() - started))
    print(json.dumps(summary, indent=2))
    out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2), encoding="utf-8")
    print(f"saved {out}")


if __name__ == "__main__":
    main()
