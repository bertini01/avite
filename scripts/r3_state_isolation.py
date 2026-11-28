"""State-isolation experiment for the evidence classifier (PO decision 5, 2026-11-28).
See evaluation/r3/post/p3/state-isolation/README.md.

Goal: identical inputs must give identical outputs whatever ran before. This compares, on the same
call lists in different orders:
  reuse   - production today: llama-cpp-python reuses the KV cache from the previous call
  reset   - llm.reset() before every call: the whole prompt is evaluated from an empty cache
  prefix  - the shared system-prompt prefix is evaluated once at load; before every call the cache is cut
            back to exactly that prefix (n_tokens = prefix length), so only the rest of the prompt is
            evaluated, always from the same state; nothing is copied
  restore - the same clean state saved with save_state() and restored with load_state(). MEASURED
            UNSAFE here: save_state copies the whole context state (peak working set 2.2 GB; available
            memory fell to 145 MB and the watchdog stopped it). Kept only to document that result.
(The fourth option, a fresh worker process per call, is measured with scripts/r3_c50_order.py
--fresh-per-call through the production ModelManager.)

One child process holds the model, using the PRODUCTION backend class (LlamaCppBackend: same load
parameters, same streaming generate, same grammar) and the PRODUCTION classifier code
(LLMEvidenceClassifier builds the messages). The parent only starts the child and runs a memory
watchdog that kills the child if available memory falls below --stop-below-mb.

Usage:
  py scripts/r3_state_isolation.py --calls calls.json --order C49,C48,C50 --mode reuse|reset|restore
                                   --out run.json [--max-tokens 200] [--only C48#1]
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def child(conn, args: dict) -> None:
    sys.path.insert(0, str(ROOT))
    from avite.config import Settings
    from avite.intelligence.backends import LlamaCppBackend
    from avite.intelligence.evidence_classifier import PROMPT, LLMEvidenceClassifier
    from avite.intelligence.model_registry import get_model

    spec = get_model("qwen2.5-1.5b")
    backend = LlamaCppBackend()
    t = time.perf_counter()
    backend.load(spec.to_worker(Settings.load().models_dir))  # exactly what the production worker loads
    load_s = time.perf_counter() - t
    llm = backend.llm
    info = {"load_seconds": round(load_s, 2), "n_threads": llm.n_threads if hasattr(llm, "n_threads") else None}

    state = None
    if args["mode"] in ("restore", "prefix"):
        # The clean state: the token prefix every classifier prompt shares (system message up to the user
        # turn), found as the common token prefix of two prompts that differ only in the user message.
        from llama_cpp.llama_chat_format import Jinja2ChatFormatter
        fmt = Jinja2ChatFormatter(template=llm.metadata["tokenizer.chat_template"], eos_token="<|im_end|>", bos_token="")
        a = llm.tokenize(fmt(messages=[{"role": "system", "content": PROMPT}, {"role": "user", "content": "A"}]).prompt.encode(),
                         add_bos=False, special=True)
        b = llm.tokenize(fmt(messages=[{"role": "system", "content": PROMPT}, {"role": "user", "content": "B"}]).prompt.encode(),
                         add_bos=False, special=True)
        n = next(i for i, (x, y) in enumerate(zip(a, b)) if x != y)
        t = time.perf_counter()
        llm.reset()
        llm.eval(a[:n])
        info.update({"clean_state_prefix_tokens": n, "prefix_eval_seconds": round(time.perf_counter() - t, 3)})
        prefix_n = n
        if args["mode"] == "restore":  # MEASURED UNSAFE on 8 GB: save_state copies the whole context state
            state = llm.save_state()
            info.update({"state_bytes": int(state.llama_state_size),
                         "state_scores_bytes": int(getattr(state.scores, "nbytes", 0))})

    class InChild:  # stands in for ModelManager.generate: same request dict as the worker receives
        def __init__(self):
            self.spec, self.records = spec, []

        def generate(self, messages, *, json_schema=None, max_tokens=256, temperature=0.2, timeout=120.0):
            restore_s = None
            if args["mode"] == "reset":
                llm.reset()
            elif args["mode"] == "restore":
                t0 = time.perf_counter()
                llm.load_state(state)
                restore_s = round(time.perf_counter() - t0, 4)
            elif args["mode"] == "prefix":
                # Cut back to the clean prefix: positions < prefix_n were evaluated once at load and are never
                # rewritten; llama-cpp-python removes every cached cell after n_tokens before evaluating the rest.
                llm.n_tokens = prefix_n
            cached = llm.n_tokens
            request = {"messages": messages, "json_schema": json_schema,
                       "max_tokens": args["max_tokens"] or max_tokens, "temperature": temperature}
            t0 = time.perf_counter()
            r = backend.generate(request, lambda: False)
            self.records.append({"messages": messages, "request": {k: v for k, v in request.items() if k != "messages"},
                                 "raw_output": r["text"], "finish_reason": r["finish_reason"], "generated_tokens": r["tokens"],
                                 "first_token_seconds": r["first_token_seconds"] and round(r["first_token_seconds"], 3),
                                 "seconds": round(r["seconds"], 3), "wall_seconds": round(time.perf_counter() - t0, 3),
                                 "tokens_in_cache_at_start": cached, "restore_seconds": restore_s})

            class R:  # what LLMEvidenceClassifier reads
                text = r["text"]
            return R()

    mgr = InChild()
    clf = LLMEvidenceClassifier(mgr)
    calls = json.loads(Path(args["calls"]).read_text(encoding="utf-8"))
    for cid in args["order"].split(","):
        entry = calls[cid]
        for i, c in enumerate(entry["p2"]):
            if args["only"] and f"{cid}#{i}" not in args["only"].split(","):
                continue
            j = clf.judge(entry["claim"], c["passage"])
            mgr.records[-1].update({"case": cid, "call_in_case": i, "source": c["source"],
                                    "relation": j.relation if j else "invalid"})
            conn.send(("progress", f"{cid}#{i} -> {mgr.records[-1]['relation']} "
                                   f"({mgr.records[-1]['wall_seconds']}s, finish={mgr.records[-1]['finish_reason']})"))
    conn.send(("done", {"info": info, "calls": mgr.records}))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--calls", required=True)
    ap.add_argument("--order", required=True)
    ap.add_argument("--mode", choices=("reuse", "reset", "prefix", "restore"), required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-tokens", type=int, default=0, help="override (0 = the production value, 200)")
    ap.add_argument("--only", default="", help="comma-separated CASE#index calls to run (default: all)")
    ap.add_argument("--stop-below-mb", type=int, default=600)
    ap.add_argument("--start-min-mb", type=int, default=2200)
    args = ap.parse_args()
    from avite.intelligence.sysinfo import available_memory
    sys.path.insert(0, str(ROOT / "scripts"))
    from r3_c50_order import process_memory  # same counters as the C50 experiment

    avail = lambda: (available_memory() or 0) // 2**20  # noqa: E731
    run = {"started": datetime.now().isoformat(timespec="seconds"), "mode": args.mode, "order": args.order,
           "max_tokens_override": args.max_tokens or None, "available_mb_at_start": avail()}
    if run["available_mb_at_start"] < args.start_min_mb:
        run["result"] = f"not started: {run['available_mb_at_start']} MB available < {args.start_min_mb} MB"
        print(run["result"])
        Path(args.out).write_text(json.dumps(run, indent=1), encoding="utf-8")
        return
    ctx = mp.get_context("spawn")
    parent, kid = ctx.Pipe()
    p = ctx.Process(target=child, args=(kid, vars(args)), daemon=True)
    p.start()
    samples, tripped = [], []

    def watch():
        while p.is_alive():
            a = avail()
            samples.append({"t": datetime.now().strftime("%H:%M:%S"), "available_mb": a, "child": process_memory(p.pid)})
            if a < args.stop_below_mb and not tripped:
                tripped.append(f"available {a} MB < {args.stop_below_mb} MB at {samples[-1]['t']}")
                p.kill()
            time.sleep(1.0)

    threading.Thread(target=watch, daemon=True).start()
    result = None
    while p.is_alive() or parent.poll():
        if parent.poll(0.5):
            kind, payload = parent.recv()
            if kind == "progress":
                print("  ", payload, flush=True)
            else:
                result = payload
                break
    p.join(timeout=10)
    run["result"] = "completed" if result else f"stopped: {tripped[0] if tripped else f'child exit {p.exitcode}'}"
    if result:
        run.update(result)
    ws = [s["child"]["peak_ws_mb"] for s in samples if s["child"]]
    pv = [s["child"]["private_mb"] for s in samples if s["child"]]
    run["memory"] = {"min_available_mb": min((s["available_mb"] for s in samples), default=None),
                     "child_peak_ws_mb": max(ws, default=None), "child_max_private_mb": max(pv, default=None),
                     "watchdog_tripped": tripped[0] if tripped else None}
    run["memory_samples"] = samples
    Path(args.out).write_text(json.dumps(run, indent=1, ensure_ascii=False), encoding="utf-8")
    print(run["result"], run["memory"], run.get("info"))


if __name__ == "__main__":
    main()
