"""Does semantic memory justify its RAM? Compares MiniLM ranking with keyword search
on paraphrased queries, and measures the embedding worker's memory and latency.

Usage: py scripts/benchmark_embeddings.py [--no-memory-check]
Uses a temporary database; nothing is written to Avite's data.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.config import Settings  # noqa: E402
from avite.intelligence.embeddings import EmbeddingIndex  # noqa: E402
from avite.intelligence.model_manager import ModelManager  # noqa: E402
from avite.intelligence.model_registry import get_model  # noqa: E402
from avite.intelligence.sysinfo import physical_memory  # noqa: E402
from avite.memory.database import Database  # noqa: E402
from avite.memory.personal import PersonalMemory  # noqa: E402
from avite.memory.repositories import MemoryRepository  # noqa: E402

MEMORIES = [
    "I prefer concise professional email drafts",
    "My sister's birthday is on 12 March",
    "I work remotely and my timezone is Africa/Kigali (GMT+2)",
    "I am allergic to penicillin",
    "My goal is to become a senior backend engineer within two years",
    "I'm building a logistics app for small shops in Kigali",
    "I don't like long meetings",
    "My laptop is a Lenovo ThinkPad with 8 GB of RAM",
    "I usually go jogging early in the morning",
    "Never use emojis in work messages",
    "My favourite food is isombe",
    "I'm learning French on weekends",
    "My manager's name is Claudine",
    "I prefer to be paid in US dollars",
    "My passport expires in 2029",
    "I support Arsenal",
    "When writing to recruiters, keep it formal and short",
    "I have a dentist appointment every six months",
    "I want to save enough to buy a house",
    "My mother lives in Huye",
]

# (query, index of the memory that should come first). Mostly paraphrases with little word overlap.
QUERIES = [
    ("how should my emails sound", 0),
    ("when do we celebrate my sibling", 1),
    ("what time zone am I in", 2),
    ("which medicine can't I take", 3),
    ("career ambitions", 4),
    ("what startup am I working on", 5),
    ("how do I feel about lengthy calls", 6),
    ("what computer do I use", 7),
    ("exercise habits", 8),
    ("can I put smileys in messages to colleagues", 9),
    ("what dish do I enjoy most", 10),
    ("which language am I studying", 11),
    ("who is my boss", 12),
    ("preferred currency for salary", 13),
    ("travel document validity", 14),
    ("football team", 15),
]


def keyword_rank(memory: PersonalMemory, query: str) -> list[int]:
    saved, memory.semantic = memory.semantic, None
    try:
        return [h.memory.id for h in memory.search(query, limit=3)]
    finally:
        memory.semantic = saved


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-memory-check", action="store_true")
    args = parser.parse_args()
    settings = Settings.load()
    spec = get_model("minilm-l6")
    manager = ModelManager(spec, settings.models_dir, idle_unload_seconds=0, memory_check=not args.no_memory_check)
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "bench.db")
        repo = MemoryRepository(db)
        memory = PersonalMemory(repo)
        ids = [memory.remember(text).memory.id for text in MEMORIES]
        index = EmbeddingIndex(manager, repo)
        memory.semantic = index

        avail_before = (physical_memory() or (0, 0))[1]
        t = time.perf_counter()
        manager.embed(["warm up"])
        first_call = time.perf_counter() - t
        st = manager.status()
        t = time.perf_counter()
        index.vectors_for(repo.list())
        index_seconds = time.perf_counter() - t

        sem_top1 = sem_top3 = kw_top1 = kw_top3 = 0
        latencies = []
        rows = []
        for query, expected in QUERIES:
            t = time.perf_counter()
            hits = memory.search(query, limit=3)
            latencies.append(time.perf_counter() - t)
            sem = [h.memory.id for h in hits]
            kw = keyword_rank(memory, query)
            want = ids[expected]
            sem_top1 += bool(sem) and sem[0] == want
            sem_top3 += want in sem
            kw_top1 += bool(kw) and kw[0] == want
            kw_top3 += want in kw
            rows.append({"query": query, "expected": MEMORIES[expected],
                         "semantic_top": MEMORIES[ids.index(sem[0])] if sem else None,
                         "keyword_top": MEMORIES[ids.index(kw[0])] if kw else None})
            mark = "ok" if sem and sem[0] == want else ("~" if want in sem else "XX")
            print(f"  {mark:<3}{query:<48} -> {rows[-1]['semantic_top']}")

        n = len(QUERIES)
        report = {
            "model": spec.key, "date": datetime.now().isoformat(timespec="seconds"),
            "ram_available_before": avail_before, "worker_working_set": st.working_set,
            "load_seconds": st.load_seconds, "first_call_seconds": first_call,
            "index_20_memories_seconds": index_seconds,
            "query_latency_median": statistics.median(latencies), "query_latency_max": max(latencies),
            "semantic_top1": sem_top1, "semantic_top3": sem_top3, "keyword_top1": kw_top1, "keyword_top3": kw_top3,
            "queries": n, "rows": rows,
        }
        print(f"\nworker RAM {st.working_set / 1e6:.0f} MB, load {st.load_seconds:.2f}s, "
              f"first call (incl. checksum) {first_call:.1f}s, index 20 memories {index_seconds:.2f}s")
        print(f"query latency median {report['query_latency_median'] * 1000:.0f} ms, "
              f"max {report['query_latency_max'] * 1000:.0f} ms")
        print(f"top-1: semantic {sem_top1}/{n} vs keyword {kw_top1}/{n};  "
              f"top-3: semantic {sem_top3}/{n} vs keyword {kw_top3}/{n}")
        manager.close()
        db.close()
    out = settings.data_dir / "benchmarks" / f"minilm-l6-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"saved {out}")


if __name__ == "__main__":
    main()
