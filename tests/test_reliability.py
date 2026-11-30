"""R3 reliability pass: failure scenarios reproduced on isolated data (docs/r3-reliability.md).

Each test either guards a fix made in R3 or pins behaviour that was verified to be correct, so a
regression is caught. No test touches the real data folder, the real models or the real Start Menu.
"""

from __future__ import annotations

import hashlib
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from avite.config import Settings
from avite.core.lifecycle import build_app
from avite.errors import DatabaseOpenError, DatabaseVersionError
from avite.interface import cli
from avite.intelligence.model_manager import ModelError, ModelManager
from avite.intelligence.model_registry import MODELS
from avite.memory import database
from avite.memory.database import MIGRATIONS, SCHEMA_VERSION, Database

FAKE = "avite.intelligence.backends:FakeBackend"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# -- 7/8: database: older schemas, damaged file, failed and interrupted migrations ------------------------
SEED = [
    "INSERT INTO memories (content, created_at) VALUES ('I prefer tea', 't')",
    "INSERT INTO drafts (channel, recipient, subject, body, created_at, updated_at) "
    "VALUES ('email', 'a@b.c', 's', 'b', 't', 't')",
    "INSERT INTO approval_requests (action_type, payload_json, payload_hash, status, requested_by, created_at) "
    f"VALUES ('email.send', '{{}}', '{'a' * 64}', 'pending', 'user', 't')",
    "INSERT INTO approval_requests (action_type, payload_json, payload_hash, status, requested_by, created_at) "
    f"VALUES ('email.send', '{{}}', '{'b' * 64}', 'rejected', 'user', 't')",
    "DELETE FROM approval_requests WHERE id = 2",  # the id counter must survive upgrades: ids are never reused
    "INSERT INTO audit_log (ts, origin, event, outcome, details_json) VALUES ('t', 'user', 'x', 'ok', '{}')",
]


def build_old(path: Path, version: int) -> None:
    conn = sqlite3.connect(path, isolation_level=None)
    for v, script in MIGRATIONS:
        if v > version:
            break
        conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {v};\nCOMMIT;")
        if v == 1:
            for stmt in SEED:
                conn.execute(stmt)
    conn.close()


def records(path: Path) -> dict:
    conn = sqlite3.connect(path)
    try:
        return {
            "memories": conn.execute("SELECT id, content FROM memories").fetchall(),
            "drafts": conn.execute("SELECT id, recipient, subject, body FROM drafts").fetchall(),
            "approvals": conn.execute("SELECT id, payload_hash, status FROM approval_requests").fetchall(),
            "audit": conn.execute("SELECT id, event, outcome FROM audit_log").fetchall(),
            "seq": conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'approval_requests'").fetchone(),
        }
    finally:
        conn.close()


def version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("start", range(1, SCHEMA_VERSION))
def test_every_older_schema_upgrades_with_data_intact(tmp_path, start):
    path = tmp_path / "avite.db"
    build_old(path, start)
    before = records(path)
    Database(path).close()
    assert version(path) == SCHEMA_VERSION and records(path) == before


def test_damaged_database_is_reported_and_never_modified(tmp_path):
    path = tmp_path / "avite.db"
    path.write_bytes(b"this is not a database " * 40)
    digest = sha(path)
    with pytest.raises(DatabaseOpenError, match="not deleted or replaced") as err:
        Database(path)
    assert "backup" in str(err.value) and "--data-dir" in str(err.value)
    assert sha(path) == digest


def test_locked_database_names_the_likely_cause(tmp_path):
    path = tmp_path / "avite.db"
    Database(path).close()
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(DatabaseOpenError, match="another Avite window"):
            Database(path)
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_failed_migration_rolls_back_to_the_previous_version(tmp_path, monkeypatch):
    path = tmp_path / "avite.db"
    build_old(path, SCHEMA_VERSION)
    before = records(path)
    broken = (SCHEMA_VERSION + 1, "CREATE TABLE half_done (a); INSERT INTO no_such_table VALUES (1);")
    monkeypatch.setattr(database, "MIGRATIONS", (*MIGRATIONS, broken))
    monkeypatch.setattr(database, "SCHEMA_VERSION", SCHEMA_VERSION + 1)
    with pytest.raises(DatabaseOpenError):
        Database(path)
    assert version(path) == SCHEMA_VERSION and records(path) == before
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'half_done'").fetchone() is None
    conn.close()


KILL_DURING_MIGRATION = r"""
import os, sys
from avite.memory import database
real = database.sqlite3.connect
def connect(*a, **k):
    conn = real(*a, **k)
    conn.set_trace_callback(lambda sql: os._exit(9) if sys.argv[2] in sql else None)
    return conn
database.sqlite3.connect = connect
database.Database(sys.argv[1])
"""


@pytest.mark.parametrize("kill_at, survives", [("DROP TABLE drafts", 2), ("ALTER TABLE drafts_v3", 2),
                                                ("PRAGMA user_version = 6", 5)])
