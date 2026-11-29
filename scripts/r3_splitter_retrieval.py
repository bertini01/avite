"""Effect of the segmentation fix on retrieval candidates (measured separately; PO decision B, 2026-11-29).

Same ranking code (rank_passages, unchanged), same 58 cases and sources, MiniLM only (no Qwen):
candidates from the LEGACY splitter vs the current one, both after P2 reference exclusion.
Reports classifier calls (candidates), labelled passages found per annotator, labelled
"contradicts" pairs found, and every pair gained or lost.

Usage: py scripts/r3_splitter_retrieval.py --out data/eval/r3/post/splitter/retrieval.json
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
sys.path.insert(0, str(ROOT / "scripts"))

from r3_splitter_audit import legacy_evidence_passages  # noqa: E402

from avite.config import Settings  # noqa: E402
from avite.hands.research.evidence import MAX_SOURCES, evidence_passages, rank_passages  # noqa: E402
from avite.hands.research.sources import ResearchLibrary, SourceRepository  # noqa: E402
from avite.intelligence.model_manager import ModelManager  # noqa: E402
from avite.intelligence.model_registry import get_model  # noqa: E402
from avite.memory.database import Database  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--snapshot", default=str(ROOT / "data" / "eval" / "r3" / "avite.db"))
    args = ap.parse_args()
    labels = {n: {c["id"]: c for c in json.loads((ROOT / "evaluation/r3" / f"{n}.json").read_text(encoding="utf-8"))}
              for n in ("cases_proposed", "cases_blind_labels")}
    embedder = ModelManager(get_model("minilm-l6"), Settings.load().models_dir, idle_unload_seconds=0, memory_check="warn")
    modes = {"legacy": legacy_evidence_passages, "new": evidence_passages}
    calls = {m: 0 for m in modes}
    rows, per_case = [], {}
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(args.snapshot, Path(tmp) / "s.db")
        db = Database(Path(tmp) / "s.db")
        lib = ResearchLibrary(SourceRepository(db), None)
        cache = {}
        for cid, case in labels["cases_proposed"].items():
            print(cid, "...", flush=True)
            sources = [lib.get(i) for i in case["sources"]]
            sources = [s for s in sources if s is not None and s.status == "ok"][:MAX_SOURCES]
            for s in sources:
                if s.id not in cache:
                    text = lib.document(s.id).text
                    cache[s.id] = (text, {m: f(text) for m, f in modes.items()})
                text, plists = cache[s.id]
                ranked = {}
                for m in modes:
                    ranked[m] = [(p.start, p.end, p.text) for p, _ in rank_passages(case["claim"], plists[m], embedder)]
                    calls[m] += len(ranked[m])
                per_case.setdefault(cid, {})[s.id] = {m: [r[2][:160] for r in ranked[m]] for m in modes}
                for annot, lab in labels.items():
                    v = lab[cid]["per_source"].get(str(s.id)) or {}
                    gold = (v.get("passage") or "").strip()
                    if not gold:
                        continue
                    a = text.find(gold[:200])
                    span = (a, a + len(gold))
                    found = {m: any(r[0] < span[1] and span[0] < r[1] for r in ranked[m]) for m in modes}
                    rows.append({"case": cid, "source": s.id, "annotator": annot[6:], "relation": v.get("relation"),
                                 "found": found})
        db.close()
    embedder.close()
    summary = {"classifier_calls_all_58_cases": calls}
    for annot in ("proposed", "blind_labels"):
        rs = [r for r in rows if r["annotator"] == annot]
        con = [r for r in rs if r["relation"] == "contradicts"]
        summary[annot] = {
            "labelled_pairs": len(rs),
            **{f"found_{m}": sum(r["found"][m] for r in rs) for m in modes},
            "contradicts_pairs": len(con),
            **{f"contradicts_found_{m}": sum(r["found"][m] for r in con) for m in modes},
            "gained": sorted(f"{r['case']}#{r['source']}({r['relation']})" for r in rs if r["found"]["new"] and not r["found"]["legacy"]),
            "lost": sorted(f"{r['case']}#{r['source']}({r['relation']})" for r in rs if r["found"]["legacy"] and not r["found"]["new"]),
        }
    changed = sum(1 for c in per_case.values() for s in c.values() if s["legacy"] != s["new"])
    summary["case_source_pairs_with_changed_candidates"] = f"{changed}/{sum(len(c) for c in per_case.values())}"
    Path(args.out).write_text(json.dumps({"summary": summary, "rows": rows, "candidates": per_case}, indent=1,
                                         ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
