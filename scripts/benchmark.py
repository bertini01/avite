"""Measure startup, command latency and memory use (no apps or websites are opened).

Usage: py scripts/benchmark.py
"""

from __future__ import annotations

import ctypes
import statistics
import sys
import tempfile
import time
from pathlib import Path

T0 = time.perf_counter()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from avite.config import Settings  # noqa: E402
from avite.core.lifecycle import build_app  # noqa: E402

T_IMPORT = time.perf_counter()


def rss_mb() -> float | None:
    if sys.platform != "win32":
        return None

    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong)] + [
            (n, ctypes.c_size_t) for n in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
            )
        ]

    c = Counters()
    c.cb = ctypes.sizeof(c)
    kernel32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_ulong]
    if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb):
        return None
    return c.WorkingSetSize / 1e6


def timed(app, text: str, n: int) -> tuple[float, float]:
    samples = []
    for _ in range(n):
        start = time.perf_counter()
        app.dispatcher.handle(text)
        samples.append((time.perf_counter() - start) * 1000)
    return statistics.median(samples), max(samples)


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t = time.perf_counter()
        app = build_app(Settings(data_dir=Path(tmp)))
        t_build = time.perf_counter()
        print(f"import modules      {(T_IMPORT - T0) * 1000:7.1f} ms")
        print(f"build app (new db)  {(t_build - t) * 1000:7.1f} ms")
        for label, cmd, n in [
            ("remember", "remember benchmark note {}", 200),
            ("memory (list)", "memory", 200),
            ("draft email", "draft email to a@example.com | Subject: S | Body", 200),
            ("queue", "queue", 50),
            ("help", "help", 200),
        ]:
            if "{}" in cmd:
                samples = []
                for i in range(n):
                    s = time.perf_counter()
                    app.dispatcher.handle(cmd.format(i))
                    samples.append((time.perf_counter() - s) * 1000)
                med, worst = statistics.median(samples), max(samples)
            else:
                med, worst = timed(app, cmd, n)
            print(f"{label:<19} {med:7.2f} ms median  {worst:7.2f} ms max  (n={n})")
        mem = rss_mb()
        if mem is not None:
            print(f"working set         {mem:7.1f} MB")
        app.close()


if __name__ == "__main__":
    main()
