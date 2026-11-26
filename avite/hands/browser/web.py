"""Open websites in the user's default browser (http/https only)."""

from __future__ import annotations

import webbrowser
from typing import Callable, Mapping

from avite.errors import LaunchError, NotAllowedError
from avite.security.validation import normalize_web_url

UrlOpener = Callable[[str], bool]


def default_opener(url: str) -> bool:
    return webbrowser.open(url, new=2)


class WebsiteOpener:
    def __init__(self, sites: Mapping[str, str], *, opener: UrlOpener = default_opener) -> None:
        # Catalog entries go through the same validation as user input.
        self.sites = {name: normalize_web_url(url) for name, url in sites.items()}
        self._open = opener

    def has_site(self, name: str) -> bool:
        return name.lower().strip() in self.sites

    def open_site(self, name: str) -> str:
        url = self.sites.get(name.lower().strip())
        if url is None:
            raise NotAllowedError(f"'{name}' is not a known website.")
        return self._launch(url)

    def open_url(self, raw: str) -> str:
        return self._launch(normalize_web_url(raw))

    def _launch(self, url: str) -> str:
        if not self._open(url):
            raise LaunchError(f"No web browser could be started to open {url}.")
        return url