def test_hard_kill_during_migration_loses_nothing(tmp_path, kill_at, survives):
    """The process is killed inside a migration transaction (power loss, Task Manager). SQLite's journal
    restores the last committed version; the next start completes the upgrade."""
    path = tmp_path / "avite.db"
    build_old(path, 2)
    before = records(path)
    root = Path(__file__).resolve().parent.parent
    proc = subprocess.run([sys.executable, "-c", KILL_DURING_MIGRATION, str(path), kill_at], cwd=root,
                          capture_output=True, timeout=60)
    assert proc.returncode == 9
    assert version(path) == survives and records(path) == before
    Database(path).close()
    assert version(path) == SCHEMA_VERSION and records(path) == before


def test_hard_kill_during_v7_memory_history_migration_rolls_back(tmp_path):
    path = tmp_path / "avite.db"
    build_old(path, 6)
    before = records(path)
    root = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [sys.executable, "-c", KILL_DURING_MIGRATION, str(path), "CREATE TRIGGER memory_revisions_no_delete"],
        cwd=root, capture_output=True, timeout=60,
    )
    assert proc.returncode == 9
    assert version(path) == 6 and records(path) == before
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'memory_revisions'").fetchone() is None
    conn.close()
    Database(path).close()
    assert version(path) == SCHEMA_VERSION and records(path) == before


def test_newer_schema_is_still_refused_without_changes(tmp_path):
    path = tmp_path / "avite.db"
    Database(path).close()
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    digest = sha(path)
    with pytest.raises(DatabaseVersionError):
        Database(path)
    assert sha(path) == digest


# -- 9: startup failures are shown, never a raw traceback or a silent exit --------------------------------
@pytest.fixture
def no_pause(monkeypatch):
    monkeypatch.setattr(cli, "_own_console", lambda *a, **k: False)


def test_cli_with_damaged_database_explains_instead_of_traceback(tmp_path, capsys, no_pause):
    data = tmp_path / "data"
    data.mkdir()
    (data / "avite.db").write_bytes(b"garbage " * 100)
    digest = sha(data / "avite.db")
    assert cli.main(["--data-dir", str(data), "-c", "memory"]) == 2
    err = capsys.readouterr().err
    assert "could not be opened" in err and "Traceback" not in err
    assert sha(data / "avite.db") == digest


def test_unusable_data_folder_is_reported_in_cli_and_window(tmp_path, capsys, monkeypatch, no_pause):
    not_a_folder = tmp_path / "file"
    not_a_folder.write_text("x")
    assert cli.main(["--data-dir", str(not_a_folder), "-c", "memory"]) == 2
    assert "data folder" in capsys.readouterr().err
    boxes = []
    from avite.interface import gui
    monkeypatch.setattr(gui, "show_error_box", boxes.append)
    assert cli.main(["--data-dir", str(not_a_folder), "--gui"]) == 2  # pythonw: no console, so a dialog
    assert boxes and "data folder" in boxes[0]


def test_tk_failure_is_shown_in_a_native_dialog(settings, monkeypatch):
    import tkinter

    from avite.interface import gui

    def broken_tk():
        raise tkinter.TclError("Can't find a usable init.tcl")
    boxes = []
    monkeypatch.setattr(tkinter, "Tk", broken_tk)
    monkeypatch.setattr(gui, "show_error_box", boxes.append)
    assert gui.run(settings) == 2
    assert boxes and "setup.cmd" in boxes[0]


def test_startup_message_waits_when_the_console_closes_on_exit(monkeypatch, capsys):
    prompts = []
    monkeypatch.setattr(cli, "_own_console", lambda *a, **k: True)
    assert cli._startup_failed("Avite could not start: x", read=prompts.append) == 2
    assert prompts == ["Press Enter to close this window."]


@pytest.mark.parametrize("count, in_venv, own", [(1, False, True), (2, True, True), (2, False, False),
                                                 (3, True, False), (0, False, False)])
def test_own_console_detection(count, in_venv, own):
    assert cli._own_console(count, in_venv) is own


# -- 3: missing packages ----------------------------------------------------------------------------------
def test_cli_without_ai_packages_falls_back_like_the_window(tmp_path, capsys, monkeypatch, no_pause):
    real = cli.build_app

    def build(settings, **kw):
        if settings.model:
            raise ImportError("No module named 'pydantic'", name="pydantic")
        return real(settings, **kw)
    monkeypatch.setattr(cli, "build_app", build)
    assert cli.main(["--data-dir", str(tmp_path / "d"), "--ai", "-c", "remember I prefer tea", "-c", "memory"]) == 0
    captured = capsys.readouterr()
    assert "setup.cmd" in captured.err and "pip install" not in captured.err
    assert "I prefer tea" in captured.out


