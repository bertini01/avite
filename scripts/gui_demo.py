"""Drives the REAL desktop window end to end: R1 verification, real-model validation and screenshots.

It types into the window's entry box and presses the window's own Send/Cancel buttons and the
confirmation dialog's buttons. It runs on a separate demo data folder (model files hard-linked from
data\\models, no copy), so your normal data is never touched.

Real-model validation (--ai), only if the EXISTING memory guard would allow the load:
  * preflight: available memory (GlobalMemoryStatusEx, the guard's own reading) against the guard's
    own estimate for qwen2.5-1.5b (+ MiniLM if not loaded). If short, the real-model steps are NOT run;
    they are recorded as PENDING with the exact blocker. Nothing is forced, nothing is closed, no
    safeguard is changed. One plain-language request is still sent to show the guard's message.
  * a genuine plain-language request: model load, response, Qwen worker peak memory, UI stalls;
  * a real Cancel pressed while the model is generating (state = busy), with the time to stop;
  * approval safety: the approval records (ids, statuses, fingerprints) before and after the
    cancelled request must be identical.
Screenshots: PrintWindow of Avite's own windows only (nothing else on screen can appear).

Usage: py scripts\\gui_demo.py --demo-dir <empty folder on the same drive> [--ai] [--out docs\\screenshots]
"""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import json
import os
import struct
import sys
import time
import zlib
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from avite.config import Settings  # noqa: E402
from avite.core.lifecycle import build_app  # noqa: E402
from avite.intelligence.model_registry import get_model  # noqa: E402
from avite.intelligence.sysinfo import available_memory  # noqa: E402
from avite.interface.gui import AviteWindow, CoreRunner  # noqa: E402
from avite.logging_setup import configure_logging  # noqa: E402

DRAFT = "draft email to jane@example.com | Subject: Friday | Hi Jane,\\nIs Friday still on?\\nThanks"
MIB = 2**20


def png(path: Path, width: int, height: int, bgra: bytes) -> None:
    rows = b"".join(b"\x00" + bytes(bgra[y * width * 4 + x * 4 + c] for x in range(width) for c in (2, 1, 0))
                    for y in range(height))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


def capture(widget, path: Path) -> None:
    """Image of ONE Avite toplevel only, rendered by the window itself (PrintWindow): other
    applications, notifications or overlapping windows can never appear in it."""
    widget.update_idletasks()
    widget.update()
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    hwnd = user32.GetParent(widget.winfo_id()) or widget.winfo_id()
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    screen = user32.GetDC(0)
    mem = gdi32.CreateCompatibleDC(screen)
    bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
    gdi32.SelectObject(mem, bmp)
    if not user32.PrintWindow(hwnd, mem, 2):  # PW_RENDERFULLCONTENT
        raise RuntimeError("PrintWindow failed; no screenshot written")

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]
    header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(header), 0)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(0, screen)
    png(path, w, h, buf.raw)


