"""R2 setup: Python check, pinned requirements, model validation and consent-gated download,
shortcuts, failure recovery, and that user data is never touched."""

from __future__ import annotations

import hashlib
import http.server
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import pytest

from install import installer
from install.installer import SetupError, check_model, handle_models, python_problems

ROOT = Path(__file__).resolve().parent.parent
CONTENT = b"GGUF" + bytes(range(256)) * 400  # a small stand-in for a model file


@dataclass
class Spec:
    key: str = "tiny"
    filename: str = "tiny.gguf"
    size_bytes: int = len(CONTENT)
    sha256: str = hashlib.sha256(CONTENT).hexdigest()
    source: str = "https://example.org/tiny"


class Server:
    """Local HTTP server with Range support that counts requests."""

    def __init__(self, body: bytes) -> None:
        self.body, self.requests, self.ranges = body, 0, []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.requests += 1
                rng = self.headers.get("Range")
                start = int(rng.split("=")[1].split("-")[0]) if rng else 0
                outer.ranges.append(rng)
                data = outer.body[start:]
                self.send_response(206 if rng else 200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/tiny.gguf"

    def close(self):
        self.httpd.shutdown()


@pytest.fixture
def server(monkeypatch):
    servers = []

    def make(body=CONTENT):
        s = Server(body)
        servers.append(s)
        monkeypatch.setitem(installer.DOWNLOADS, "tiny", s.url)
        return s
    yield make
    for s in servers:
        s.close()


def lines():
    out = []
    return out, out.append


# -- Python and pins -----------------------------------------------------------------------------------
def test_python_version_check():
    assert python_problems((3, 12), 64, "win32") == [] and python_problems((3, 13), 64, "win32") == []
    assert "3.11 found" in python_problems((3, 11), 64, "win32")[0]
    assert python_problems((3, 14), 64, "win32") and python_problems((3, 12), 32, "win32")
    assert "for Windows" in python_problems((3, 12), 64, "linux")[0]


def test_requirements_are_fully_pinned_and_binary_hash_checked():
    reqs = [l.strip() for l in (ROOT / "requirements.txt").read_text().splitlines() if l.strip() and not l.startswith("#")]
    assert reqs and all("==" in r or ("@ https://" in r and "#sha256=" in r) for r in reqs)
    llama = next(r for r in reqs if r.startswith("llama_cpp_python"))
    assert "0.3.38" in llama and "#sha256=8c6a06b7128cd9dff06e9c3d918e6a7a7f95b39554a1bec12e84537df9a4bdf4" in llama


def test_installer_imports_only_the_standard_library():
    """Stage 1 runs under a bare system Python: no third-party import at module level."""
    code = ("import sys, install.installer, avite.intelligence.model_registry; "
            "bad = [m for m in ('pydantic', 'llama_cpp', 'truststore', 'numpy') if m in sys.modules]; "
            "sys.exit(1 if bad else 0)")
    assert subprocess.call([sys.executable, "-c", code], cwd=ROOT) == 0


def test_the_assistant_never_imports_the_setup_tool():
    """The setup tool downloads files; it lives outside the avite package so the assistant's runtime keeps a
    statically allowlisted network surface (tests/test_cli.py), and nothing in the runtime may import it."""
    import ast

    for path in (ROOT / "avite").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        names += [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module]
        assert not any(n == "install" or n.startswith("install.") for n in names), path
    assert not (ROOT / "avite" / "installer.py").exists()


def test_download_sources_match_the_registry_filenames():
    from avite.intelligence.model_registry import get_model
    assert set(installer.DOWNLOADS) == set(installer.REQUIRED_MODELS)
    assert installer.REQUIRED_MODELS[0] == "qwen2.5-1.5b"  # the default model is unchanged
    assert get_model("qwen2.5-1.5b").filename in installer.DOWNLOADS["qwen2.5-1.5b"]


# -- model validation ----------------------------------------------------------------------------------
def test_model_check_statuses(tmp_path):
    spec = Spec()
    assert check_model(spec, tmp_path).status == "missing"
    (tmp_path / spec.filename).write_bytes(CONTENT[:-10])
    assert check_model(spec, tmp_path).status == "wrong_size"
    (tmp_path / spec.filename).write_bytes(b"X" + CONTENT[1:])
    assert check_model(spec, tmp_path).status == "bad_checksum"
    (tmp_path / spec.filename).write_bytes(CONTENT)
    assert check_model(spec, tmp_path).status == "ok"


@pytest.mark.parametrize("answer", ["no", "", "y", "YES please"])
def test_no_download_without_an_explicit_yes(tmp_path, server, answer):
    s = server()
    out, write = lines()
    checks = handle_models(tmp_path, "ask", lambda _p: answer, write, specs=[Spec()])
    assert s.requests == 0 and checks[0].status == "missing" and not any(tmp_path.iterdir())
    assert any("Nothing is downloaded unless you type 'yes'" in l for l in out)


def test_check_and_skip_modes_never_download(tmp_path, server):
    s = server()
    for mode in ("check", "skip"):
        handle_models(tmp_path, mode, lambda _p: "yes", lambda _l: None, specs=[Spec()])
    assert s.requests == 0


def test_end_of_input_declines(tmp_path, server):
    s = server()

    def eof(_p):
        raise EOFError
    handle_models(tmp_path, "ask", eof, lambda _l: None, specs=[Spec()])
    assert s.requests == 0


def test_download_after_yes_is_verified_and_placed(tmp_path, server):
    s = server()
    out, write = lines()
    checks = handle_models(tmp_path, "ask", lambda _p: "yes", write, specs=[Spec()])
    assert checks[0].status == "ok" and (tmp_path / "tiny.gguf").read_bytes() == CONTENT
    assert not (tmp_path / "tiny.gguf.part").exists() and s.requests == 1


def test_corrupted_download_is_discarded_and_never_used(tmp_path, server):
    server(b"X" + CONTENT[1:])  # same size, wrong content
    with pytest.raises(SetupError) as err:
        handle_models(tmp_path, "download", lambda _p: "", lambda _l: None, specs=[Spec()])
    assert "failed verification" in str(err.value) and "manually" in err.value.recovery
    assert not any(tmp_path.iterdir())  # neither a .part nor a model file is left


def test_invalid_existing_file_is_kept_as_backup_never_deleted(tmp_path, server):
    server()
    (tmp_path / "tiny.gguf").write_bytes(b"old and broken")
    handle_models(tmp_path, "download", lambda _p: "", lambda _l: None, specs=[Spec()])
    backups = list(tmp_path.glob("tiny.gguf.invalid-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == b"old and broken"
    assert (tmp_path / "tiny.gguf").read_bytes() == CONTENT


def test_interrupted_download_resumes(tmp_path, server):
    s = server()
    (tmp_path / "tiny.gguf.part").write_bytes(CONTENT[:5000])
    handle_models(tmp_path, "download", lambda _p: "", lambda _l: None, specs=[Spec()])
    assert s.ranges == ["bytes=5000-"] and (tmp_path / "tiny.gguf").read_bytes() == CONTENT


def test_unreachable_source_gives_recovery_advice(tmp_path, monkeypatch):
    monkeypatch.setitem(installer.DOWNLOADS, "tiny", "http://127.0.0.1:9/tiny.gguf")  # nothing listens there
    monkeypatch.setattr(installer.time, "sleep", lambda _s: None)
    with pytest.raises(SetupError) as err:
        handle_models(tmp_path, "download", lambda _p: "", lambda _l: None, specs=[Spec()])
    assert "resumes" in err.value.recovery


# -- shortcuts -------------------------------------------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcuts")
def test_start_menu_shortcuts_launch_the_window_without_a_console(tmp_path):
    made = installer.create_shortcuts(ROOT, tmp_path / "Avite", lambda _l: None)
    assert [p.name for p in made] == ["Avite.lnk", "Avite (command line).lnk"]
    script = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{}'); "
              "Write-Output $s.TargetPath; Write-Output $s.Arguments; Write-Output $s.WorkingDirectory")
    target, arguments, workdir = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script.format(made[0])], capture_output=True, text=True,
        timeout=60).stdout.strip().splitlines()
    assert target.lower().endswith(r".venv\scripts\pythonw.exe")  # pythonw: no console window
    assert arguments == f'"{ROOT / "app.py"}" --gui --ai' and Path(workdir) == ROOT


