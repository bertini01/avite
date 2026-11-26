"""Semantic memory ranking with a local embedding model (all-MiniLM-L6-v2).

* Vectors are computed on demand and cached in SQLite (``memory_embeddings``),
  keyed by a hash of the memory text, so an edited memory is re-embedded.
* The embedding model runs in its own worker process (ModelManager) and is
  unloaded when idle; it is never kept resident next to the chat model.
* Any failure raises, and PersonalMemory falls back to keyword search.
"""

from __future__ import annotations

import hashlib
from array import array
from typing import Sequence

from avite.intelligence.model_manager import ModelManager
from avite.memory.models import Memory
from avite.memory.repositories import MemoryRepository


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pack(vector: Sequence[float]) -> bytes:
    return array("f", vector).tobytes()


def _unpack(blob: bytes) -> list[float]:
    values = array("f")
    values.frombytes(blob)
    return values.tolist()


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))  # vectors are L2-normalised: dot == cosine


class EmbeddingIndex:
    method = "semantic"

    def __init__(self, manager: ModelManager, repo: MemoryRepository) -> None:
        self.manager = manager
        self.repo = repo
        self.model_key = manager.spec.key

    def vectors_for(self, memories: Sequence[Memory]) -> dict[int, list[float]]:
        vectors: dict[int, list[float]] = {}
        missing: list[Memory] = []
        for memory in memories:
            cached = self.repo.embedding(memory.id, self.model_key)
            if cached and cached[0] == _hash(memory.content):
                vectors[memory.id] = _unpack(cached[1])
            else:
                missing.append(memory)
        for start in range(0, len(missing), 32):
            batch = missing[start:start + 32]
            for memory, vector in zip(batch, self.manager.embed([m.content for m in batch])):
                self.repo.store_embedding(memory.id, self.model_key, _hash(memory.content), _pack(vector))
                vectors[memory.id] = vector
        return vectors

    def rank(self, query: str, memories: Sequence[Memory]) -> list[tuple[Memory, float]]:
        if not memories:
            return []
        query_vector = self.manager.embed([query])[0]
        vectors = self.vectors_for(memories)
        scored = [(m, _dot(query_vector, vectors[m.id])) for m in memories if m.id in vectors]
        return sorted(scored, key=lambda pair: -pair[1])
