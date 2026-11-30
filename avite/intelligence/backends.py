"""Inference backends. They run *inside the model worker process* only.

A backend has two methods:

    load(spec: dict) -> dict                       # returns load statistics
    generate(request: dict, should_stop) -> dict   # returns text + statistics

``should_stop()`` is polled between tokens so generation can be cancelled.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable

_THINK_BLOCK = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


def _physical_cores() -> int:
    logical = os.cpu_count() or 4
    return max(1, logical // 2)  # Intel hyper-threading: 2 logical per core


class LlamaCppBackend:
    """llama.cpp via llama-cpp-python, CPU only."""

    def __init__(self) -> None:
        self.llm = None
        self.spec: dict[str, Any] = {}
        self._grammars: dict[str, Any] = {}  # compiled once per schema

    def load(self, spec: dict[str, Any]) -> dict[str, Any]:
        from llama_cpp import Llama  # imported only in the worker

        self.spec = spec
        started = time.perf_counter()
        self.llm = Llama(
            model_path=spec["path"],
            n_ctx=spec["n_ctx"],
            n_threads=spec.get("n_threads") or _physical_cores(),
            n_gpu_layers=0,
            use_mlock=False,
            embedding=spec.get("kind") == "embedding",
            verbose=False,
        )
        return {"load_seconds": time.perf_counter() - started}

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self.spec.get("kind") != "embedding":
            raise RuntimeError("this model is not an embedding model")
        return [list(map(float, v)) for v in self.llm.embed(texts, normalize=True)]

    def _grammar(self, schema: dict[str, Any]):
        from llama_cpp import LlamaGrammar

        key = json.dumps(schema, sort_keys=True)
        if key not in self._grammars:
            self._grammars[key] = LlamaGrammar.from_json_schema(key, verbose=False)
        return self._grammars[key]

    def generate(self, request: dict[str, Any], should_stop: Callable[[], bool]) -> dict[str, Any]:
        messages = [dict(m) for m in request["messages"]]
        if self.spec.get("disable_thinking") and messages and messages[-1]["role"] == "user":
            messages[-1]["content"] += " /no_think"
        kwargs: dict[str, Any] = {
            "messages": messages,
            "max_tokens": request.get("max_tokens", 256),
            "temperature": request.get("temperature", 0.2),
            "stream": True,
        }
        if request.get("json_schema"):
            # Grammar-constrained decoding: the model can only emit JSON that
            # matches the schema. Output is validated again by the caller.
            kwargs["grammar"] = self._grammar(request["json_schema"])

        started = time.perf_counter()
        first_token_at = None
        pieces: list[str] = []
        tokens = 0
        cancelled = False
        finish_reason = None
        for chunk in self.llm.create_chat_completion(**kwargs):
            if should_stop():
                cancelled = True
                break
            choice = chunk["choices"][0]
            text = choice.get("delta", {}).get("content")
            if text:
                if first_token_at is None:
                    first_token_at = time.perf_counter()
                pieces.append(text)
                tokens += 1
            finish_reason = choice.get("finish_reason") or finish_reason
        elapsed = time.perf_counter() - started
        text = _THINK_BLOCK.sub("", "".join(pieces)).strip()
        gen_seconds = elapsed - ((first_token_at or started) - started)
        return {
            "text": text,
            "cancelled": cancelled,
            "finish_reason": "cancelled" if cancelled else (finish_reason or "stop"),
            "tokens": tokens,
            "seconds": elapsed,
            "first_token_seconds": (first_token_at - started) if first_token_at else None,
            "tokens_per_second": tokens / gen_seconds if gen_seconds > 0 and tokens > 1 else None,
        }


class FakeBackend:
    """Scripted backend for tests. Behaviour comes from ``spec["fake"]``:

    responses: list[str] returned in order (last one repeats)
    load_delay / delay: seconds to sleep (generation sleep is cancellable)
    fail_load: raise during load;  crash_on_generate / crash_on_embed: hard-exit the process
    hang: ignore cancellation while sleeping (simulates a stuck native call)
    """

    def __init__(self) -> None:
        self.cfg: dict[str, Any] = {}
        self.calls = 0

    def load(self, spec: dict[str, Any]) -> dict[str, Any]:
        self.cfg = spec.get("fake", {})
        time.sleep(self.cfg.get("load_delay", 0))
        if self.cfg.get("fail_load"):
            raise RuntimeError("simulated load failure")
        return {"load_seconds": self.cfg.get("load_delay", 0)}

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Deterministic bag-of-words vectors (hashing trick), normalised. Similar
        word sets give similar vectors, which is enough to test the plumbing."""
        if self.cfg.get("crash_on_embed"):
            os._exit(3)
        import hashlib
        import math

        dim = 64
        out = []
        for text in texts:
            vec = [0.0] * dim
            for word in re.findall(r"[a-z0-9]+", text.lower()):
                vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % dim] += 1.0
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([v / norm for v in vec])
        return out

    def generate(self, request: dict[str, Any], should_stop: Callable[[], bool]) -> dict[str, Any]:
        if self.cfg.get("crash_on_generate"):
            os._exit(3)
        deadline = time.monotonic() + self.cfg.get("delay", 0)
        cancelled = False
        while time.monotonic() < deadline:
            if should_stop() and not self.cfg.get("hang"):
                cancelled = True
                break
            time.sleep(0.01)
        responses = self.cfg.get("responses", ["{}"])
        text = responses[min(self.calls, len(responses) - 1)]
        self.calls += 1
        return {"text": "" if cancelled else text, "cancelled": cancelled,
                "finish_reason": "cancelled" if cancelled else "stop", "tokens": len(text.split()),
                "seconds": 0.0, "first_token_seconds": None, "tokens_per_second": None}
