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


def test_failed_command_sets_exit_code(tmp_path):
    r = avite(tmp_path, "-c", "send email 1")
    assert r.returncode == 1 and "Blocked" in r.stdout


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


# -- static guarantee: Phase 1 contains no network-capable code ------------------
FORBIDDEN_MODULES = {
    "smtplib", "imaplib", "poplib", "ftplib", "telnetlib", "socket", "ssl", "http", "urllib.request",
    "requests", "httpx", "aiohttp", "urllib3",
}


def test_no_network_modules_imported():
    offenders = []
    for path in (ROOT / "avite").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if name in FORBIDDEN_MODULES or name.split(".")[0] in {"smtplib", "imaplib", "socket", "requests", "httpx"}:
                    offenders.append(f"{path.relative_to(ROOT)}: {name}")
    assert offenders == []
