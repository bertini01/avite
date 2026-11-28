"""C50 order experiment (PO decision 2026-11-28; see evaluation/r3/post/c50-order/README.md).

Question: does the verdict on a passage depend on which case ran before it in the same Qwen worker
(llama-cpp-python KV-cache prefix reuse)?

Phase 1, `passages` (MiniLM only, no Qwen):
  For each case, compute the exact list of passages the extractor would send to the classifier, in
  order, with the same code the extractor uses (sources in case order, MAX_SOURCES, rank_passages).
  Two variants: "base" = fe32fe4 passage set (passages()), "p2" = evidence_passages().
  Written to a JSON file so phase 2 needs no embedding model.

Phase 2, `replay` (one Qwen worker only, nothing else loaded):
  Replays a sequence of cases through the PRODUCTION path: LLMEvidenceClassifier -> ModelManager ->
  worker process -> llama.cpp, with the same model, n_ctx, threads, schema and temperature 0.
  The manager is wrapped only to record the exact messages, settings and raw output of every call.
  --fresh-per-call unloads the worker after every call, so each call runs in a new process
  (nothing cached from any earlier call).
  A watchdog samples available memory and the worker's memory every second and stops the run
  (kills the worker) if available memory falls below --stop-below-mb.

Usage:
  py scripts/r3_c50_order.py passages --cases L.json --ids C48,C49,C50 --out calls.json
  py scripts/r3_c50_order.py replay --calls calls.json --sequence C48:base,C50:p2 --out run.json
                                    [--fresh-per-call] [--stop-below-mb 600] [--start-min-mb 2200]
"""

from __future__ import annotations

import argparse
import ctypes
import json
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.config import Settings  # noqa: E402
from avite.hands.research.evidence import (MAX_SOURCES, EvidenceStore, evidence_passages,  # noqa: E402
                                           passages, rank_passages)
from avite.hands.research.sources import ResearchLibrary, SourceRepository  # noqa: E402
from avite.intelligence.model_manager import ModelManager  # noqa: E402
from avite.intelligence.model_registry import get_model  # noqa: E402
from avite.intelligence.sysinfo import _ProcessMemoryCounters, available_memory  # noqa: E402
from avite.memory.database import Database  # noqa: E402

MB = 1024 * 1024


