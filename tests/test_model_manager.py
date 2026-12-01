"""Model lifecycle with real worker processes and a scripted fake backend."""

import threading
import time
from dataclasses import replace

import pytest

from avite.intelligence.model_manager import (
    InsufficientMemoryError,
    ModelBusyError,
    ModelCancelledError,
    ModelError,
    ModelManager,
    ModelState,
)
from avite.intelligence.model_registry import MODELS
from avite.intelligence.sysinfo import process_alive

FAKE = "avite.intelligence.backends:FakeBackend"
MSG = [{"role": "user", "content": "hi"}]


@pytest.fixture
def models_dir(tmp_path):
    spec = MODELS["qwen2.5-1.5b"]
    (tmp_path / spec.filename).write_bytes(b"x" * 16)
    return tmp_path


def make(models_dir, fake=None, **kw):
    kw.setdefault("idle_unload_seconds", 0)
    kw.setdefault("verify_file", False)
    kw.setdefault("memory_check", False)
    return ModelManager(MODELS["qwen2.5-1.5b"], models_dir, backend=FAKE,
                        worker_spec_overrides={"fake": fake or {"responses": ["hello"]}}, **kw)


def pid_alive(pid):
    return process_alive(pid) is True


def wait_for_state(manager, state, timeout=10):
    deadline = time.monotonic() + timeout
    while manager.status().state is not state and time.monotonic() < deadline:
        time.sleep(0.01)
    return manager.status().state is state


@pytest.fixture
def managers():
    created = []
    yield created
    for m in created:
        m.close()


def test_loads_on_demand_and_reuses(models_dir, managers):
    m = make(models_dir, {"responses": ["one", "two"]})
    managers.append(m)
    assert m.status().state is ModelState.UNLOADED and m.status().pid is None
    assert m.generate(MSG).text == "one"
    pid = m.status().pid
    assert m.generate(MSG).text == "two"
    assert m.status().pid == pid and m.status().loads == 1
    assert m.status().state is ModelState.READY


def test_unload_terminates_worker_process(models_dir, managers):
    m = make(models_dir)
    managers.append(m)
    m.generate(MSG)
    pid = m.status().pid
    assert pid_alive(pid)
    assert m.unload() is True
    assert not pid_alive(pid)  # the OS has reclaimed the process and its memory
    assert m.status().state is ModelState.UNLOADED
    assert m.unload() is False
    assert m.generate(MSG).text == "hello" and m.status().loads == 2  # reload on demand


def test_idle_unload(models_dir, managers):
    m = make(models_dir, idle_unload_seconds=0.5)
    managers.append(m)
    m.generate(MSG)
    pid = m.status().pid
    deadline = time.monotonic() + 10
    while m.status().state is not ModelState.UNLOADED and time.monotonic() < deadline:
        time.sleep(0.1)
    assert m.status().state is ModelState.UNLOADED
    assert not pid_alive(pid)


def test_insufficient_memory_refuses_to_load(models_dir, managers):
    m = make(models_dir, memory_check=True, memory_probe=lambda: 100_000_000)
    managers.append(m)
    with pytest.raises(InsufficientMemoryError, match="Not enough free memory"):
        m.generate(MSG)
    assert m.status().state is ModelState.UNLOADED and m._process is None


def test_memory_check_warn_mode_loads_anyway(models_dir, managers, caplog):
    m = make(models_dir, memory_check="warn", memory_probe=lambda: 100_000_000)
    managers.append(m)
    with caplog.at_level("WARNING", logger="avite"):
        assert m.generate(MSG).text == "hello"
    assert "expect paging" in caplog.text


def test_missing_model_file(tmp_path, managers):
    m = make(tmp_path)
    managers.append(m)
    with pytest.raises(ModelError, match="not found"):
        m.generate(MSG)


def test_corrupt_model_file_rejected(models_dir, managers):
    m = make(models_dir, verify_file=True)
    managers.append(m)
    with pytest.raises(ModelError, match="wrong size"):
        m.generate(MSG)
    spec = replace(MODELS["qwen2.5-1.5b"], size_bytes=16)
    m2 = ModelManager(spec, models_dir, backend=FAKE, verify_file=True, memory_check=False, idle_unload_seconds=0)
    managers.append(m2)
    with pytest.raises(ModelError, match="SHA-256"):
        m2.generate(MSG)


