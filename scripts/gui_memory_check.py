"""Memory cost of the desktop window, measured inside one process (R1 verification).

Stages: (1) interpreter + imports, (2) the app as the CLI builds it, (3) + the Tk window driving a few
commands through the core thread, (4) + the MiniLM embedding worker (only if the existing memory guard
allows it). Then counts model worker processes (must be at most one per model: no duplicates).
Uses a separate data folder (model files hard-linked); never forces a load past the guard.

Usage: py scripts\\gui_memory_check.py --demo-dir <folder>
"""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from r3_c50_order import process_memory  # noqa: E402

from avite.intelligence.sysinfo import available_memory  # noqa: E402


def me() -> dict:
    return process_memory(os.getpid())


def children() -> list[dict]:
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          f"Get-CimInstance Win32_Process -Filter \"ParentProcessId={os.getpid()}\" | "
                          "Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"],
                         capture_output=True, text=True, timeout=60).stdout.strip()
    if not out:
        return []
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo-dir", required=True)
    args = ap.parse_args()
    report = {"available_mib_at_start": available_memory() // 2**20, "stages": {}}
    report["stages"]["1 interpreter + avite imports"] = me()

    from avite.config import Settings
    from avite.core.lifecycle import build_app
    from avite.interface.gui import AviteWindow, CoreRunner

    sys.path.insert(0, str(ROOT / "scripts"))
    from gui_demo import link_models
    demo = Path(args.demo_dir).resolve()
    link_models(ROOT / "data" / "models", demo / "models")
    settings = dataclasses.replace(Settings.load(demo), model="qwen2.5-1.5b")

    cli_app = build_app(settings)  # what the CLI builds (no model is loaded until first use)
    report["stages"]["2 + app as the CLI builds it (models not loaded)"] = me()
    cli_app.close()

    import tkinter as tk
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    runner = CoreRunner(lambda confirm: build_app(settings, confirm=confirm))
    root = tk.Tk()
    window = AviteWindow(root, runner)
    runner.start()

    def pump(cond, timeout=60):
        end = time.monotonic() + timeout
        while time.monotonic() < end and not cond():
            root.update()
            time.sleep(0.02)

    pump(lambda: window.ready)
    for text in ("help", "remember I like tea", "memory", "queue"):
        window.entry.insert(0, text)
        window.send()
        pump(lambda: not window.busy)
    report["stages"]["3 + Tk window, 4 commands via the core thread"] = me()

    emb = runner.app.embedding_manager
    avail = available_memory() // 2**20
    if emb is not None and avail * 2**20 >= emb.spec.estimated_ram():
        window.entry.insert(0, "memory tea")  # semantic search: loads MiniLM through the normal path
        window.send()
        pump(lambda: not window.busy)
        s = emb.status()
        report["stages"]["4 + MiniLM worker (separate process)"] = {
            "main_process": me(), "minilm_worker": process_memory(s.pid) if s.pid else None,
            "minilm_state": str(s.state)}
    else:
        report["stages"]["4 MiniLM"] = f"not loaded: guard needs {emb.spec.estimated_ram() // 2**20 if emb else '?'} " \
                                       f"MiB, {avail} MiB available"
    kids = children()
    report["child_processes"] = [{"pid": k["ProcessId"], "name": k["Name"],
                                  "worker": "spawn_main" in (k.get("CommandLine") or "")} for k in kids]
    report["model_workers"] = sum(1 for k in report["child_processes"] if k["worker"])
    report["qwen_worker"] = runner.model_status()
    window.on_close()
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