def test_model_package_failure_in_the_worker_points_to_setup(tmp_path):
    spec = MODELS["minilm-l6"]
    (tmp_path / spec.filename).write_bytes(b"x")
    m = ModelManager(spec, tmp_path, backend="avite.intelligence.no_such_module:Backend", verify_file=False,
                     memory_check=False, idle_unload_seconds=0)
    try:
        with pytest.raises(ModelError, match="setup.cmd"):
            m.embed(["hello"])
    finally:
        m.close()


# -- 1/2/4: missing, damaged or unloadable model: the reason is kept for the 'model' status ---------------
@pytest.mark.parametrize("content, reason", [(None, "not found"), (b"short", "wrong size")])
def test_model_problem_is_shown_by_model_status(settings, tmp_path, content, reason):
    models = tmp_path / "models"
    models.mkdir()
    spec = MODELS["qwen2.5-1.5b"]
    if content is not None:
        (models / spec.filename).write_bytes(content)
    manager = ModelManager(spec, models, backend=FAKE, memory_check=False, idle_unload_seconds=0)
    app = build_app(settings, model_manager=manager)
    try:
        result = app.assistant.handle("I need to do some quick math")  # needs the model (memory questions no longer do: M1)
        assert not result.ok and "setup.cmd" in result.message
        status = app.assistant.handle("model").message
        assert "last error" in status and reason in status
    finally:
        app.close()


def test_memory_guard_refusal_is_recorded_and_nothing_loads(tmp_path):
    spec = MODELS["qwen2.5-1.5b"]
    (tmp_path / spec.filename).write_bytes(b"x")
    m = ModelManager(spec, tmp_path, backend=FAKE, verify_file=False, memory_probe=lambda: 100 * 2**20,
                     idle_unload_seconds=0)
    with pytest.raises(ModelError, match="Not enough free memory"):
        m.generate([{"role": "user", "content": "hi"}])
    assert m.status().pid is None and m.status().loads == 0
    assert "Not enough free memory" in m.status().last_error


# -- 5/6: worker crashes never approve or execute anything; the next request recovers ---------------------
def fake_manager(key: str, models: Path, fake: dict) -> ModelManager:
    spec = MODELS[key]
    (models / spec.filename).write_bytes(b"x" * 16)
    return ModelManager(spec, models, backend=FAKE, verify_file=False, memory_check=False, idle_unload_seconds=0,
                        worker_spec_overrides={"fake": fake})


def approval_rows(app) -> list[tuple]:
    return [tuple(r) for r in app.db.execute("SELECT id, status, payload_hash FROM approval_requests ORDER BY id")]


@pytest.fixture
def crash_app(settings, desktop, tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    qwen = fake_manager("qwen2.5-1.5b", models, {"crash_on_generate": True})
    mini = fake_manager("minilm-l6", models, {"crash_on_embed": True})
    app = build_app(settings, spawner=desktop.spawn, url_opener=desktop.open_url, confirm=desktop.confirm,
                    platform="win32", protocol_apps=desktop.protocol_apps(), model_manager=qwen,
                    embedding_manager=mini)
    assert app.assistant.handle("remember I prefer short emails").ok
    assert app.assistant.handle("draft email to jane@example.com | Subject: Friday | Is Friday still on?").ok
    yield app, qwen, mini
    app.close()


def test_qwen_crash_during_a_request_changes_nothing_and_recovers(crash_app, desktop):
    app, qwen, _mini = crash_app
    before = approval_rows(app)
    result = app.assistant.handle("what is waiting in my queue right now")
    assert not result.ok and "crashed" in result.message
    assert approval_rows(app) == before and desktop.prompts == [] and desktop.spawned == []
    qwen._overrides = {"fake": {"responses": ['{"action": "show_queue", "confidence": 0.9}']}}
    result = app.assistant.handle("what is waiting in my queue right now")
    assert result.ok and "Pending approval requests (1)" in result.message
    assert approval_rows(app) == before


def test_qwen_worker_killed_mid_generation(crash_app, desktop):
    """An external kill (Task Manager, out-of-memory) while the model is generating."""
    import os
    import signal

    app, qwen, _mini = crash_app
    qwen._overrides = {"fake": {"delay": 30}}
    before = approval_rows(app)

    def kill():
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            status = qwen.status()
            if status.pid and status.state == "busy":
                os.kill(status.pid, signal.SIGTERM)
                return
            time.sleep(0.05)
    threading.Thread(target=kill, daemon=True).start()
    started = time.monotonic()
    result = app.assistant.handle("what is waiting in my queue right now")
    assert time.monotonic() - started < 15 and not result.ok and "crashed" in result.message
    assert approval_rows(app) == before and desktop.prompts == []


def test_minilm_crash_during_retrieval_falls_back_to_keywords(crash_app):
    app, _qwen, mini = crash_app
    result = app.assistant.handle("memory short emails")
    assert result.ok and "keyword search" in result.message and "I prefer short emails" in result.message
    assert "crashed" in mini.status().last_error
    mini._overrides = {"fake": {}}
    result = app.assistant.handle("memory short emails")
    assert result.ok and "semantic search" in result.message
