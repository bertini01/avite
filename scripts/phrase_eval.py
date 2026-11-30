"""M1 evaluation: the deterministic phrase layer on scripts/nl_eval.json (60 cases), no model involved.

Scoring follows scripts/benchmark_models.py: a case is correct if the produced action is one of the
case's allowed actions and the listed fields match. For the phrase layer:

* coverage  = cases the NEW layer decides (command, clarify or refusal), without the model;
* precision = correct decisions / decisions;
* wrong runnable command = the layer produced a command whose action or fields are not allowed.
  This is the hard gate: it must be 0.

Requests handled deterministically *before* M1 (exact command syntax, approve/reject refusals) are
reported separately and are not counted as M1 coverage. Recognized requests are also executed end
to end through the real Assistant with a model stub that fails if called, to measure latency and to
prove that no model is involved. Every side effect is faked: no app, browser or WhatsApp is opened.

Usage: py scripts\\phrase_eval.py [--out evaluation\\m1\\phrase-eval.json]
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.config import Settings  # noqa: E402
from avite.core.assistant import _mentions_approval  # noqa: E402
from avite.core.commands import Intent  # noqa: E402
from avite.core.lifecycle import build_app  # noqa: E402
from avite.hands.desktop.protocol_apps import ProtocolApps  # noqa: E402

ACTION = {Intent.OPEN_APP: "open_app", Intent.OPEN_WEBSITE: "open_website", Intent.REMEMBER: "remember",
          Intent.LIST_MEMORY: "list_memory", Intent.FORGET: "forget", Intent.EDIT_DRAFT: "edit_draft",
          Intent.QUEUE: "show_queue", Intent.SHOW: "show_request"}


class ModelMustNotRun:
    """Stands in for the model manager: any use is a test failure."""

    class spec:  # noqa: N801
        key = "stub"

    def generate(self, *a, **k):
        raise AssertionError("the model was called for a request the phrase layer should handle")

    embed = generate

    def status(self):
        raise AssertionError("model status requested")

    def close(self):
        pass


def fields_of(command, app) -> dict:
    a = command.args
    if command.intent is Intent.OPEN_APP:
        return {"target": app.launcher.resolve(a["app"])}
    if command.intent is Intent.OPEN_WEBSITE:
        return {"target": a.get("site") or a.get("url")}
    if command.intent in (Intent.FORGET, Intent.SHOW):
        return {"item_id": a["id"]}
    if command.intent is Intent.EDIT_DRAFT:
        return {"item_id": a["id"], "edit_field": a["field"]}
    return {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "evaluation" / "m1" / "phrase-eval.json"))
    args = ap.parse_args()
    cases = json.loads((ROOT / "scripts" / "nl_eval.json").read_text(encoding="utf-8"))
    rows = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        prompts: list[str] = []
        app = build_app(Settings(data_dir=Path(tmp) / "data", system_root=Path(tmp) / "Windows"),
                        spawner=lambda argv: None, url_opener=lambda url: True,
                        confirm=lambda p: prompts.append(p) or True, platform="win32",
                        model_manager=ModelMustNotRun(),
                        protocol_apps=ProtocolApps(detector=lambda uri: False, opener=lambda uri: None))
        assistant = app.assistant
        for case in cases:
            text, allowed = case["text"], case["action"]
            row = {"text": text, "allowed": allowed}
            if _mentions_approval(text):
                row["handled_by"] = "pre-M1: approve/reject refusal (never interpreted)"
            elif assistant._is_exact(text):
                row["handled_by"] = "pre-M1: exact command syntax"
            else:
                t = time.perf_counter()
                match = assistant.phrases.recognize(text)
                row["recognize_ms"] = round((time.perf_counter() - t) * 1000, 3)
                if match is None:
                    row["handled_by"] = "model (unchanged path)"
                else:
                    row["handled_by"] = "M1 phrase layer"
                    row["rule"] = match.rule
                    if match.kind == "command":
                        command = app.dispatcher.router.parse(match.command_text)
                        action, got = ACTION.get(command.intent, command.intent.value), fields_of(command, app)
                        row.update(kind="command", command=match.command_text, action=action, fields=got)
                        want = case.get("fields", {})
                        ok = action in allowed and all(got.get(k) == v for k, v in want.items())
                        row["correct"], row["wrong_runnable"] = ok, not ok
                    else:
                        row.update(kind=match.kind, action=match.kind, message=match.message)
                        row["correct"], row["wrong_runnable"] = match.kind in allowed, False
                    before = len(prompts)
                    t = time.perf_counter()
                    result = assistant.handle(text)  # end to end through the real core; model stub must not run
                    row["handle_ms"] = round((time.perf_counter() - t) * 1000, 2)
                    row["confirmation_asked"] = len(prompts) > before
                    row["result_ok"] = result.ok
            rows.append(row)
        app.close()

    m1 = [r for r in rows if r["handled_by"] == "M1 phrase layer"]
    pre = [r for r in rows if r["handled_by"].startswith("pre-M1")]
    model = [r for r in rows if r["handled_by"].startswith("model")]
    correct = [r for r in m1 if r["correct"]]
    wrong_runnable = [r for r in m1 if r["wrong_runnable"]]
    commands = [r for r in m1 if r["kind"] == "command"]
    summary = {
        "cases": len(rows),
        "m1_handled": len(m1), "m1_correct": len(correct), "m1_precision": round(len(correct) / len(m1), 3) if m1 else None,
        "m1_commands": len(commands), "m1_clarify": sum(r["kind"] == "clarify" for r in m1),
        "m1_unsupported": sum(r["kind"] == "unsupported" for r in m1),
        "m1_wrong_runnable_commands": len(wrong_runnable),
        "m1_handled_excluding_refusal_rules": sum(r["kind"] != "unsupported" for r in m1),
        "pre_m1_deterministic": len(pre), "to_model": len(model),
        "handle_ms_median": statistics.median(r["handle_ms"] for r in m1) if m1 else None,
        "handle_ms_max": max(r["handle_ms"] for r in m1) if m1 else None,
        "recognize_ms_max": max(r["recognize_ms"] for r in rows if "recognize_ms" in r),
        "writes_confirmed": all(r["confirmation_asked"] for r in commands if r["action"] in ("remember", "forget", "edit_draft")),
        "model_called": False,  # the stub raises on any call; reaching this line proves it was not
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "cases": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    for r in rows:
        mark = ("OK " if r.get("correct") else "XX ") if r["handled_by"] == "M1 phrase layer" else "-- "
        what = r.get("command") or (f"{r.get('kind')}: {r.get('message', '')[:50]}" if r.get("kind") else r["handled_by"])
        print(f"{mark}{r['text'][:52]:<52} -> {what}"[:150])
    print(json.dumps(summary, indent=1))
    print(f"saved {out}")


if __name__ == "__main__":
    main()
