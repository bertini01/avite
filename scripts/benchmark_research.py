"""Measure RAM and CPU of research R1 (fetch + extract + store) on real pages.

Usage: py scripts/benchmark_research.py
Uses a temporary data directory. Makes real, polite requests to the listed public pages
(each site's robots.txt is fetched and respected). No language model is loaded.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.config import Settings  # noqa: E402
from avite.core.lifecycle import build_app  # noqa: E402
from avite.intelligence.sysinfo import process_working_set  # noqa: E402

PAGES = [
    "https://en.wikipedia.org/wiki/Rwanda",  # ~2 MB HTML, the size-limit edge
    "https://www.who.int/news-room/fact-sheets/detail/malaria",
    "https://blog.cloudflare.com/the-road-to-quic/",
    "https://docs.python.org/3/library/urllib.robotparser.html",
    "https://paulgraham.com/greatwork.html",
]


def mb() -> float:
    return process_working_set(os.getpid()) / 1e6


def main() -> None:
    base = mb()
    with tempfile.TemporaryDirectory() as tmp:
        t0, c0 = time.perf_counter(), time.process_time()
        app = build_app(Settings(data_dir=Path(tmp)))
        print(f"interpreter {base:.1f} MB -> app built {mb():.1f} MB")
        peak = mb()
        for url in PAGES:
            t, c = time.perf_counter(), time.process_time()
            result = app.dispatcher.handle(f"research add {url}")
            wall, cpu = time.perf_counter() - t, time.process_time() - c
            peak = max(peak, mb())
            s = result.data
            doc = app.dispatcher.research.document(s.id) if s and s.status == "ok" else None
            print(f"  {s.status if s else '?':<10} {s.bytes if s else 0:>9,} B -> {doc.chars if doc else 0:>7,} chars | "
                  f"wall {wall:5.1f}s  cpu {cpu:5.2f}s | RAM {mb():6.1f} MB | {url}")
        print(f"total wall {time.perf_counter() - t0:.1f}s, cpu {time.process_time() - c0:.2f}s, "
              f"peak working set {peak:.1f} MB (+{peak - base:.1f} MB over the bare interpreter)")
        app.close()


if __name__ == "__main__":
    main()
