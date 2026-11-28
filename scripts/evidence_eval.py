"""R3 evaluation on a deliberately varied corpus (conflicts, scope, syndication, definitions,
wrong dates, negation, irrelevant text). Runs locally; no network.

Usage: py scripts/evidence_eval.py [--model] [--no-memory-check]
  without --model: rules only (keyword ranking, relevance = 'context')
  with --model:    MiniLM ranking + local Qwen classification
Writes data/benchmarks/evidence-eval-<mode>-<time>.json.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.config import Settings  # noqa: E402
from avite.hands.research.evidence import EvidenceExtractor, EvidenceStore, verify_quote  # noqa: E402
from avite.hands.research.extract import extract  # noqa: E402
from avite.hands.research.fetch import FetchOutcome, FetchResult  # noqa: E402
from avite.hands.research.sources import ResearchLibrary, SourceRepository  # noqa: E402
from avite.memory.database import Database  # noqa: E402

FILLER = ("The report also covers infrastructure, energy prices and education spending. Several tables are "
          "provided in the annex. ")
DOCS = {
    "d1": "National survey. " + FILLER + "In 2023, 93% of adults in Rwanda had access to a mobile money account. " + FILLER,
    "d2": "Inclusion review. " + FILLER + "Only 41% of adults in Rwanda had a mobile money account in 2023. " + FILLER,
    "d3": "City brief. " + FILLER + "In Kigali, 97% of adults use mobile money, but no national figure is given. " + FILLER,
    "d4": "Republished from the national survey: In 2023, 93% of adults in Rwanda had access to a mobile money account. " + FILLER,
    "d5": "Mountain gorillas live in Volcanoes National Park. Gorilla trekking permits cost 1500 dollars. " + FILLER,
    "d6": "Glossary. Mobile money is defined as a financial service offered through a mobile phone, without the need "
          "for a bank account. " + FILLER,
    "d7": "Some wallets are linked to a bank account in certain countries, while others are not. " + FILLER,
    "d8": "History. M-Pesa launched in Kenya in March 2007 as a mobile money service by Safaricom. " + FILLER,
    "d9": "M-Pesa was first piloted in 2005 and launched commercially in 2007. " + FILLER,
    "d10": "Safaricom introduced M-Pesa in 2008, according to this blog. " + FILLER,
    "d11": "World report. Globally, malaria cases increased from 231 million in 2015 to 282 million in 2024. " + FILLER,
    "d12": "Kigali hosts conferences and tourism events every year. " + FILLER,
    "d13": "Rwanda introduced a national identity card system in 2008, and nearly all adults now hold an ID. " + FILLER,
}
# (claim, doc, accepted labels). "none" = nothing should be recorded as support/contradiction.
CASES = [
    ("Most adults in Rwanda have access to mobile money.", "d1", {"supports"}),
    ("Most adults in Rwanda have access to mobile money.", "d2", {"contradicts"}),
    ("Most adults in Rwanda have access to mobile money.", "d3", {"insufficient", "context"}),  # city scope only
    ("Most adults in Rwanda have access to mobile money.", "d4", {"supports"}),  # syndicated copy of d1
    ("Most adults in Rwanda have access to mobile money.", "d5", {"none"}),
    ("Mobile money requires a bank account.", "d6", {"contradicts"}),
    ("Mobile money requires a bank account.", "d7", {"insufficient", "context"}),
    ("Mobile money requires a bank account.", "d12", {"none"}),
    ("M-Pesa was launched in 2007.", "d8", {"supports"}),
    ("M-Pesa was launched in 2007.", "d9", {"supports", "context"}),
    ("M-Pesa was launched in 2007.", "d10", {"contradicts"}),
    ("Malaria cases fell globally between 2015 and 2024.", "d11", {"contradicts"}),
    ("Malaria cases fell globally between 2015 and 2024.", "d5", {"none"}),
    ("Rwanda does not have a national ID system.", "d13", {"contradicts"}),
    ("Rwanda does not have a national ID system.", "d12", {"none"}),
    ("Rwanda does not have a national ID system.", "d3", {"none"}),
]
PRIORITY = ["contradicts", "supports", "insufficient", "context"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", action="store_true")
    parser.add_argument("--no-memory-check", action="store_true")
    args = parser.parse_args()
    embedder = classifier = None
    managers = []
    if args.model:
        from avite.intelligence.evidence_classifier import LLMEvidenceClassifier
        from avite.intelligence.model_manager import ModelManager
        from avite.intelligence.model_registry import get_model

        s = Settings.load()
        check = "warn" if args.no_memory_check else True
        embedder = ModelManager(get_model("minilm-l6"), s.models_dir, idle_unload_seconds=0, memory_check=check)
        llm = ModelManager(get_model("qwen2.5-1.5b"), s.models_dir, idle_unload_seconds=0, memory_check=check)
        classifier = LLMEvidenceClassifier(llm)
        managers = [embedder, llm]
    rows, rejected_quotes, failures, all_verified = [], 0, 0, True
    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "eval.db")
        repo = SourceRepository(db)
        library = ResearchLibrary(repo, None)
        ids = {}
        for key, text in DOCS.items():
            fr = FetchResult(f"https://{key}.example/", f"https://{key}.example/", FetchOutcome.OK, "2026-11-27T00:00:00+00:00",
                             200, "text/plain", "utf-8", text, len(text))
            ids[key] = repo.save(None, f"https://{key}.example/", f"https://{key}.example/", fr, "eval", extract(text, "text/plain"))
        store = EvidenceStore(db)
        extractor = EvidenceExtractor(store, library, embedder=embedder, classifier=classifier)
        for claim_text, doc, gold in CASES:
            claim = store.add_claim(claim_text)
            t = time.perf_counter()
            report = extractor.extract(claim.id, [ids[doc]])
            rejected_quotes += report.model_quotes_rejected
            failures += report.model_failures
            items = store.for_claim(claim.id)
            for e in items:
                all_verified &= verify_quote(library.document(e.source_id).text, e.quote, e.start, e.end)
            labels = {e.classification for e in items}
            predicted = next((p for p in PRIORITY if p in labels), "none")
            rows.append({"claim": claim_text, "doc": doc, "gold": sorted(gold), "predicted": predicted,
                         "ok": predicted in gold, "seconds": round(time.perf_counter() - t, 1),
                         "quotes": [e.quote[:120] for e in items]})
            mark = "ok" if predicted in gold else "XX"
            print(f"  {mark} {predicted:<12} gold={'/'.join(sorted(gold)):<20} {doc:<4} {claim_text[:52]}", flush=True)
        db.close()
    for m in managers:
        m.close()

    def prf(label):
        tp = sum(1 for r in rows if r["predicted"] == label and label in r["gold"])
        fp = sum(1 for r in rows if r["predicted"] == label and label not in r["gold"])
        fn = sum(1 for r in rows if label in r["gold"] and r["predicted"] != label)
        return tp, fp, fn

    n = len(rows)
    acc = sum(r["ok"] for r in rows)
    overclaim = sum(1 for r in rows if r["predicted"] in ("supports", "contradicts")
                    and not ({"supports", "contradicts"} & set(r["gold"])))
    print(f"\nmode: {'MiniLM + Qwen' if args.model else 'rules only'} | agreement {acc}/{n} | "
          f"overclaims (support/contradict where neither is right) {overclaim}")
    for label in ("supports", "contradicts"):
        tp, fp, fn = prf(label)
        precision = tp / (tp + fp) if tp + fp else float("nan")
        recall = tp / (tp + fn) if tp + fn else float("nan")
        print(f"  {label:<11} precision {tp}/{tp + fp} ({precision:.2f})  recall {tp}/{tp + fn} ({recall:.2f})")
    print(f"  stored quotations verified: {'all' if all_verified else 'NOT ALL'} | model quotes rejected: "
          f"{rejected_quotes} | unusable model outputs: {failures} | total {time.perf_counter() - started:.0f}s")
    out = Settings.load().data_dir / "benchmarks" / f"evidence-eval-{'model' if args.model else 'rules'}-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"rows": rows, "agreement": acc, "n": n, "overclaims": overclaim,
                               "rejected_quotes": rejected_quotes, "failures": failures}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
