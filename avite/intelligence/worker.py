"""Model worker process entry point.

The model lives in its own process so that:
* unloading is real: ending the process returns every byte to the OS;
* a hung or crashed native call cannot take Avite down, and can be killed;
* a long generation can be cancelled from the main process.

Protocol over a multiprocessing Pipe (tuples):
    parent -> worker: ("generate", request) | ("shutdown",)
    worker -> parent: ("ready", info) | ("load_error", message)
                      ("result", result) | ("error", message)
"""

from __future__ import annotations

import importlib
import os
import traceback
from typing import Any


def _load_backend(path: str):
    module_name, _, class_name = path.partition(":")
    if not module_name.startswith("avite.intelligence."):
        raise ValueError(f"Refusing to load backend outside avite.intelligence: {path}")
    return getattr(importlib.import_module(module_name), class_name)()


def worker_main(conn, cancel_event, backend_path: str, spec: dict[str, Any]) -> None:
    try:
        backend = _load_backend(backend_path)
        info = backend.load(spec)
        from avite.intelligence.sysinfo import process_working_set

        info["pid"] = os.getpid()
        info["working_set"] = process_working_set(os.getpid())
        conn.send(("ready", info))
    except BaseException as exc:  # report and exit; the parent decides what to do
        conn.send(("load_error", f"{type(exc).__name__}: {exc}"))
        return

    while True:
        try:
            message = conn.recv()
        except (EOFError, OSError):
            return  # parent went away
        if message[0] == "shutdown":
            return
        if message[0] in ("generate", "embed"):
            # The parent clears cancel_event before sending, so a cancel issued
            # right after the request is never lost.
            try:
                if message[0] == "generate":
                    result = backend.generate(message[1], cancel_event.is_set)
                else:
                    result = {"vectors": backend.embed(message[1])}
                conn.send(("result", result))
            except BaseException as exc:
                conn.send(("error", f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}"))
