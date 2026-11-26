"""Windows clipboard text access (ctypes, no dependencies).

Avite reads the clipboard ONLY inside a command the user just invoked (e.g.
``reply`` or ``explain``). Nothing polls or monitors it.
"""

from __future__ import annotations

import ctypes
import sys
import time

from avite.errors import AviteError

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
MAX_CLIPBOARD_CHARS = 8000


class ClipboardError(AviteError):
    pass


def _api():
    if sys.platform != "win32":
        raise ClipboardError("Clipboard access is only implemented for Windows.")
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    return user32, kernel32


def _open(user32) -> None:
    for _ in range(10):  # another app may hold the clipboard briefly
        if user32.OpenClipboard(None):
            return
        time.sleep(0.05)
    raise ClipboardError("The clipboard is busy; try again.")


def read_text() -> str:
    user32, kernel32 = _api()
    _open(user32)
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return ""
        try:
            text = ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()
    return text[:MAX_CLIPBOARD_CHARS]


def write_text(text: str) -> None:
    user32, kernel32 = _api()
    data = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(data)
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
    if not handle:
        raise ClipboardError("Could not allocate clipboard memory.")
    pointer = kernel32.GlobalLock(handle)
    ctypes.memmove(pointer, data, size)
    kernel32.GlobalUnlock(handle)
    _open(user32)
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            raise ClipboardError("Could not write to the clipboard.")
    finally:
        user32.CloseClipboard()


class Clipboard:
    """Injectable wrapper (tests pass a fake)."""

    def read(self) -> str:
        return read_text()

    def write(self, text: str) -> None:
        write_text(text)
