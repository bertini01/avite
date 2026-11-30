"""Portfolio screenshots of the REAL desktop window, on a separate demo data folder (never your data).

No local model is needed. The research step fetches one public page (WHO malaria fact sheet) through
Avite's own fetcher (robots.txt respected); the evidence relation is computed by the deterministic
numeric rule. Screenshots use PrintWindow on Avite's own window only (see gui_demo.capture), so no
other application or desktop content can appear.

Usage:
  py scripts\\portfolio_shots.py --demo-dir <empty folder> [--out docs\\screenshots]
  py scripts\\portfolio_shots.py --demo-dir <another empty folder> --broken-db   (startup-failure view)
"""

from __future__ import annotations

import argparse
import ctypes
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from avite.config import Settings  # noqa: E402
from avite.core.lifecycle import build_app  # noqa: E402
from avite.interface.gui import AviteWindow, CoreRunner  # noqa: E402
from avite.logging_setup import configure_logging  # noqa: E402
from gui_demo import capture  # noqa: E402

TOUR = [
    ("remember I prefer short, friendly emails", None),
    ("remember goal: publish the Avite portfolio", None),
    ("remember temporarily: dentist appointment on Thursday", None),
    ("memory", "08-memory"),
    ("draft email to jane@example.com | Subject: Friday | Hi Jane,\\nIs Friday still on?\\nThanks", None),
    ("open cmd", None),  # refused: not on the allowlist (shows up in the audit trail)
    ("audit 8", "09-audit-trail"),
    ("research add https://www.who.int/news-room/fact-sheets/detail/malaria", None),
    ("research claim Malaria deaths fell globally in 2024", None),
    ("research extract 1", None),
    ("research evidence 1", "10-research-evidence"),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo-dir", required=True)
    ap.add_argument("--out", default=str(ROOT / "docs" / "screenshots"))
    ap.add_argument("--broken-db", action="store_true", help="show the startup-failure view (damaged database)")
    args = ap.parse_args()
    import tkinter as tk

    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    demo, out = Path(args.demo_dir).resolve(), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    demo.mkdir(parents=True, exist_ok=True)
    if args.broken_db:
        (demo / "avite.db").write_bytes(b"not a database " * 64)
    settings = Settings.load(demo)
    configure_logging(settings)
    runner = CoreRunner(lambda confirm: build_app(settings, confirm=confirm))
    root = tk.Tk()
    root.geometry("1000x760")
    window = AviteWindow(root, runner)
    runner.start()
    state = {"i": -1, "waited": 0, "transcript": ""}

    def finish():
        state["transcript"] = window.transcript_text()
        window.on_close()

    def broken_view():
        if "could not start" not in window.transcript_text() and state["waited"] < 100:
            state["waited"] += 1
            root.after(100, broken_view)
            return
        capture(root, out / "11-startup-failure.png")
        root.after(300, finish)

    def step():
        if not window.ready or window.busy:
            root.after(100, step)
            return
        if state["i"] >= 0 and TOUR[state["i"]][1]:
            capture(root, out / f"{TOUR[state['i']][1]}.png")
        state["i"] += 1
        if state["i"] >= len(TOUR):
            root.after(300, finish)
            return
        window.entry.delete(0, "end")
        window.entry.insert(0, TOUR[state["i"]][0])
        window.send_button.invoke()  # the window's own Send button
        root.after(150, step)

    root.after(300, broken_view if args.broken_db else step)
    root.mainloop()
    print("transcript (end):\n" + state["transcript"][-3000:])


if __name__ == "__main__":
    main()
