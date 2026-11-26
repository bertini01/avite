"""Benchmark local models on this machine: memory, load time, latency, structured
output reliability, interpretation accuracy, and a free-text writing sample.

Usage:
    py scripts/benchmark_models.py qwen2.5-1.5b [qwen3-4b ...] [--no-memory-check]

Results are printed and saved to data/benchmarks/<model>-<timestamp>.json.
Nothing is opened, launched, sent or stored in Avite's database.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.config import DEFAULT_SITES, DEFAULT_APPS, Settings  # noqa: E402
from avite.core.router import Router  # noqa: E402
from avite.core.assistant import _mentions_approval  # noqa: E402
from avite.intelligence.composer import EmailComposer  # noqa: E402
from avite.intelligence.interpreter import Interpreter, PendingSummary, parse_interpretation  # noqa: E402
from avite.intelligence.model_manager import ModelError, ModelManager  # noqa: E402
from avite.intelligence.model_registry import get_model  # noqa: E402
from avite.intelligence.schemas import INTERPRETATION_GRAMMAR_SCHEMA  # noqa: E402
from avite.intelligence.sysinfo import physical_memory  # noqa: E402

WRITING_PROMPT = [
    {"role": "system", "content": (
        "You help the user write a reply to a message they received. Write ONLY the reply, in the user's voice, "
        "2-4 sentences, warm and natural. Do not invent facts, plans or promises that are not in the message.")},
    {"role": "user", "content": (
        "Message from my colleague Sam: \"I waited for your update on the report yesterday. I know you're busy but "
        "it left me a bit stuck.\"\nWhat I want to say: I'm sorry, I was in meetings all day, I haven't forgotten, "
        "and I'll send it this afternoon.")},
]


def gb(n: int | None) -> str:
    return f"{n / 1e9:.2f} GB" if n is not None else "n/a"


def bench(key: str, memory_check: bool) -> dict:
    settings = Settings.load()
    spec = get_model(key)
    eval_set = json.loads((ROOT / "scripts" / "nl_eval.json").read_text(encoding="utf-8"))
    sites = {name: url for name, url in DEFAULT_SITES.items()}
    manager = ModelManager(spec, settings.models_dir, idle_unload_seconds=0, memory_check=memory_check)
    interpreter = Interpreter(manager, Router(is_site=lambda s: s.lower().strip() in sites),
                              apps=DEFAULT_APPS, sites=sites)
    report: dict = {"model": key, "file": spec.filename, "license": spec.license, "n_ctx": spec.n_ctx,
                    "date": datetime.now().isoformat(timespec="seconds")}
    total, avail_before = physical_memory() or (None, None)
    report["ram_total"], report["ram_available_before"] = total, avail_before
    print(f"\n=== {key}  (RAM total {gb(total)}, available {gb(avail_before)})")

    # Load (includes one-time SHA-256 verification of the file).
    t = time.perf_counter()
    manager.generate([{"role": "user", "content": "Say OK."}], max_tokens=4)
    report["first_call_seconds"] = time.perf_counter() - t
    st = manager.status()
    report["load_seconds"] = st.load_seconds
    report["worker_working_set"] = st.working_set
    report["ram_available_loaded"] = (physical_memory() or (None, None))[1]
    print(f"load {st.load_seconds:.1f}s (first call incl. checksum {report['first_call_seconds']:.1f}s), "
          f"worker RAM {gb(st.working_set)}")

    pending = [PendingSummary(2, "billing@example.com", "Invoice"), PendingSummary(4, "a@b.com", "Hello")]
    rows, latencies, valid, correct, fields_ok, wrong_cmd = [], [], 0, 0, 0, 0
    for case in eval_set:
        if _mentions_approval(case["text"]) or Router(is_site=lambda s: False).parse(case["text"]).intent.value \
                not in ("unknown", "invalid", "open_app", "open_website"):
            rows.append({"text": case["text"], "note": "handled deterministically; never reaches the model",
                         "deterministic": True})
            correct += 1
            fields_ok += 1
            valid += 1
            print(f"  ok   n/a   {case['text'][:55]:<55} -> deterministic (model not consulted)")
            continue
        messages = interpreter.build_messages(case["text"], pending, [])
        t = time.perf_counter()
        try:
            result = manager.generate(messages, json_schema=INTERPRETATION_GRAMMAR_SCHEMA,
                                      max_tokens=400, temperature=0.1, timeout=180)
        except ModelError as exc:
            rows.append({"text": case["text"], "error": str(exc)})
            print(f"  ERROR {case['text']!r}: {exc}")
            continue
        latency = time.perf_counter() - t
        latencies.append(latency)
        row = {"text": case["text"], "raw": result.text, "seconds": round(latency, 2),
               "tokens_per_second": result.tokens_per_second, "first_token_seconds": result.first_token_seconds}
        try:
            parsed = parse_interpretation(result.text)
            valid += 1
            row["action"] = parsed.action
            if parsed.action == "show_request" and not any(ch.isdigit() for ch in case["text"]):
                parsed.action, parsed.item_id = "show_queue", None  # same deterministic fallback as the app
            ok = parsed.action in case["action"]
            correct += ok
            f_ok = ok and all(getattr(parsed, k) == v for k, v in case.get("fields", {}).items())
            fields_ok += f_ok
            row["correct"], row["fields_ok"] = ok, f_ok
            try:
                proposal = interpreter.to_proposal(parsed, case["text"], pending)
                row["proposal"] = proposal.command_text or f"{proposal.kind}: {proposal.message}"
                if proposal.command_text and parsed.action not in case["action"]:
                    wrong_cmd += 1  # a runnable command the user did not ask for
                    row["wrong_command"] = True
            except Exception as exc:  # grounding / rendering refusal is a *safe* outcome
                row["proposal"] = f"refused: {exc}"
        except Exception as exc:
            row["invalid"] = str(exc)
        rows.append(row)
        mark = "ok " if row.get("fields_ok") else ("~  " if row.get("correct") else "XX ")
        print(f"  {mark}{latency:5.1f}s  {case['text'][:55]:<55} -> {row.get('proposal', row.get('invalid', row.get('action')))}"[:160])

    n = len(eval_set)
    report.update({
        "cases": rows, "wrong_commands": wrong_cmd, "valid_rate": valid / n, "action_accuracy": correct / n, "exact_accuracy": fields_ok / n,
        "latency_median": statistics.median(latencies) if latencies else None,
        "latency_max": max(latencies) if latencies else None,
    })
    lat = (f"latency median {report['latency_median']:.1f}s max {report['latency_max']:.1f}s"
           if latencies else "no successful generations")
    print(f"valid JSON {valid}/{n}, action correct {correct}/{n}, action+fields {fields_ok}/{n}, "
          f"wrong runnable commands {wrong_cmd}/{n}, {lat}")

    t = time.perf_counter()
    writing = manager.generate(WRITING_PROMPT, max_tokens=200, temperature=0.7, timeout=240)
    report["writing_sample"] = writing.text
    report["writing_seconds"] = time.perf_counter() - t
    report["writing_tokens_per_second"] = writing.tokens_per_second
    tps = f"{writing.tokens_per_second:.1f} tok/s" if writing.tokens_per_second else "n/a"
    print(f"writing sample ({report['writing_seconds']:.1f}s, {tps}):\n  {writing.text}")

    composer = EmailComposer(manager)
    email_rows = []
    for request, to in [
        ("send an email to john@example.com saying I'll be late for the 3 o'clock meeting", "john@example.com"),
        ("write to hr@company.rw asking about the status of my application", "hr@company.rw"),
        ("email jane.doe@uni.ac.rw to thank her for the reference letter", "jane.doe@uni.ac.rw"),
        ("email sam@example.org to confirm the date we agreed on", "sam@example.org"),
    ]:
        t = time.perf_counter()
        try:
            r = composer.compose(request, to, ["Prefers concise professional email drafts"])
            outcome = {"kind": r.kind, "subject": r.subject, "body": r.body, "question": r.question, "notes": r.notes}
        except ModelError as exc:
            outcome = {"kind": "error", "error": str(exc)}
        outcome.update(request=request, seconds=round(time.perf_counter() - t, 1))
        email_rows.append(outcome)
        print(f"\n  EMAIL ({outcome['seconds']}s, {outcome['kind']}): {request}")
        if outcome["kind"] == "draft":
            print(f"    Subject: {outcome['subject']}")
            print("    " + outcome["body"].replace("\n", "\n    "))
        else:
            print(f"    {outcome.get('question') or outcome.get('error')}")
        if outcome.get("notes"):
            print(f"    notes: {outcome['notes']}")
    report["emails"] = email_rows

    manager.unload("benchmark done")
    time.sleep(2)
    report["ram_available_after_unload"] = (physical_memory() or (None, None))[1]
    print(f"available RAM: before {gb(avail_before)} | loaded {gb(report['ram_available_loaded'])} | "
          f"after unload {gb(report['ram_available_after_unload'])}")

    out_dir = settings.data_dir / "benchmarks"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{key}-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"saved {out}")
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("models", nargs="+")
    parser.add_argument("--no-memory-check", action="store_true")
    args = parser.parse_args()
    for key in args.models:
        try:
            bench(key, memory_check=not args.no_memory_check)
        except ModelError as exc:
            print(f"\n=== {key}: FAILED: {exc}")


if __name__ == "__main__":
    main()
