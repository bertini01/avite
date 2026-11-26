"""Semantic memory: embedding worker, vector cache, app integration, fallback."""

import pytest

from avite.core.lifecycle import build_app
from avite.intelligence.embeddings import EmbeddingIndex
from avite.intelligence.model_manager import ModelManager
from avite.intelligence.model_registry import MODELS

FAKE = "avite.intelligence.backends:FakeBackend"


@pytest.fixture
def embedder(tmp_path):
    spec = MODELS["minilm-l6"]
    models = tmp_path / "models"
    models.mkdir()
    (models / spec.filename).write_bytes(b"x")
    manager = ModelManager(spec, models, backend=FAKE, verify_file=False, memory_check=False, idle_unload_seconds=0)
    yield manager
    manager.close()


class CountingManager:
    def __init__(self, inner):
        self.inner, self.spec, self.texts = inner, inner.spec, []

    def embed(self, texts, **kw):
        self.texts.extend(texts)
        return self.inner.embed(texts, **kw)


def test_embed_returns_one_normalised_vector_per_text(embedder):
    vectors = embedder.embed(["hello world", "goodbye", "hello world"])
    assert len(vectors) == 3 and vectors[0] == vectors[2]
    assert abs(sum(v * v for v in vectors[0]) - 1.0) < 1e-6
    assert embedder.embed([]) == []


def test_index_caches_vectors_and_reembeds_after_edit(app, embedder):
    counting = CountingManager(embedder)
    index = EmbeddingIndex(counting, app.memory.repo)
    a = app.memory.remember("I love hiking in the hills").memory
    b = app.memory.remember("My laptop is a Lenovo").memory
    ranked = index.rank("hiking hills", [a, b])
    assert ranked[0][0].id == a.id and ranked[0][1] > ranked[1][1]
    assert sorted(counting.texts) == sorted(["hiking hills", a.content, b.content])
    counting.texts.clear()
    index.rank("laptop", [a, b])
    assert counting.texts == ["laptop"]  # memory vectors came from the cache
    edited = app.memory.edit(a.id, "I love swimming")
    counting.texts.clear()
    index.rank("swimming", [edited, b])
    assert counting.texts == ["swimming", "I love swimming"]  # only the edited memory is re-embedded


def test_app_uses_semantic_search_when_available(settings, desktop, embedder):
    app = build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url, confirm=desktop.confirm,
                    platform="win32", protocol_apps=desktop.protocol_apps(), embedding_manager=embedder)
    try:
        app.dispatcher.handle("remember My sister's birthday is on 12 March")
        app.dispatcher.handle("remember I prefer concise professional email drafts")
        result = app.dispatcher.handle("memory sister birthday")
        assert result.ok and "semantic search" in result.message
        assert result.data[0].content == "My sister's birthday is on 12 March"
    finally:
        app.close()


def test_model_status_and_unload_cover_the_embedder(settings, desktop, embedder):
    from tests.test_intelligence import StubManager

    app = build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url, confirm=desktop.confirm,
                    platform="win32", protocol_apps=desktop.protocol_apps(), model_manager=StubManager(),
                    embedding_manager=embedder)
    try:
        embedder.embed(["warm up"])
        status = app.dispatcher.handle("model").message
        assert "Embeddings: minilm-l6  state: ready" in status
        pid = embedder.status().pid
        app.dispatcher.handle("model unload")
        assert embedder.status().pid is None and pid is not None
    finally:
        app.close()


def test_semantic_off_without_model_file(settings, desktop):
    from dataclasses import replace

    from tests.test_intelligence import StubManager

    app = build_app(replace(settings, model="qwen2.5-1.5b"), spawner=desktop.spawn, url_opener=desktop.open_url,
                    confirm=desktop.confirm, platform="win32", protocol_apps=desktop.protocol_apps(),
                    model_manager=StubManager())
    try:
        assert app.embedding_manager is None and app.memory.semantic is None
        assert "Embeddings: off" in app.dispatcher.handle("model").message
    finally:
        app.close()
