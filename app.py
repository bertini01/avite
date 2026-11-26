"""Avite entry point: ``py app.py`` starts the interactive command line."""

import sys

from avite.interface.cli import main

if __name__ == "__main__":
    sys.exit(main())
