"""Checks evaluation/r3/post/p3/examples.json against the stored R3 sources (text only; no model).

For every example source:
  * the passage occurs verbatim in the stored document (records its offsets);
  * each context string (heading, previous) occurs verbatim BEFORE the passage (records offsets);
  * the title equals the stored title, and a stated publication date matches the stored one;
  * every fact span is found where its origin says: the passage (default), context:heading,
    context:previous, or metadata:title (the entity must then appear in the title);
  * every claim-record span occurs in the claim;
  * field lengths against the schema limits (violations are listed, not fatal: they are findings).
Writes evaluation/r3/post/p3/examples-offsets.json and exits non-zero on any mismatch.

Usage: py scripts/r3_p3_examples_check.py
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.hands.research.sources import ResearchLibrary, SourceRepository  # noqa: E402
from avite.memory.database import Database  # noqa: E402

LIMITS = {"entity": 60, "measure": 80, "value": 50, "period": 30, "cue": 30, "qualifier": 40}


def main() -> None:
    base = ROOT / "evaluation" / "r3" / "post" / "p3"
    data = json.loads((base / "examples.json").read_text(encoding="utf-8"))
    problems, limits, offsets = [], [], {}
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(ROOT / "data" / "eval" / "r3" / "avite.db", Path(tmp) / "s.db")
        db = Database(Path(tmp) / "s.db")
        lib = ResearchLibrary(SourceRepository(db), None)
        for x in data["examples"]:
            for k, src in enumerate(x.get("sources", [])):
                claim = src.get("claim", x["claim"])
                cr = src.get("claim_record", x.get("claim_record", {}))
                for f in ("entity", "other_entity", "measure", "value", "period", "cue"):
                    if cr.get(f) and cr[f] not in claim:
                        problems.append(f"{x['id']} claim span {f!r}: {cr[f]!r}")
                for q in cr.get("qualifiers", []):
                    if q not in claim:
                        problems.append(f"{x['id']} claim qualifier {q!r}")
                key = f"{x['id']}#{k}"
                text, title = None, None
                if src.get("source"):
                    text = lib.document(src["source"]).text
                    title = lib.get(src["source"]).title
                    if not src["title"].startswith("(") and src["title"] != title:
                        problems.append(f"{key} title {src['title']!r} != stored {title!r}")
                    if src.get("published") and not str(lib.document(src["source"]).published or "").startswith(src["published"]):
                        pub = lib.document(src["source"]).published
                        if not (pub and src["published"][:4] in str(pub)):
                            problems.append(f"{key} published {src['published']} vs stored {pub}")
                    at = text.find(src["passage"])
                    if at < 0:
                        problems.append(f"{key} passage not in source #{src['source']}")
                        continue
                    offsets[key] = {"source": src["source"], "passage": [at, at + len(src["passage"])]}
                    for name, ctx in (src.get("context") or {}).items():
                        c = text.rfind(ctx, 0, at)
                        if c < 0:
                            problems.append(f"{key} context {name} not found before the passage")
                        else:
                            offsets[key][name] = [c, c + len(ctx)]
                ctx = src.get("context") or {}
                for i, fact in enumerate(src.get("facts", [])):
                    origin = fact.get("origin", {})
                    for f in ("entity", "measure", "value", "period", "cue"):
                        span = fact[f]
                        if not span:
                            continue
                        o = origin.get(f, "passage")
                        if len(span) > LIMITS[f]:
                            limits.append(f"{key} fact {i} {f} has {len(span)} chars > {LIMITS[f]}")
                        if o == "passage":
                            ok = span in src["passage"]
                        elif o.startswith("context:"):
                            ok = span in ctx.get(o.split(":")[1], "")
                            if f in ("value", "cue"):
                                problems.append(f"{key} fact {i} {f} from context is not allowed")
                        elif o == "metadata:title":
                            ok = f == "entity" and title is not None and span.lower() in title.lower()
                        else:
                            ok = False
                        if not ok:
                            problems.append(f"{key} fact {i} {f} {span!r} not found in {o}")
                    for q in fact.get("qualifiers", []):
                        if len(q) > LIMITS["qualifier"]:
                            limits.append(f"{key} fact {i} qualifier has {len(q)} chars > {LIMITS['qualifier']}")
                        if q not in src["passage"]:
                            problems.append(f"{key} fact {i} qualifier {q!r} not in passage")
        db.close()
    (base / "examples-offsets.json").write_text(json.dumps(offsets, indent=1), encoding="utf-8")
    print(f"examples: {len(data['examples'])}; sources checked: {len(offsets)}; mismatches: {len(problems)}")
    for p in problems:
        print("  MISMATCH", p)
    print(f"schema length findings: {len(limits)}")
    for p in limits:
        print("  LIMIT", p)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
