"""Interactive command-line interface."""

from __future__ import annotations

import argparse
import dataclasses
import logging
import sqlite3
import sys
import time
from typing import Callable, Sequence

from avite import __version__
from avite.config import Settings
from avite.core.commands import CommandResult
from avite.core.lifecycle import Avite, build_app
from avite.errors import AviteError
from avite.logging_setup import configure_logging
from avite.memory.backups import BackupService
from avite.memory.database import Database
from avite.security.audit import AuditLog

log = logging.getLogger(__name__)

PROMPT = "avite> "
DEFAULT_MODEL = "qwen2.5-1.5b"


def make_confirm(read: Callable[[str], str] = input, write: Callable[[str], None] = print) -> Callable[[str], bool]:
    """Confirmation prompt. Only the full word 'yes' approves; EOF or anything else declines."""

    def confirm(prompt: str) -> bool:
        write(prompt)
        try:
            answer = read("Type 'yes' to confirm, anything else to cancel: ")
        except (EOFError, KeyboardInterrupt):
            write("")
            return False
        return answer.strip().lower() == "yes"

    return confirm


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="avite", description="Avite: local-first personal assistant.")
    parser.add_argument("--data-dir", help="Directory for the database and logs (default: AVITE_DATA_DIR or ./data).")
    parser.add_argument(
        "-c", "--command", action="append", default=[],
        help="Run a command and exit (repeatable). Without it, Avite starts interactively.",
    )
    parser.add_argument("--ai", action="store_true",
                        help=f"Enable natural-language requests with the local model (default: {DEFAULT_MODEL}).")
    parser.add_argument("--model", help="Local model to use (implies --ai). See 'avite.intelligence.model_registry'.")
    parser.add_argument("--gui", action="store_true",
                        help="Open the desktop window instead of the command line (use pythonw for no console).")
    parser.add_argument("--restore-backup", metavar="ID",
                        help="Safely restore a listed database backup before starting Avite.")
    parser.add_argument("--version", action="version", version=f"Avite {__version__}")
    args = parser.parse_args(argv)
    if args.gui and args.command:
        parser.error("--gui cannot be combined with -c")
    if args.restore_backup and (args.gui or args.command):
        parser.error("--restore-backup cannot be combined with --gui or -c")
    return args


def handle(app: Avite, text: str) -> CommandResult:
    try:
        return app.assistant.handle(text)
    except KeyboardInterrupt:  # e.g. Ctrl+C while the model loads or thinks
        return CommandResult(False, "Cancelled.")


def run_commands(app: Avite, commands: Sequence[str]) -> int:
    status = 0
    for text in commands:
        result = handle(app, text)
        if result.message:
            print(result.message)
        if not result.ok:
            status = 1
        if result.should_exit:
            break
    return status


def repl(app: Avite, read: Callable[[str], str] = input) -> int:
    print(f"Avite {__version__}. Type 'help' for commands, 'exit' to quit.")
    while True:
        try:
            text = read(PROMPT)
        except EOFError:
            print()
            return 0
        except KeyboardInterrupt:
            print("\nGoodbye.")
            return 0
        if text.strip() and app.assistant.will_use_model(text):
            print("(thinking...)", flush=True)
        result = handle(app, text)
        if result.message:
            print(result.message)
        if result.should_exit:
            return 0


def missing_package_warning(name: str | None) -> str:
    return (f"Local AI is unavailable (missing package '{name}'). Run setup.cmd in the Avite folder to repair the "
            "installation. Running without natural-language requests; exact commands work.")


def _own_console(count: int | None = None, in_venv: bool | None = None) -> bool:
    """True when this process has a console window of its own (e.g. started from the Start Menu shortcut),
    which closes as soon as Avite exits. A venv's python.exe is a launcher that stays attached as our parent."""
    if count is None:
        if sys.platform != "win32":
            return False
        try:
            import ctypes

            count = ctypes.windll.kernel32.GetConsoleProcessList((ctypes.c_uint * 8)(), 8)
        except Exception:
            return False
    if in_venv is None:
        in_venv = sys.prefix != sys.base_prefix
    return 0 < count <= (2 if in_venv else 1)


def _startup_failed(message: str, gui: bool = False, read: Callable[[str], str] = input) -> int:
    if logging.getLogger("avite").handlers:  # without the log file, logging would print the message a second time
        log.error(message)
    if gui:
        from avite.interface.gui import show_error_box

        show_error_box(message)
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    if not gui and _own_console():  # keep the window open long enough to read the message
        try:
            read("Press Enter to close this window.")
        except (EOFError, KeyboardInterrupt):
            pass
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    started = time.perf_counter()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # never crash on unprintable characters
    args = _parse_args(argv)
    try:
        settings = Settings.load(args.data_dir)
    except AviteError as exc:
        return _startup_failed(f"Avite could not load its permissions: {exc}", gui=args.gui)
    if args.model or args.ai:
        settings = dataclasses.replace(settings, model=args.model or settings.model or DEFAULT_MODEL)
    try:
        settings.ensure_dirs()
        configure_logging(settings)
    except OSError as exc:
        return _startup_failed(f"Avite could not start: its data folder {settings.data_dir} is not usable ({exc}). "
                               "Check that it is a folder you can write to, or choose another with --data-dir.",
                               gui=args.gui)
    if args.restore_backup:
        if not make_confirm()(
            f"Restore database backup {args.restore_backup} into {settings.data_dir}?\n"
            "The existing database and SQLite sidecars will be preserved as separate files. Continue?"
        ):
            print("Cancelled. Nothing was changed.")
            return 1
        try:
            info = BackupService.restore_database_file(settings.db_path, settings.backups_dir, args.restore_backup)
        except AviteError as exc:
            return _startup_failed(f"Avite could not restore the database backup: {exc}")
        audit_warning = None
        try:
            db = Database(settings.db_path, backup_before_migration=False)
            try:
                AuditLog(db).record(
                    "database.restore", origin="user", outcome="ok",
                    details={"backup_id": info.id, "startup_recovery": True},
                )
            finally:
                db.close()
        except (AviteError, sqlite3.Error) as exc:
            audit_warning = f" The restore completed, but its audit entry could not be written: {exc}"
        print(f"Restored {info.id} (source schema v{info.schema_version}). Start Avite normally to continue."
              f"{audit_warning or ''}")
        return 0
    if args.gui:  # same core, same settings; the window builds the app on its own core thread
        from avite.interface.gui import run as run_gui

        return run_gui(settings)
    try:
        try:
            app = build_app(settings, confirm=make_confirm())
        except ImportError as exc:  # same fallback as the window: exact commands keep working
            print(missing_package_warning(exc.name), file=sys.stderr)
            app = build_app(dataclasses.replace(settings, model=None), confirm=make_confirm())
    except KeyError as exc:
        return _startup_failed(f"Avite could not start: {exc.args[0]}")
    except AviteError as exc:
        return _startup_failed(f"Avite could not start: {exc}")
    log.info("Started in %.0f ms (data dir %s)", (time.perf_counter() - started) * 1000, settings.data_dir)
    if app.backup_warning:
        print(f"WARNING: {app.backup_warning}", file=sys.stderr)
    if settings.model and settings.model_memory_check == "warn":
        print("WARNING: AVITE_MODEL_MEMORY_CHECK=warn is set. The local model will load even when free RAM is "
              "below what it needs; responses may be very slow while Windows pages memory.", file=sys.stderr)
    try:
        if args.command:
            return run_commands(app, args.command)
        return repl(app)
    finally:
        app.close()