def process_memory(pid: int) -> dict | None:
    """Working set, peak working set and private bytes of a process, in MB (Windows)."""
    if sys.platform != "win32" or not pid:
        return None
    k32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessMemoryCounters), ctypes.c_ulong]
    h = k32.OpenProcess(0x1000 | 0x0010, False, pid)
    if not h:
        return None
    try:
        c = _ProcessMemoryCounters()
        c.cb = ctypes.sizeof(c)
        if not psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb):
            return None
        return {"ws_mb": c.WorkingSetSize // MB, "peak_ws_mb": c.PeakWorkingSetSize // MB,
                "private_mb": c.PagefileUsage // MB}
    finally:
        k32.CloseHandle(h)


def avail_mb() -> int:
    return (available_memory() or 0) // MB


def open_library(snapshot: str, tmp: str):
    shutil.copy(snapshot, Path(tmp) / "eval.db")  # never write to the evaluation snapshot
    db = Database(Path(tmp) / "eval.db")
    return db, ResearchLibrary(SourceRepository(db), None), EvidenceStore(db)


# -- phase 1 -----------------------------------------------------------------------------------
def phase_passages(args) -> None:
    cases = {c["id"]: c for c in json.loads(Path(args.cases).read_text(encoding="utf-8"))}
    embedder = ModelManager(get_model("minilm-l6"), Settings.load().models_dir, idle_unload_seconds=0,
                            memory_check="warn")
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        db, library, store = open_library(args.snapshot, tmp)
        for cid in args.ids.split(","):
            case = cases[cid]
            claim = store.add_claim(case["claim"])  # the claim text exactly as the extractor sees it
            sources = [library.get(i) for i in case["sources"]]
            sources = [s for s in sources if s is not None and s.status == "ok"][:MAX_SOURCES]
            entry = {"claim": claim.text, "sources": case["sources"]}
            for variant, split in (("base", passages), ("p2", evidence_passages)):
                calls = []
                for s in sources:
                    doc = library.document(s.id)
                    if doc is None or not doc.text:
                        continue
                    for p, score in rank_passages(claim.text, split(doc.text), embedder):
                        calls.append({"source": s.id, "start": p.start, "end": p.end, "passage": p.text,
                                      "rank_score": round(float(score), 4)})
                entry[variant] = calls
            entry["variants_identical"] = [c["passage"] for c in entry["base"]] == [c["passage"] for c in entry["p2"]]
            out[cid] = entry
            print(f"{cid}: base {len(entry['base'])} calls, p2 {len(entry['p2'])} calls, "
                  f"identical={entry['variants_identical']}", flush=True)
        db.close()
    embedder.close()
    Path(args.out).write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")


# -- phase 2 -----------------------------------------------------------------------------------
class RecordingManager:
    """Pass-through to the real ModelManager that records each request and its raw result."""

    def __init__(self, real: ModelManager) -> None:
        self.real, self.spec, self.records = real, real.spec, []

    def generate(self, messages, **kwargs):
        before = avail_mb()
        t = time.perf_counter()
        result = self.real.generate(messages, **kwargs)
        pid = self.real.status().pid
        self.records.append({
            "messages": messages, "request": kwargs, "raw_output": result.text,
            "finish_reason": result.finish_reason, "generated_tokens": result.tokens,
            "seconds": round(result.seconds, 3), "wall_seconds": round(time.perf_counter() - t, 3),
            "first_token_seconds": result.first_token_seconds and round(result.first_token_seconds, 3),
            "tokens_per_second": result.tokens_per_second and round(result.tokens_per_second, 2),
            "worker_pid": pid, "worker_loads": self.real.status().loads,
            "available_mb_before": before, "available_mb_after": avail_mb(),
            "worker_memory_after": process_memory(pid)})
        return result


class Watchdog(threading.Thread):
    def __init__(self, manager: ModelManager, stop_below_mb: int) -> None:
        super().__init__(daemon=True)
        self.manager, self.stop_below = manager, stop_below_mb
        self.samples, self.tripped, self._halt = [], None, threading.Event()

    def run(self) -> None:
        while not self._halt.wait(1.0):
            pid = self.manager.status().pid
            a = avail_mb()
            mem = process_memory(pid) if pid else None
            self.samples.append({"t": datetime.now().strftime("%H:%M:%S"), "available_mb": a, "worker": mem})
            if a < self.stop_below and self.tripped is None:
                self.tripped = f"available memory {a} MB < {self.stop_below} MB at {self.samples[-1]['t']}"
                proc = self.manager._process  # kill at once; the pending call fails and the run ends
                if proc is not None and proc.is_alive():
                    proc.kill()

    def stop(self) -> None:
        self._halt.set()


def phase_replay(args) -> None:
    import llama_cpp

    from avite.intelligence.evidence_classifier import SCHEMA, LLMEvidenceClassifier

    calls = json.loads(Path(args.calls).read_text(encoding="utf-8"))
    start_avail = avail_mb()
    run = {"started": datetime.now().isoformat(timespec="seconds"), "sequence": args.sequence,
           "fresh_per_call": args.fresh_per_call, "available_mb_at_start": start_avail,
           "thresholds": {"start_min_mb": args.start_min_mb, "stop_below_mb": args.stop_below_mb}}
    if start_avail < args.start_min_mb:
        run["result"] = f"not started: available memory {start_avail} MB < {args.start_min_mb} MB"
        print(run["result"])
        Path(args.out).write_text(json.dumps(run, indent=1), encoding="utf-8")
        return
    spec = get_model("qwen2.5-1.5b")
    real = ModelManager(spec, Settings.load().models_dir, idle_unload_seconds=0, memory_check="warn")
    rec = RecordingManager(real)
    clf = LLMEvidenceClassifier(rec)
    run["settings"] = {"model": spec.key, "file": spec.filename, "sha256": spec.sha256, "n_ctx": spec.n_ctx,
                       "n_threads": spec.n_threads or "physical cores", "llama_cpp_python": llama_cpp.__version__,
                       "temperature": 0.0, "max_tokens": 200, "grammar": "LlamaGrammar.from_json_schema(sort_keys=True)",
                       "schema": SCHEMA, "path": "LLMEvidenceClassifier -> ModelManager worker (spawn) -> llama.cpp"}
    dog = Watchdog(real, args.stop_below_mb)
    dog.start()
    order, n = [], 0
    try:
        for step in args.sequence.split(","):
            cid, variant = step.split(":")
            entry = calls[cid]
            for i, c in enumerate(entry[variant]):
                if dog.tripped:
                    raise RuntimeError(dog.tripped)
                j = clf.judge(entry["claim"], c["passage"])
                r = rec.records[-1]
                r.update({"order": n, "case": cid, "variant": variant, "call_in_case": i, "source": c["source"],
                          "relation": j.relation if j else "invalid"})
                order.append(f"{cid}:{variant}#{i}")
                n += 1
                print(f"{n:>3} {cid}:{variant}#{i} src {c['source']} -> {r['relation']:<13} "
                      f"{r['wall_seconds']:>6.1f}s avail {r['available_mb_after']} MB worker {r['worker_memory_after']}",
                      flush=True)
                if args.fresh_per_call:
                    real.unload("fresh worker per call")
        run["result"] = "completed"
    except Exception as exc:  # memory stop or worker failure: record, never retry
        run["result"] = f"stopped: {dog.tripped or f'{type(exc).__name__}: {exc}'}"
        print(run["result"], flush=True)
    finally:
        dog.stop()
        real.close()
    run["execution_order"] = order
    run["calls"] = rec.records
    ws = [s["worker"]["peak_ws_mb"] for s in dog.samples if s["worker"]]
    pv = [s["worker"]["private_mb"] for s in dog.samples if s["worker"]]
    run["memory"] = {"samples_1s": len(dog.samples), "min_available_mb": min((s["available_mb"] for s in dog.samples), default=None),
                     "worker_peak_ws_mb": max(ws, default=None), "worker_max_private_mb": max(pv, default=None),
                     "watchdog_tripped": dog.tripped}
    run["memory_samples"] = dog.samples
    Path(args.out).write_text(json.dumps(run, indent=1, ensure_ascii=False), encoding="utf-8")
    print("memory:", run["memory"])


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("passages")
    p.add_argument("--cases", required=True)
    p.add_argument("--ids", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--snapshot", default=str(ROOT / "data" / "eval" / "r3" / "avite.db"))
    r = sub.add_parser("replay")
    r.add_argument("--calls", required=True)
    r.add_argument("--sequence", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--fresh-per-call", action="store_true")
    r.add_argument("--stop-below-mb", type=int, default=600)
    r.add_argument("--start-min-mb", type=int, default=2200)
    args = ap.parse_args()
    phase_passages(args) if args.cmd == "passages" else phase_replay(args)


if __name__ == "__main__":
    main()