def link_models(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        target = dst / f.name
        if f.is_file() and not target.exists():
            os.link(f, target)  # hard link: same file, no copy


def preflight() -> dict:
    need = get_model("qwen2.5-1.5b").estimated_ram() + get_model("minilm-l6").estimated_ram()
    avail = available_memory() or 0
    return {"available_mib": avail // MIB, "guard_needs_mib": need // MIB, "ok": avail >= need,
            "blocker": None if avail >= need else
            f"available memory {avail // MIB} MiB < {need // MIB} MiB required by the existing guard "
            f"(qwen2.5-1.5b {get_model('qwen2.5-1.5b').estimated_ram() // MIB} MiB + minilm-l6 "
            f"{get_model('minilm-l6').estimated_ram() // MIB} MiB). Not forced; nothing closed."}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo-dir", required=True)
    ap.add_argument("--ai", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "docs" / "screenshots"))
    ap.add_argument("--no-shots", action="store_true",
                    help="measure responsiveness without screenshots (PNG encoding runs on the UI thread)")
    args = ap.parse_args()
    import tkinter as tk

    global capture
    if args.no_shots:
        capture = lambda widget, path: None  # noqa: E731
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    demo, out = Path(args.demo_dir).resolve(), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    link_models(ROOT / "data" / "models", demo / "models")
    settings = Settings.load(demo)
    if args.ai:
        settings = dataclasses.replace(settings, model="qwen2.5-1.5b")
    configure_logging(settings)
    report: dict = {"ai": args.ai, "steps": []}
    real_model = False
    if args.ai:
        report["preflight"] = preflight()
        real_model = report["preflight"]["ok"]
        report["real_model_validation"] = "run" if real_model else f"PENDING: {report['preflight']['blocker']}"
    runner = CoreRunner(lambda confirm: build_app(settings, confirm=confirm))
    root = tk.Tk()
    window = AviteWindow(root, runner)
    runner.start()

    steps = [("help", "shot:01-help"), ("remember I prefer short, friendly emails", None)]
    if args.ai:  # a genuine plain-language request (if memory is short: shows the guard's message)
        steps.append(("what do I prefer for emails?", "shot:02-plain-language" if real_model else "shot:02-memory-guard"))
    steps += [(DRAFT, None), ("approve 1", "approve")]
    if real_model:
        steps.append(("please write an email to jane@example.com asking whether Friday is still on", "cancel"))
    state = {"i": -1, "t0": 0.0, "ticks": [], "dialog_done": False, "cancel_at": None, "qwen_peak": 0,
             "approvals_before": None}

    def snapshot_approvals():
        return runner.call(lambda app: [(r.id, str(r.status), r.payload_hash) for r in app.approvals.all()])

    def tick():
        state["ticks"].append(time.monotonic())
        m = getattr(runner.app, "model_manager", None)
        if m is not None:
            ws = m.status().working_set or 0
            state["qwen_peak"] = max(state["qwen_peak"], ws // MIB)
        root.after(50, tick)

    def finish():
        capture(root, out / "06-final.png")
        report["qwen_worker_peak_ws_mib"] = state["qwen_peak"] or None
        report["available_mib_at_end"] = (available_memory() or 0) // MIB
        report["status"] = window.status.get()
        report["transcript"] = window.transcript_text()
        (demo / "gui-demo-report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        window.on_close()

    def step():
        if not window.ready:
            root.after(100, step)
            return
        if window.busy:
            kind = steps[state["i"]][1]
            if kind == "approve" and window.dialog is not None and not state["dialog_done"]:
                state["dialog_done"] = True
                dialog = window.dialog

                def shoot_and_confirm():
                    capture(dialog.top, out / "03-approval-dialog.png")
                    dialog.confirm_button.invoke()  # the explicit Confirm button
                root.after(600, shoot_and_confirm)  # let the dialog finish appearing first
            if kind == "cancel" and state["cancel_at"] is None:
                m = runner.app.model_manager
                if m is not None and str(m.status().state) == "busy":  # the model is generating now
                    state["cancel_at"] = time.monotonic()
                    window.cancel_button.invoke()  # the window's own Cancel button
                    root.after(300, lambda: capture(root, out / "05-cancel-requested.png"))
            root.after(50, step)
            return
        if state["i"] >= 0:  # the previous step finished
            text, kind = steps[state["i"]]
            busy_ticks = [t for t in state["ticks"] if t >= state["t0"]]
            gaps = [b - a for a, b in zip(busy_ticks, busy_ticks[1:])]
            entry = {"command": text[:60], "seconds": round(time.monotonic() - state["t0"], 1),
                     "max_ui_stall_ms": round(1000 * max(gaps)) if gaps else None,
                     "model_status": runner.model_status()}
            if kind == "cancel":
                after = snapshot_approvals()
                entry.update({
                    "cancel_pressed_after_s": round(state["cancel_at"] - state["t0"], 1) if state["cancel_at"] else None,
                    "stopped_s_after_cancel": round(time.monotonic() - state["cancel_at"], 1) if state["cancel_at"] else None,
                    "approvals_unchanged": after == state["approvals_before"],
                    "approvals_before": state["approvals_before"], "approvals_after": after})
            report["steps"].append(entry)
            if kind and kind.startswith("shot:"):
                capture(root, out / f"{kind[5:]}.png")
            if kind == "approve":
                capture(root, out / "04-approved.png")
        state["i"] += 1
        if state["i"] >= len(steps):
            root.after(500, finish)
            return
        if steps[state["i"]][1] == "cancel":
            state["approvals_before"] = snapshot_approvals()
        state["t0"] = time.monotonic()
        window.entry.delete(0, "end")
        window.entry.insert(0, steps[state["i"]][0])
        window.send_button.invoke()  # the window's own Send button
        root.after(100, step)

    root.after(50, tick)
    root.after(200, step)
    root.mainloop()
    print(json.dumps({k: v for k, v in report.items() if k != "transcript"}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
