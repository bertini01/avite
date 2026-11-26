"""Validation of all externally supplied action parameters."""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

from avite.errors import NotAllowedError, ValidationError

MAX_MEMORY_LEN = 2000
MAX_SUBJECT_LEN = 200
MAX_BODY_LEN = 20_000

_EMAIL_LOCAL = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{}~-]+)*$")
_HOST_LABEL = re.compile(r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)$")
_TLD = re.compile(r"^(?:[A-Za-z]{2,63}|xn--[A-Za-z0-9-]{1,59})$")
_IPV4 = re.compile(r"^(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)$")
# A bare domain such as "example.com" or "docs.python.org/3/". File-like
# names ("notepad.exe") are excluded so they are treated as applications.
_BARE_DOMAIN = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?::\d{1,5})?(?:[/?#]\S*)?$")
# ".com" is deliberately absent: it is far more often a domain than a DOS binary.
_EXECUTABLE_SUFFIX = re.compile(r"\.(?:exe|bat|cmd|msi|ps1|vbs|js|lnk|scr)$", re.IGNORECASE)
_ALLOWED_SCHEMES = {"http", "https"}
# "scheme:..." with a scheme of 2+ chars, so Windows paths like "C:\x" are not URIs.
_URI_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]+:(?!\d)")


def _has_control_chars(value: str, allow_newlines: bool = False) -> bool:
    for ch in value:
        code = ord(ch)
        if allow_newlines and ch in "\n\t":
            continue
        if code < 32 or code == 127 or ch in "\u2028\u2029":
            return True
    return False


def validate_text(value: str, field: str, *, max_len: int, allow_newlines: bool = False) -> str:
    value = value.strip()
    if not value:
        raise ValidationError(f"{field} must not be empty.")
    if len(value) > max_len:
        raise ValidationError(f"{field} is too long ({len(value)} characters; maximum {max_len}).")
    if _has_control_chars(value, allow_newlines=allow_newlines):
        raise ValidationError(f"{field} contains control characters, which are not allowed.")
    return value


def validate_email(address: str) -> str:
    address = address.strip()
    if not address or len(address) > 254 or _has_control_chars(address) or " " in address:
        raise ValidationError(f"'{address}' is not a valid email address.")
    local, sep, domain = address.rpartition("@")
    if not sep or not local or len(local) > 64 or not _EMAIL_LOCAL.match(local):
        raise ValidationError(f"'{address}' is not a valid email address.")
    if not _valid_domain_name(domain):
        raise ValidationError(f"'{address}' is not a valid email address (bad domain).")
    return f"{local}@{domain.lower()}"


def _valid_domain_name(domain: str) -> bool:
    labels = domain.split(".")
    if len(labels) < 2 or len(domain) > 253:
        return False
    return all(_HOST_LABEL.match(label) for label in labels) and bool(_TLD.match(labels[-1]))


def _valid_host(host: str) -> bool:
    return host == "localhost" or bool(_IPV4.match(host)) or _valid_domain_name(host)


def looks_like_web_address(target: str) -> bool:
    """True if ``target`` was meant as a URL or bare domain (not that it is valid)."""
    target = target.strip()
    if "://" in target or _URI_SCHEME.match(target):
        return True  # any scheme (javascript:, file:, ms-settings:): let URL validation reject it
    if _EXECUTABLE_SUFFIX.search(target.split("/", 1)[0]):
        return False
    return bool(_BARE_DOMAIN.match(target))


def normalize_web_url(raw: str) -> str:
    """Return a safe absolute http(s) URL or raise.

    Rejects other schemes (file:, javascript:, data:, ms-*: protocol handlers,
    ...), embedded credentials, whitespace/control characters, and non-ASCII
    hostnames (homograph protection; use the punycode form instead).
    """
    raw = raw.strip()
    if not raw:
        raise ValidationError("URL must not be empty.")
    if len(raw) > 2048:
        raise ValidationError("URL is too long (maximum 2048 characters).")
    if _has_control_chars(raw) or any(ch.isspace() for ch in raw):
        raise ValidationError("URL contains whitespace or control characters.")
    if "://" not in raw:
        if ":" in raw.split("/", 1)[0] and not _BARE_DOMAIN.match(raw):
            # e.g. "javascript:alert(1)", "file:C:/x", "ms-settings:"
            raise NotAllowedError("Only http:// and https:// websites can be opened.")
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise ValidationError(f"Invalid URL: {exc}") from None
    if parts.scheme.lower() not in _ALLOWED_SCHEMES:
        raise NotAllowedError("Only http:// and https:// websites can be opened.")
    if parts.username is not None or parts.password is not None:
        raise NotAllowedError("URLs with embedded credentials are not allowed.")
    host = parts.hostname or ""
    if not host.isascii():
        raise NotAllowedError("Non-ASCII hostnames are not allowed; use the punycode (xn--) form.")
    if not _valid_host(host):
        raise ValidationError(f"'{host}' is not a valid website hostname.")
    netloc = host if port is None else f"{host}:{port}"
    path = parts.path or "/"
    return urlunsplit((parts.scheme.lower(), netloc, path, parts.query, parts.fragment))