def test_shortcut_failure_points_to_the_direct_launcher(tmp_path):
    with pytest.raises(SetupError) as err:
        installer.create_shortcut(tmp_path / "x.lnk", Path("python.exe"), "", tmp_path, "", run=lambda _c: 1)
    assert "start-avite.cmd" in err.value.recovery


# -- failure recovery and user data ----------------------------------------------------------------------
def test_package_install_failure_explains_recovery(tmp_path):
    with pytest.raises(SetupError) as err:
        installer.install_requirements(tmp_path / "python.exe", ROOT, lambda _l: None, run=lambda _c: 1)
    assert "internet connection" in err.value.recovery and "none of your data" in err.value.recovery


def test_venv_creation_failure_explains_recovery(tmp_path):
    def boom(_path):
        raise PermissionError("read-only folder")
    with pytest.raises(SetupError) as err:
        installer.ensure_venv(tmp_path, lambda _l: None, create=boom)
    assert "writable" in err.value.recovery


def test_existing_venv_is_reused_not_recreated(tmp_path):
    py = installer.venv_python(tmp_path)
    py.parent.mkdir(parents=True)
    py.write_bytes(b"")
    out, write = lines()
    assert installer.ensure_venv(tmp_path, write, create=lambda _p: pytest.fail("must not recreate"),
                                 works=lambda _p: True) == py


