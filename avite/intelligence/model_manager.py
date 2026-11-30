"""Model lifecycle manager: on-demand load, reuse, idle unload, memory guard,
cancellation, timeouts and crash recovery for one local model.

The manager never interprets model output; it returns text. Callers validate it.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import threading
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable

from avite.errors import AviteError
from avite.intelligence.model_registry import ModelSpec
from avite.intelligence.sysinfo import available_memory, process_working_set
from avite.intelligence.worker import worker_main

log = logging.getLogger(__name__)

LLAMA_BACKEND = "avite.intelligence.backends:LlamaCppBackend"


class ModelError(AviteError):
    """The local model is unavailable or failed. Deterministic commands still work."""


class InsufficientMemoryError(ModelError):
    pass


class ModelBusyError(ModelError):
    pass


class ModelCancelledError(ModelError):
    pass


class ModelState(StrEnum):
    UNLOADED = "unloaded"
    LOADING = "loading"
    READY = "ready"
    BUSY = "busy"
    UNLOADING = "unloading"


@dataclass
class GenerationResult:
    text: str
    finish_reason: str
    tokens: int
    seconds: float
    first_token_seconds: float | None = None
    tokens_per_second: float | None = None


@dataclass
class ModelStatus:
    model: str
    state: ModelState
    pid: int | None = None
    working_set: int | None = None
    load_seconds: float | None = None
    idle_seconds: float | None = None
    loads: int = 0
    last_error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class ModelManager:
    def __init__(
        self,
        spec: ModelSpec,
        models_dir: Path,
        *,
        backend: str = LLAMA_BACKEND,
        idle_unload_seconds: float = 300.0,
        load_timeout: float = 180.0,
        cancel_grace: float = 5.0,
        memory_check: bool | str = True,  # True/"enforce": refuse; "warn": log and load anyway
        memory_probe: Callable[[], int | None] = available_memory,
        verify_file: bool = True,
        worker_spec_overrides: dict[str, Any] | None = None,
    ) -> None:
        self.spec = spec
        self.models_dir = models_dir
        self.backend = backend
        self.idle_unload_seconds = idle_unload_seconds
        self.load_timeout = load_timeout
        self.cancel_grace = cancel_grace
        self.memory_check = memory_check
        self._memory_probe = memory_probe
        self._verify_file = verify_file
        self._overrides = worker_spec_overrides or {}
        self._ctx = mp.get_context("spawn")
        self._lock = threading.Lock()  # one load/generation at a time
        self._cancel = self._ctx.Event()
        self._process = None
        self._conn = None
        self._state = ModelState.UNLOADED
        self._load_info: dict[str, Any] = {}
        self._last_used: float | None = None
        self._idle_timer: threading.Timer | None = None
        self._loads = 0
        self._last_error: str | None = None
        self._verified = False
        self._warning: str | None = None

    # -- public API ------------------------------------------------------------
    def status(self) -> ModelStatus:
        pid = self._process.pid if self._process is not None and self._process.is_alive() else None
        return ModelStatus(
            model=self.spec.key,
            state=self._state,
            pid=pid,
            working_set=process_working_set(pid) if pid else None,
            load_seconds=self._load_info.get("load_seconds"),
            idle_seconds=(time.monotonic() - self._last_used) if self._last_used and pid else None,
            loads=self._loads,
            last_error=self._last_error,
        )

    def generate(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict | None = None,
        max_tokens: int = 256,
        temperature: float = 0.2,
        timeout: float = 120.0,
    ) -> GenerationResult:
        request = {"messages": messages, "json_schema": json_schema,
                   "max_tokens": max_tokens, "temperature": temperature}
        payload = self._request("generate", request, timeout)
        if payload.get("cancelled"):
            raise ModelCancelledError("Generation was cancelled.")
        return GenerationResult(
            text=payload["text"], finish_reason=payload["finish_reason"], tokens=payload["tokens"],
            seconds=payload["seconds"], first_token_seconds=payload.get("first_token_seconds"),
            tokens_per_second=payload.get("tokens_per_second"),
        )

    def embed(self, texts: list[str], *, timeout: float = 60.0) -> list[list[float]]:
        """Normalised embedding vectors (embedding models only)."""
        if not texts:
            return []
        payload = self._request("embed", list(texts), timeout)
        vectors = payload.get("vectors")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise ModelError("The embedding model returned an unexpected result.")
        return vectors

    def _request(self, op: str, request: Any, timeout: float) -> dict:
        if not self._lock.acquire(blocking=False):
            raise ModelBusyError("The model is busy with another request. Try again in a moment.")
        try:
            self._cancel_idle_timer()
            # Clear before loading, so a cancel issued while the model is still
            # loading is honoured instead of being wiped afterwards.
            self._cancel.clear()
            self._ensure_loaded()
            if self._cancel.is_set():
                raise ModelCancelledError("Cancelled while the model was loading.")
            self._state = ModelState.BUSY
            self._conn.send((op, request))
            kind, payload = self._await_reply(timeout)
            self._state = ModelState.READY
            self._last_used = time.monotonic()
            if kind == "error":
                self._last_error = payload.splitlines()[0]
                raise ModelError(f"Model {op} failed: {self._last_error}")
            return payload
        finally:
            if self._state not in (ModelState.UNLOADED, ModelState.UNLOADING):
                self._state = ModelState.READY
                self._schedule_idle_unload()
            self._lock.release()

    def take_warning(self) -> str | None:
        """A warning the user should see once (e.g. loaded under memory override)."""
        warning, self._warning = self._warning, None
        return warning

    def cancel(self) -> None:
        """Ask a running generation to stop (safe to call from another thread)."""
        self._cancel.set()

    def unload(self, reason: str = "requested") -> bool:
        """Stop the worker process. Returns True if a model was loaded."""
        self._cancel_idle_timer()
        process, conn = self._process, self._conn
        self._process = self._conn = None
        self._last_used = None
        if process is None:
            self._state = ModelState.UNLOADED
            return False
        self._state = ModelState.UNLOADING
        try:
            if process.is_alive() and conn is not None:
                conn.send(("shutdown",))
        except (OSError, EOFError):
            pass
        process.join(timeout=5)
        if process.is_alive():
            process.kill()
            process.join(timeout=5)
        if conn is not None:
            conn.close()
        exit_code = process.exitcode
        try:
            process.close()  # release the OS process handle (otherwise a zombie process object lingers)
        except ValueError:
            pass  # still running after kill: leave it to the OS; nothing else holds it
        self._state = ModelState.UNLOADED  # only once the process is really gone
        log.info("Model %s unloaded (%s); worker exit code %s", self.spec.key, reason, exit_code)
        return True

    def close(self) -> None:
        self.unload("shutdown")

    # -- internals -------------------------------------------------------------------
    def _ensure_loaded(self) -> None:
        if self._process is not None and self._process.is_alive():
            return
        if self._process is not None:  # died since last use
            self._last_error = f"worker exited unexpectedly (code {self._process.exitcode})"
            self.unload("worker died")
        try:
            self._check_ready_to_load()
        except ModelError as exc:  # shown by the 'model' status command, so a silent fallback is explainable
            self._last_error = str(exc).split(". ")[0]
            raise
        self._state = ModelState.LOADING
        parent, child = self._ctx.Pipe()
        spec = {**self.spec.to_worker(self.models_dir), **self._overrides}
        process = self._ctx.Process(
            target=worker_main, args=(child, self._cancel, self.backend, spec), daemon=True, name="avite-model"
        )
        started = time.perf_counter()
        process.start()
        child.close()
        self._process, self._conn = process, parent
        try:
            deadline = time.monotonic() + self.load_timeout
            while not parent.poll(0.1):
                if self._cancel.is_set():  # the user cancelled while the model was still loading
                    self.unload("load cancelled")
                    raise ModelCancelledError(f"Cancelled while {self.spec.key} was loading.")
                if not process.is_alive() and not parent.poll(0):  # died before reporting (e.g. startup crash)
                    code = process.exitcode
                    self.unload("worker died during load")
                    raise ModelError(f"The model worker exited during startup (code {code}).")
                if time.monotonic() > deadline:
                    self.unload("load timeout")
                    raise ModelError(f"Loading {self.spec.key} took longer than {self.load_timeout:.0f}s and was aborted.")
            kind, payload = parent.recv()
        except (EOFError, OSError):
            self.unload("worker died during load")
            raise ModelError(f"The model worker crashed while loading {self.spec.key}.") from None
        except BaseException:  # e.g. Ctrl+C mid-load: never leave a half-started worker behind
            self.unload("load interrupted")
            raise
        if kind != "ready":
            self.unload("load error")
            self._last_error = str(payload)
            advice = (" A required package is missing or broken: run setup.cmd in the Avite folder to repair the "
                      "installation." if any(s in str(payload) for s in ("ImportError", "ModuleNotFoundError",
                                                                          "DLL load failed")) else "")
            raise ModelError(f"Could not load {self.spec.key}: {payload}{advice}")
        self._load_info = {**payload, "wall_seconds": time.perf_counter() - started}
        self._loads += 1
        self._last_used = time.monotonic()
        self._state = ModelState.READY
        log.info("Model %s loaded in %.1fs (pid %s)", self.spec.key, self._load_info["wall_seconds"], payload.get("pid"))

    def _check_ready_to_load(self) -> None:
        """File present and verified, and enough free memory (the guard). Raises ModelError otherwise."""
        path = self.spec.path(self.models_dir)
        if not path.is_file():
            raise ModelError(f"Model file not found: {path}. Run setup.cmd in the Avite folder to check the model "
                             "files and download them (it asks before downloading).")
        if self._verify_file and not self._verified:
            self._check_file(path)
        if self.memory_check:
            available = self._memory_probe()
            needed = self.spec.estimated_ram()
            if available is not None and available < needed and self.memory_check == "warn":
                log.warning("Loading %s with %.1f GB available (needs ~%.1f GB): expect paging",
                            self.spec.key, available / 1e9, needed / 1e9)
                self._warning = (f"memory override active: {self.spec.key} was loaded with only "
                                 f"{available / 1e9:.1f} GB free (needs ~{needed / 1e9:.1f} GB). "
                                 "Expect slow responses while Windows pages memory.")
            elif available is not None and available < needed:
                raise InsufficientMemoryError(
                    f"Not enough free memory to load {self.spec.key}: needs about {needed / 1e9:.1f} GB, "
                    f"{available / 1e9:.1f} GB available. Close some applications, use a smaller model, or set "
                    "AVITE_MODEL_MEMORY_CHECK=warn to load anyway (slower while Windows pages memory)."
                )

    def _check_file(self, path: Path) -> None:
        import hashlib

        size = path.stat().st_size
        if size != self.spec.size_bytes:
            raise ModelError(f"{path.name} has the wrong size ({size} bytes, expected {self.spec.size_bytes}); "
                             "it may be incomplete or corrupted. Run setup.cmd to check and replace it.")
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(8 * 1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != self.spec.sha256:
            raise ModelError(f"{path.name} failed its SHA-256 check and will not be loaded. Run setup.cmd to check "
                             "and replace it.")
        self._verified = True

    def _await_reply(self, timeout: float) -> tuple[str, Any]:
        """Wait for the worker. Ctrl+C or timeout cancels; a stuck worker is killed."""
        conn = self._conn
        deadline = time.monotonic() + timeout
        try:
            while not conn.poll(0.1):
                if not self._process.is_alive():
                    self._last_error = f"worker crashed (exit code {self._process.exitcode})"
                    self.unload("worker crashed")
                    raise ModelError("The model worker crashed during generation. It will restart on the next request.")
                if time.monotonic() > deadline:
                    return self._abort(f"Generation exceeded {timeout:.0f}s")
        except KeyboardInterrupt:
            self._abort("Cancelled by user")
        try:
            return conn.recv()
        except (EOFError, OSError):
            self._process.join(timeout=2)
            code = self._process.exitcode
            self._last_error = f"worker crashed (exit code {code})" if code is not None else "worker connection lost"
            self.unload("worker connection lost")
            raise ModelError("The model worker crashed during generation. It will restart on the next request.") from None

    def _abort(self, why: str):
        self._cancel.set()
        if self._conn.poll(self.cancel_grace):  # cooperative stop between tokens
            self._conn.recv()
            raise ModelCancelledError(f"{why}; generation stopped.")
        self.unload("unresponsive after cancel")  # native call stuck: kill the process
        raise ModelCancelledError(f"{why}; the model did not respond and was unloaded.")

    def _schedule_idle_unload(self) -> None:
        if self.idle_unload_seconds <= 0:
            return
        timer = threading.Timer(self.idle_unload_seconds, self._idle_unload)
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def _cancel_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _idle_unload(self) -> None:
        if self._lock.acquire(blocking=False):  # never unload mid-generation
            try:
                if self._state is ModelState.READY:
                    self.unload(f"idle for {self.idle_unload_seconds:.0f}s")
            finally:
                self._lock.release()
