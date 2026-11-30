"""Windows setup for Avite. Standard library only: it first runs under the system Python.

    setup.cmd                          double-click; asks before any download
    py -3.12 -m install.installer [--models ask|check|skip|download] [--no-shortcuts] [--start-menu DIR]

Stage 1 (system Python): check the Python version, create or reuse .venv, install the pinned wheels
from requirements.txt (wheels only, never compiled), check the imports.
Stage 2 (re-run automatically inside .venv): data folder, model files (size + SHA-256 against the model
registry), download ONLY after the user types "yes" (or passes --models download), Start Menu shortcuts
in the user's own profile (no administrator rights), smoke test of the CLI and of Tk.

Never: administrator rights, deleting or overwriting user data, deleting a model file (an invalid one is
kept as a backup), silent downloads, changing the default model or the memory guard.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
SUPPORTED = ((3, 12), (3, 13))  # numpy 2.5.5 has no Windows wheel for 3.11; verified on 3.12
REQUIRED_MODELS = ("qwen2.5-1.5b", "minilm-l6")
# Official files on Hugging Face (free, no account or key). Size and SHA-256 come from the model
# registry and are checked before a downloaded file is accepted.
DOWNLOADS = {
    "qwen2.5-1.5b": "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/"
                    "qwen2.5-1.5b-instruct-q4_k_m.gguf",
    "minilm-l6": "https://huggingface.co/second-state/All-MiniLM-L6-v2-Embedding-GGUF/resolve/main/"
                 "all-MiniLM-L6-v2-ggml-model-f16.gguf",
}
USER_AGENT = "Avite-setup/1.0"
MIB = 2**20

Run = Callable[[list[str]], int]
Out = Callable[[str], None]


class SetupError(Exception):
    """A step failed; ``recovery`` tells the user what to do."""

    def __init__(self, message: str, recovery: str) -> None:
        super().__init__(message)
        self.recovery = recovery


# -- stage 1 ------------------------------------------------------------------------------------------
def python_problems(version=None, bits: int | None = None, platform: str | None = None) -> list[str]:
    version = tuple((version or sys.version_info)[:2])
    bits = bits or struct.calcsize("P") * 8
    platform = platform or sys.platform
    problems = []
    if platform != "win32":
        problems.append(f"this setup is for Windows (found {platform})")
    if version not in SUPPORTED:
        problems.append(f"Python {version[0]}.{version[1]} found; Avite needs Python 3.12 (recommended) or 3.13")
    if bits != 64:
        problems.append(f"{bits}-bit Python found; Avite needs 64-bit Python")
    return problems


def venv_python(root: Path, windowed: bool = False) -> Path:
    return root / ".venv" / "Scripts" / ("pythonw.exe" if windowed else "python.exe")


def run_process(cmd: list[str]) -> int:
    return subprocess.call(cmd, cwd=ROOT)  # "-m install.installer" resolves from the Avite folder


def venv_works(py: Path) -> bool:
    """False when the environment's Python cannot start, e.g. after the Python it was made from was
    uninstalled, upgraded to another folder or moved ("No Python at ...")."""
    try:
        return subprocess.run([str(py), "-c", "import sys"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def ensure_venv(root: Path, out: Out, create=None, works: Callable[[Path], bool] = venv_works) -> Path:
    py = venv_python(root)
    rebuild = False
    if py.exists():
        if works(py):
            out(f"Using the existing environment: {py.parent.parent}")
            return py
        # .venv holds only installed packages (user data lives in data\), so it is safe to rebuild.
        out(f"The existing environment {py.parent.parent} no longer works (its Python was probably reinstalled "
            "or moved). Rebuilding it; it holds only installed packages, none of your data …")
        rebuild = True
    else:
        out(f"Creating an isolated Python environment in {root / '.venv'} …")
    try:
        if create is None:
            import venv
            venv.EnvBuilder(with_pip=True, clear=rebuild).create(root / ".venv")
        else:
            create(root / ".venv")
    except Exception as exc:
        raise SetupError(f"Could not create the environment: {exc}",
                         "Close Avite if it is running, check that the folder is writable and there is at least "
                         "300 MB of free disk space, then run setup.cmd again.") from exc
    if not py.exists():
        raise SetupError("The environment was created without a Python executable.",
                         "Delete the .venv folder inside the Avite folder (it holds only installed packages, "
                         "none of your data) and run setup.cmd again.")
    return py


def install_requirements(py: Path, root: Path, out: Out, run: Run = run_process) -> None:
    out("Installing the pinned packages (about 140 MB; wheels only, nothing is compiled) …")
    # --timeout 60: pip's 15 s default read timeout failed a real install on a slow connection (R3).
    code = run([str(py), "-m", "pip", "install", "--disable-pip-version-check", "--only-binary=:all:",
                "--timeout", "60", "-r", str(root / "requirements.txt")])
    if code != 0:
        raise SetupError(f"Installing packages failed (pip exit code {code}).",
                         "Check the internet connection (and proxy, if any) and free disk space (about 300 MB), "
                         "then run setup.cmd again. If it keeps failing, delete the .venv folder inside the Avite "
                         "folder (only installed packages, none of your data) and run setup.cmd again.")
    if run([str(py), "-c", "import llama_cpp, pydantic, truststore, tkinter"]) != 0:
        raise SetupError("The packages installed, but they cannot be imported.",
                         "Delete the .venv folder inside the Avite folder and run setup.cmd again. If tkinter is "
                         "missing, reinstall Python from python.org with 'tcl/tk and IDLE' selected.")


# -- stage 2: models ------------------------------------------------------------------------------------
@dataclass
class ModelCheck:
    key: str
    path: Path
    size: int
    status: str  # ok | missing | wrong_size | bad_checksum
    detail: str = ""


def sha256_file(path: Path, chunk: int = 4 * MIB) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def check_model(spec, models_dir: Path) -> ModelCheck:
    path = models_dir / spec.filename
    if not path.is_file():
        return ModelCheck(spec.key, path, spec.size_bytes, "missing", "not found")
    size = path.stat().st_size
    if size != spec.size_bytes:
        return ModelCheck(spec.key, path, spec.size_bytes, "wrong_size",
                          f"{size:,} bytes, expected {spec.size_bytes:,} (incomplete or a different file)")
    if sha256_file(path) != spec.sha256:
        return ModelCheck(spec.key, path, spec.size_bytes, "bad_checksum", "SHA-256 does not match the registry")
    return ModelCheck(spec.key, path, spec.size_bytes, "ok", "size and SHA-256 verified")


def ask_consent(todo: list[ModelCheck], read: Callable[[str], str], out: Out) -> bool:
    total = sum(c.size for c in todo)
    out(f"\n{len(todo)} model file(s) need to be downloaded from huggingface.co (free, no account), "
        f"{total / MIB:,.0f} MB in total:")
    for c in todo:
        out(f"  {c.key}: {c.size / MIB:,.0f} MB -> {c.path}  ({c.detail})")
    out("Each file is checked against its known SHA-256 before it is used. Nothing is downloaded unless you "
        "type 'yes'.")
    try:
        return read("Download now? Type 'yes' to download, anything else to skip: ").strip().lower() == "yes"
    except EOFError:
        return False


def download_model(spec, url: str, dest: Path, out: Out, opener=None, retries: int = 3) -> None:
    """Download to ``dest.part`` (resuming if possible), verify size and SHA-256, then put it in place.
    An existing invalid file at ``dest`` is kept as a backup, never deleted."""
    opener = opener or _default_opener()
    part = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, retries + 1):
        have = part.stat().st_size if part.exists() else 0
        if have > spec.size_bytes:
            part.unlink()
            have = 0
        headers = {"User-Agent": USER_AGENT}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with opener(urllib.request.Request(url, headers=headers), timeout=60) as resp:
                status = getattr(resp, "status", 200)
                mode = "ab" if (have and status == 206) else "wb"
                done = have if mode == "ab" else 0
                last = time.monotonic()
                with part.open(mode) as f:
                    while True:
                        block = resp.read(MIB)
                        if not block:
                            break
                        f.write(block)
                        done += len(block)
                        if time.monotonic() - last >= 2:
                            last = time.monotonic()
                            out(f"  {spec.key}: {done / MIB:,.0f} / {spec.size_bytes / MIB:,.0f} MB")
            break
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            if attempt == retries:
                raise SetupError(f"Downloading {spec.key} failed: {exc}",
                                 "Check the internet connection and run setup.cmd again; the download resumes "
                                 "where it stopped.") from exc
            out(f"  {spec.key}: connection problem ({exc}); retrying ({attempt}/{retries - 1}) …")
            time.sleep(2 * attempt)
    size = part.stat().st_size
    if size != spec.size_bytes or sha256_file(part) != spec.sha256:
        part.unlink()
        raise SetupError(f"The downloaded {spec.key} file failed verification ({size:,} bytes); it was discarded.",
                         "Run setup.cmd again. If it fails again, the source may have changed: download the file "
                         f"manually from {spec.source} and place it at {dest}.")
    if dest.exists():
        backup = dest.with_name(f"{dest.name}.invalid-{datetime.now():%Y%m%d-%H%M%S}")
        dest.rename(backup)
        out(f"  The previous invalid file was kept as {backup.name} (delete it yourself when you no longer need it).")
    os.replace(part, dest)
    out(f"  {spec.key}: downloaded and verified (SHA-256 {spec.sha256[:12]}…).")


def _default_opener():
    try:
        import truststore  # installed in .venv: HTTPS verified through the Windows certificate store
        truststore.inject_into_ssl()
    except ImportError:
        pass
    return urllib.request.urlopen


def handle_models(models_dir: Path, mode: str, read: Callable[[str], str], out: Out, opener=None,
                  specs=None) -> list[ModelCheck]:
    from avite.intelligence.model_registry import get_model

    specs = specs or [get_model(k) for k in REQUIRED_MODELS]
    out(f"\nChecking model files in {models_dir} …")
    checks = [check_model(s, models_dir) for s in specs]
    for c in checks:
        out(f"  {c.key}: {c.status} ({c.detail})")
    todo = [c for c in checks if c.status != "ok"]
    if not todo or mode in ("check", "skip"):
        return checks
    if mode == "download" or ask_consent(todo, read, out):
        by_key = {s.key: s for s in specs}
        for c in todo:
            download_model(by_key[c.key], DOWNLOADS[c.key], c.path, out, opener=opener)
        return [check_model(s, models_dir) for s in specs]
    out("Skipped. Avite works without the models (exact commands); plain-language requests and semantic search "
        "need them. Run setup.cmd again at any time to download them.")
    return checks


# -- stage 2: shortcuts and smoke test ------------------------------------------------------------------
def default_start_menu() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Avite"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def create_shortcut(lnk: Path, target: Path, arguments: str, workdir: Path, description: str,
                    run: Run = run_process) -> None:
    lnk.parent.mkdir(parents=True, exist_ok=True)
    script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({_ps_quote(str(lnk))}); "
              f"$s.TargetPath = {_ps_quote(str(target))}; $s.Arguments = {_ps_quote(arguments)}; "
              f"$s.WorkingDirectory = {_ps_quote(str(workdir))}; $s.Description = {_ps_quote(description)}; "
              f"$s.IconLocation = {_ps_quote(str(target) + ',0')}; $s.Save()")
    if run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script]) != 0 or not lnk.exists():
        raise SetupError(f"Could not create the shortcut {lnk}.",
                         f"Start Avite directly instead: double-click start-avite.cmd in {workdir}.")


def create_shortcuts(root: Path, folder: Path, out: Out, run: Run = run_process) -> list[Path]:
    app = root / "app.py"
    made = []
    for name, exe, args, desc in (
            ("Avite.lnk", venv_python(root, windowed=True), f'"{app}" --gui --ai',
             "Avite desktop assistant (local, nothing is sent without your approval)"),
            ("Avite (command line).lnk", venv_python(root), f'"{app}" --ai', "Avite command line")):
        create_shortcut(folder / name, exe, args, root, desc, run=run)
        made.append(folder / name)
    out(f"Start Menu shortcuts: {folder}")
    return made


def smoke_test(py: Path, root: Path, run: Run = run_process) -> None:
    app = str(root / "app.py")
    for cmd, what in (([str(py), app, "--version"], "the command line"),
                      ([str(py), "-c", "import tkinter; tkinter.Tcl()"], "the desktop window (Tk)")):
        if run(cmd) != 0:
            raise SetupError(f"The final check of {what} failed.",
                             "Delete the .venv folder inside the Avite folder and run setup.cmd again.")


# -- main -------------------------------------------------------------------------------------------------
def stage1(args, root: Path, out: Out, run: Run = run_process) -> int:
    problems = python_problems()
    if problems:
        out("Avite cannot be set up with this Python: " + "; ".join(problems) + ".")
        out("Install 64-bit Python 3.12 for free from https://www.python.org/downloads/ (or run: winget install "
            "Python.Python.3.12), then run setup.cmd again.")
        return 2
    py = ensure_venv(root, out)
    install_requirements(py, root, out, run)
    return run([str(py), "-m", "install.installer", "--stage2", *args.passthrough])


def stage2(args, root: Path, out: Out, read=input, run: Run = run_process) -> int:
    from avite.config import Settings

    settings = Settings.load()
    settings.models_dir.mkdir(parents=True, exist_ok=True)  # creates folders only; existing files are never touched
    checks = handle_models(settings.models_dir, args.models, read, out)
    if not args.no_shortcuts:
        create_shortcuts(root, Path(args.start_menu) if args.start_menu else default_start_menu(), out, run)
    smoke_test(venv_python(root), root, run)
    ready = all(c.status == "ok" for c in checks)
    out("\nAvite is installed.")
    out("  Start it: Start Menu > Avite > Avite   (or: .venv\\Scripts\\pythonw.exe app.py --gui --ai)")
    out("  Command line: Start Menu > Avite > Avite (command line)")
    out(f"  Your data stays in {settings.data_dir} (nothing there was changed or overwritten).")
    if not ready:
        out(f"  Model files are missing or invalid ({settings.models_dir}). Exact commands work now; plain-language "
            "requests will say the model is missing until you run setup.cmd again and agree to download them, or "
            "copy the files into that folder yourself.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="install.installer", description="Set up Avite on Windows.")
    ap.add_argument("--models", choices=("ask", "check", "skip", "download"), default="ask",
                    help="ask (default): download only after you type 'yes'; check/skip: never download; "
                         "download: you consent on the command line")
    ap.add_argument("--no-shortcuts", action="store_true")
    ap.add_argument("--start-menu", help="Start Menu folder for the shortcuts (default: your own profile)")
    ap.add_argument("--log", default=str(ROOT / "setup.log"), help=argparse.SUPPRESS)
    ap.add_argument("--stage2", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    args.passthrough = [a for a in (argv if argv is not None else sys.argv[1:]) if a != "--stage2"]
    log = Path(args.log).open("a", encoding="utf-8")

    def out(text: str) -> None:
        print(text, flush=True)
        log.write(text + "\n")
        log.flush()

    out(f"--- Avite setup {datetime.now():%Y-%m-%d %H:%M:%S} ({'stage 2' if args.stage2 else 'stage 1'}, "
        f"Python {sys.version.split()[0]})")
    try:
        return stage2(args, ROOT, out) if args.stage2 else stage1(args, ROOT, out)
    except SetupError as exc:
        out(f"\nSETUP STOPPED: {exc}\nWhat to do: {exc.recovery}\n(Details are in {args.log}.)")
        return 1
    except KeyboardInterrupt:
        out("\nSetup was interrupted. Nothing was deleted; run setup.cmd again to continue.")
        return 1
    finally:
        log.close()


if __name__ == "__main__":
    sys.exit(main())
