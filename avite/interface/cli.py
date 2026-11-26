"""Interactive command-line interface."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from typing import Callable, Sequence

from avite import __version__
from avite.config import Settings
from avite.core.commands import Origin
from avite.core.lifecycle import Avite, build_app
from avite.errors import AviteError
from avite.logging_setup import configure_logging

log = logging.getLogger(__name__)

PROMPT = "avite> "


def make_confirm(read: Callable[[str], str] = input, write: Callable[[str], None] = print) -> Callable[[str], bool]:
    """Confirmation prompt. Only the full word 'yes' approves; EOF or anything else declines."""

    def confirm(prompt: str) -> bool:
        write(prompt)
        try:
            answer = read("Type 'yes' to approve, anything else to cancel: ")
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
    parser.add_argument("--version", action="version", version=f"Avite {__version__}")
    return parser.parse_args(argv)


def run_commands(app: Avite, commands: Sequence[str]) -> int:
    status = 0
    for text in commands:
        result = app.dispatcher.handle(text, Origin.USER)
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
        result = app.dispatcher.handle(text, Origin.USER)
        if result.message:
            print(result.message)
        if result.should_exit:
            return 0


def main(argv: Sequence[str] | None = None) -> int:
    started = time.perf_counter()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # never crash on unprintable characters
    args = _parse_args(argv)
    settings = Settings.load(args.data_dir)
    configure_logging(settings)
    try:
        app = build_app(settings, confirm=make_confirm())
    except AviteError as exc:
        print(f"Avite could not start: {exc}", file=sys.stderr)
        return 2
    log.info("Started in %.0f ms (data dir %s)", (time.perf_counter() - started) * 1000, settings.data_dir)
    try:
        if args.command:
            return run_commands(app, args.command)
        return repl(app)
    finally:
        app.close()
