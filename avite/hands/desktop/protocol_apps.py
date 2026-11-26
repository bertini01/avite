"""Desktop apps reached through a registered URI protocol (e.g. WhatsApp Desktop).

Used for catalog sites that have a preferred desktop app: "open whatsapp" opens
the installed WhatsApp Desktop app via its registered ``whatsapp:`` protocol and
falls back to WhatsApp Web when it is not installed.

Only the fixed URIs configured here are ever launched; user input never reaches
``os.startfile``. Launching an app is separate from reading or sending messages:
nothing here touches message content.
"""

from __future__ import annotations

import os
import sys
from typing import Callable, Mapping

from avite.errors import LaunchError

DEFAULT_PROTOCOL_APPS: Mapping[str, str] = {"whatsapp": "whatsapp:"}

Detector = Callable[[str], bool]
Opener = Callable[[str], None]


def protocol_registered(uri: str) -> bool:
    """True if Windows has a handler registered for the URI's scheme."""
    if sys.platform != "win32":
        return False
    import winreg

    scheme = uri.split(":", 1)[0]
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, scheme) as key:
            winreg.QueryValueEx(key, "URL Protocol")
        return True
    except OSError:
        return False


def _startfile(uri: str) -> None:
    os.startfile(uri)  # noqa: S606 - fixed, configured URI only


class ProtocolApps:
    def __init__(self, entries: Mapping[str, str] = DEFAULT_PROTOCOL_APPS, *,
                 detector: Detector = protocol_registered, opener: Opener = _startfile) -> None:
        self.entries = dict(entries)
        self._detect = detector
        self._open = opener

    def handles(self, name: str) -> bool:
        return name in self.entries

    def available(self, name: str) -> bool:
        return name in self.entries and self._detect(self.entries[name])

    def launch(self, name: str) -> None:
        try:
            self._open(self.entries[name])
        except OSError as exc:
            raise LaunchError(f"Could not start the {name} desktop app: {exc}") from exc
