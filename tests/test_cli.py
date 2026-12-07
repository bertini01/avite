"""Run the real entry point in a subprocess (no app/website commands are sent)."""

import ast
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def avite(data_dir, *args, stdin=""):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, str(ROOT / "app.py"), "--data-dir", str(data_dir), *args],
        input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=60, env=env, cwd=ROOT,
    )


def test_one_shot_commands_and_persistence(tmp_path):
    r = avite(tmp_path, "-c", "remember I prefer concise email drafts", "-c", "memory")
    assert r.returncode == 0, r.stderr
    assert "Remembered (#1)" in r.stdout and "I prefer concise email drafts" in r.stdout
    r = avite(tmp_path, "-c", "memory")  # new process, same data
    assert "I prefer concise email drafts" in r.stdout
    assert (tmp_path / "avite.db").is_file() and (tmp_path / "logs" / "avite.log").is_file()


def test_memory_question_answers_from_confirmed_persisted_records(tmp_path):
    saved = avite(tmp_path, "-c", "remember I prefer concise email drafts")
    assert saved.returncode == 0, saved.stderr

    answer = avite(tmp_path, "-c", "what do I prefer for emails?")

    assert answer.returncode == 0, answer.stderr
    assert "#1" in answer.stdout and "I prefer concise email drafts" in answer.stdout
    assert "you said" in answer.stdout


def test_failed_command_sets_exit_code(tmp_path):
    r = avite(tmp_path, "-c", "send email 1")
    assert r.returncode == 1 and "Blocked" in r.stdout


def test_invalid_permissions_fail_startup_with_a_clear_error(tmp_path):
    (tmp_path / "permissions.json").write_text(
        '{"apps": {"editor": "relative.exe"}}', encoding="utf-8",
    )
    result = avite(tmp_path, "-c", "help")
    assert result.returncode == 2
    assert "Avite could not load its permissions" in result.stderr
    assert "absolute .exe path" in result.stderr
    assert "Traceback" not in result.stderr
    assert not (tmp_path / "avite.db").exists()


def test_interactive_session_with_approval(tmp_path):
    script = "\n".join([
        "help",
        "draft email to example@gmail.com | Subject: Follow-up | Hello…",  # non-ASCII content
        "queue",
        "approve 1",
        "no",       # declined
        "approve 1",
        "yes",      # explicit approval
        "queue all",
        "exit",
    ]) + "\n"
    r = avite(tmp_path, stdin=script)
    assert r.returncode == 0, r.stderr
    assert "Not approved. Request #1 is still pending." in r.stdout
    assert "Approved request #1" in r.stdout
    assert "status=approved" in r.stdout
    assert "Hello…" in r.stdout
    assert "Traceback" not in r.stdout + r.stderr


def test_eof_at_confirmation_does_not_approve(tmp_path):
    r = avite(tmp_path, stdin="draft email to a@example.com | Subject: S | B\napprove 1\n")
    assert r.returncode == 0, r.stderr
    assert "still pending" in r.stdout


def test_version(tmp_path):
    r = avite(tmp_path, "--version")
    assert r.returncode == 0 and "Avite 0.1.0" in r.stdout


# -- static guarantee: network-capable code stays in allowlisted modules --------
NETWORK_MODULES = {
    "socket", "ssl", "http", "urllib.request", "urllib.robotparser", "urllib.error", "asyncio", "selectors",
    "smtplib", "imaplib", "poplib", "ftplib", "telnetlib", "xmlrpc", "requests", "httpx", "aiohttp", "urllib3",
    "websocket", "websockets", "truststore", "certifi",
}
# Network access is restricted to the public-source fetcher, provider HTTP adapters,
# and the browser bridge whose listener is bound only to loopback.
NETWORK_ALLOWED = {
    "avite/hands/research/fetch.py",
    "avite/hands/productivity/integrations.py",
    "avite/hands/browser/session_bridge.py",
}


def _imported_names(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module
            for alias in node.names:  # "from urllib import request" -> urllib.request
                yield f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "import_module" and node.args \
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            yield node.args[0].value  # importlib.import_module("socket")


def _is_network(name: str) -> bool:
    return any(name == m or name.startswith(m + ".") for m in NETWORK_MODULES)


def test_network_access_is_confined_to_allowlisted_modules():
    offenders, allowed_seen = [], set()
    for path in (ROOT / "avite").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        names = [n for n in _imported_names(ast.parse(path.read_text(encoding="utf-8"))) if _is_network(n)]
        if not names:
            continue
        if rel in NETWORK_ALLOWED:
            allowed_seen.add(rel)
        else:
            offenders.append(f"{rel}: {sorted(set(names))}")
    assert offenders == []
    assert allowed_seen == NETWORK_ALLOWED


def test_isolation_check_catches_indirect_forms(tmp_path):
    """The static check itself must catch from-imports, submodules and import_module."""
    code = "from urllib import request\nimport http.client\nimport importlib\nimportlib.import_module('socket')\n"
    names = [n for n in _imported_names(ast.parse(code)) if _is_network(n)]
    assert {"urllib.request", "http.client", "socket"} <= set(names)
    assert not _is_network("urllib.parse") and not _is_network("httpsomething")