def test_broken_venv_is_rebuilt_and_user_data_untouched(tmp_path):
    """R3: a .venv whose Python was uninstalled or moved ('No Python at ...') used to fail setup with advice
    about the internet connection. Setup now rebuilds it; .venv holds only installed packages."""
    py = installer.venv_python(tmp_path)
    py.parent.mkdir(parents=True)
    py.write_bytes(b"")
    db = tmp_path / "data" / "avite.db"
    db.parent.mkdir()
    db.write_bytes(b"precious")
    rebuilt = []
    out, write = lines()
    assert installer.ensure_venv(tmp_path, write, create=rebuilt.append, works=lambda _p: False) == py
    assert rebuilt == [tmp_path / ".venv"] and "no longer works" in "\n".join(out)
    assert db.read_bytes() == b"precious"


def test_venv_works_detects_a_python_that_cannot_start(tmp_path):
    assert installer.venv_works(Path(sys.executable))
    assert not installer.venv_works(tmp_path / "missing" / "python.exe")


def test_pip_uses_a_longer_network_timeout(tmp_path):
    seen = []
    installer.install_requirements(tmp_path / "python.exe", ROOT, lambda _l: None,
                                   run=lambda cmd: seen.append(cmd) or 0)
    pip = seen[0]
    assert pip[pip.index("--timeout") + 1] == "60" and "--only-binary=:all:" in pip


def test_stage2_never_touches_existing_user_data(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    db = data / "avite.db"
    db.write_bytes(b"precious personal data")
    before = {p: p.read_bytes() for p in data.rglob("*") if p.is_file()}
    monkeypatch.setenv("AVITE_DATA_DIR", str(data))
    args = installer.main.__globals__["argparse"].Namespace(models="check", no_shortcuts=True, start_menu=None)
    out, write = lines()
    assert installer.stage2(args, ROOT, write, read=lambda _p: "yes", run=lambda _c: 0) == 0
    assert {p: p.read_bytes() for p in data.rglob("*") if p.is_file()} == before
    assert any("nothing there was changed" in l for l in out)
    assert (data / "models").is_dir()  # a visible place for model files; only a folder was created


def test_main_reports_failure_with_recovery_and_exit_code(tmp_path, monkeypatch):
    def fail(*_a, **_k):
        raise SetupError("pip failed", "do this")
    monkeypatch.setattr(installer, "stage1", fail)
    log = tmp_path / "setup.log"
    assert installer.main(["--log", str(log)]) == 1
    text = log.read_text(encoding="utf-8")
    assert "SETUP STOPPED: pip failed" in text and "What to do: do this" in text


def test_missing_model_message_points_to_setup(tmp_path):
    from avite.intelligence.model_manager import ModelError, ModelManager
    from avite.intelligence.model_registry import MODELS

    m = ModelManager(MODELS["qwen2.5-1.5b"], tmp_path, backend="avite.intelligence.backends:FakeBackend",
                     memory_check=False)
    with pytest.raises(ModelError, match="Run setup.cmd"):
        m.generate([{"role": "user", "content": "hi"}])
    m.close()


def test_setup_cmd_checks_python_and_never_needs_admin():
    text = (ROOT / "setup.cmd").read_text()
    assert "py -3.12" in text and "py -3.13" in text and "winget install Python.Python.3.12" in text
    assert "-m install.installer" in text and "runas" not in text.lower()
