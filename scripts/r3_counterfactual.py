"""Counterfactual replay for the R3 validation (see evaluation/r3/README.md).

Re-applies variant deterministic checks to the model's STORED judgements (from a results file written
with evidence) and recomputes each case status. No model calls, nothing is changed in Avite.
V0 (current checks) must reproduce the recorded predictions; otherwise the replay is not trustworthy.

Variants (proposals P1 and P2 in the README, NOT applied to the engine):
  V1  scope check: possessive "'s" stripped; a claim's first word counts as a name only if it is an
      acronym or the source document also capitalises it mid-sentence
  V2  passages that are reference-list or citation lines are not evidence
  V3  both

Usage: py scripts/r3_counterfactual.py <results with evidence> <labels.json>
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import avite.hands.research.evidence as ev  # noqa: E402
from r3_validation import case_status  # noqa: E402

CITATION = re.compile(r"^\s*↑|Retrieved \d|Archived from the original|\bdoi:|\bISBN\b", re.I)


def entities_fixed(claim: str, doc: str = "") -> set[str]:
    words = re.findall(r"[A-Za-z][\w'’-]*", claim)
    out = set()
    for i, w in enumerate(words):
        w = re.sub(r"['’]s$", "", w)  # Rwanda's -> Rwanda
        if not w[0].isupper():
            continue
        if i == 0 and not w.isupper() and not re.search(r"[a-z,] " + re.escape(w) + r"\b", doc):
            continue  # a sentence-initial word is a name only if the document capitalises it mid-sentence
        out.add(w.lower())
    return out


def model_raw(item: dict) -> str:
    m = re.match(r"\[downgraded from (\w+):", item.get("rationale") or "")
    return m.group(1) if m else item["classification"]


def replay(row, case, docs, manifest, fix_scope=False, drop_citations=False) -> str:
    original = ev._entities
    items = []
    try:
        for n, it in enumerate(row["evidence"]):
            if drop_citations and CITATION.search(it["quote"]):
                continue
            cls = it["classification"]
            if it["by"] == "model":
                if fix_scope:
                    doc = docs.get(it["source"], "")
                    ev._entities = lambda claim, _d=doc: entities_fixed(claim, _d)
                cls, _ = ev.check_judgement(case["claim"], it["quote"], model_raw(it))
                ev._entities = original
            items.append(ev.Evidence(n, 1, it["source"], it["quote"], 0, len(it["quote"]), "", "", cls, it["by"],
                                     "provisional", "", it.get("rationale"), None, ""))
    finally:
        ev._entities = original
    info = {sid: {"sha": manifest[sid]["content_sha256"]} for sid in case["sources"]}
    return case_status(ev.compare(items, info).status)


def main() -> None:
    rows = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["rows"]
    cases = {c["id"]: c for c in json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))}
    manifest = {m["id"]: m for m in json.loads((ROOT / "evaluation/r3/manifest.json").read_text(encoding="utf-8"))}
    docs = {int(p.stem): p.read_text(encoding="utf-8") for p in (ROOT / "data/eval/r3/sources").glob("*.txt")}
    rows = [r for r in rows if r["id"] in cases and "evidence" in r]
    variants = {"V0 current checks (replay)": {}, "V1 scope-check fix": {"fix_scope": True},
                "V2 drop citation lines": {"drop_citations": True},
                "V3 both": {"fix_scope": True, "drop_citations": True}}
    for name, kw in variants.items():
        preds = {r["id"]: replay(r, cases[r["id"]], docs, manifest, **kw) for r in rows}
        exp = {i: cases[i]["expected"] for i in preds}
        ok = sum(preds[i] == exp[i] for i in preds)
        no_sup = [i for i in preds if exp[i] in ("contradicted", "insufficient")]
        fs = sum(preds[i] in ("supported", "contested") for i in no_sup)
        con = [i for i in preds if exp[i] == "contradicted"]
        rec = sum(preds[i] == "contradicted" for i in con)
        same = sum(preds[r["id"]] == r["predicted"] for r in rows)
        print(f"{name:<28} correct {ok}/{len(preds)}  false support {fs}/{len(no_sup)}  "
              f"contradicted recall {rec}/{len(con)}  same as recorded {same}/{len(rows)}")
        changed = [f"{r['id']}: {r['predicted']} -> {preds[r['id']]}" for r in rows if preds[r["id"]] != r["predicted"]]
        if kw and changed:
            print("    changes: " + "; ".join(changed))


if __name__ == "__main__":
    main()