def test_load_failure_is_reported_and_cleaned_up(models_dir, managers):
    m = make(models_dir, {"fail_load": True})
    managers.append(m)
    with pytest.raises(ModelError, match="simulated load failure"):
        m.generate(MSG)
    assert m.status().state is ModelState.UNLOADED and m._process is None


def test_load_timeout_kills_worker(models_dir, managers):
    m = make(models_dir, {"load_delay": 30}, load_timeout=1)
    managers.append(m)
    with pytest.raises(ModelError, match="took longer"):
        m.generate(MSG)
    assert m._process is None


def test_crash_during_generation_recovers(models_dir, managers):
    m = make(models_dir, {"crash_on_generate": True})
    managers.append(m)
    with pytest.raises(ModelError, match="crashed"):
        m.generate(MSG)
    assert m.status().state is ModelState.UNLOADED
    m._overrides = {"fake": {"responses": ["recovered"]}}
    assert m.generate(MSG).text == "recovered"


def test_cancel_stops_generation_and_keeps_model(models_dir, managers):
    m = make(models_dir, {"delay": 30})
    managers.append(m)

    cancel_requested = threading.Event()

    def cancel_when_busy():
        if wait_for_state(m, ModelState.BUSY):
            cancel_requested.set()
        m.cancel()

    canceller = threading.Thread(target=cancel_when_busy)
    canceller.start()
    started = time.monotonic()
    with pytest.raises(ModelCancelledError):
        m.generate(MSG)
    canceller.join(timeout=10)
    assert time.monotonic() - started < 10
    assert cancel_requested.is_set()
    assert m.status().state is ModelState.READY
    assert m.status().pid is not None and pid_alive(m.status().pid)


def test_timeout_cancels_cooperatively(models_dir, managers):
    m = make(models_dir, {"delay": 30})
    managers.append(m)
    with pytest.raises(ModelCancelledError, match="exceeded"):
        m.generate(MSG, timeout=0.5)
    assert m.status().state is ModelState.READY


def test_stuck_worker_is_killed_after_grace(models_dir, managers):
    m = make(models_dir, {"delay": 60, "hang": True}, cancel_grace=0.5)
    managers.append(m)
    with pytest.raises(ModelCancelledError, match="did not respond"):
        m.generate(MSG, timeout=0.5)
    assert m.status().state is ModelState.UNLOADED and m._process is None


def test_concurrent_generation_is_refused(models_dir, managers):
    m = make(models_dir, {"delay": 2, "responses": ["slow"]})
    managers.append(m)
    results = []
    t = threading.Thread(target=lambda: results.append(m.generate(MSG).text))
    t.start()
    time.sleep(0.3)
    with pytest.raises(ModelBusyError):
        m.generate(MSG)
    t.join()
    assert results == ["slow"]
    assert m.status().loads == 1  # never two loads


def test_worker_refuses_foreign_backend_path():
    from avite.intelligence.worker import _load_backend

    with pytest.raises(ValueError):
        _load_backend("os:system")


def test_cancel_during_load_is_honoured(models_dir, managers):
    """Regression: a cancel issued while the model was still loading used to be cleared and lost."""
    m = make(models_dir, {"load_delay": 30, "delay": 30})
    managers.append(m)

    cancel_requested = threading.Event()

    def cancel_when_loading():
        if wait_for_state(m, ModelState.LOADING):
            cancel_requested.set()
        m.cancel()

    canceller = threading.Thread(target=cancel_when_loading)
    canceller.start()
    started = time.monotonic()
    with pytest.raises(ModelCancelledError, match="loading"):
        m.generate(MSG)
    canceller.join(timeout=10)
    assert time.monotonic() - started < 10
    assert cancel_requested.is_set()
    assert m.status().state is ModelState.UNLOADED and m._process is None


def test_worker_dying_at_startup_is_detected_quickly(models_dir, managers, monkeypatch):
    """Regression: a worker that died before reporting made the manager wait the full load timeout."""
    m = make(models_dir, load_timeout=60)
    managers.append(m)
    m.backend = "avite.intelligence.no_such_module:Backend"  # import fails inside the worker
    started = time.monotonic()
    with pytest.raises(ModelError):
        m.generate(MSG)
    assert time.monotonic() - started < 15
