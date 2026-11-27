"""Readable text from a retrieved page. Retrieved content is DATA: this module
only reduces it to text and metadata; nothing here (or downstream) treats it as
instructions.

Standard library only (``html.parser``): prefers <main>/<article>, drops scripts,
styles, navigation, headers/footers, forms and common boilerplate blocks (cookie
banners, menus, ads, "related" lists).

Trafilatura was evaluated on 11 real pages (2026-11-27) and NOT adopted: about equal
key-content recall (11/11 both), slightly cleaner on code-hosting and table-heavy pages,
but about 76 MB of extra RAM (vs about 4 MB), 8x slower and 14 extra packages (about 40 MB).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser

MAX_TEXT_CHARS = 500_000
MIN_USEFUL_CHARS = 50

_SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "math", "nav", "footer", "header", "aside", "form",
              "button", "select", "option", "iframe", "object", "embed", "canvas", "dialog", "menu"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_BLOCK = {"p", "div", "section", "article", "main", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "tr", "blockquote",
          "pre", "table", "ul", "ol", "dl", "dd", "dt", "figcaption", "caption", "hr", "td", "th", "summary"}
_BOILERPLATE = re.compile(
    r"(^|[\s_-])(cookie|consent|gdpr|banner|navbar|nav|menu|breadcrumb|footer|sidebar|advert|ads?|promo|"
    r"newsletter|subscribe|share|social|related|comments?|popup|modal|skip-link)($|[\s_-])", re.I)
_SKIP_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search", "dialog", "alert"}


@dataclass
class Extraction:
    title: str | None
    text: str
    author: str | None = None
    published: str | None = None
    language: str | None = None
    method: str = "builtin"

    @property
    def status(self) -> str:
        return "ok" if len(self.text) >= MIN_USEFUL_CHARS else "empty"


class _TextParser(HTMLParser):
    """Tracks a stack of open elements. Closing a tag also closes anything still open
    inside it (real pages often leave <li>/<p>/<div> unclosed), so a skipped region
    such as <nav> always ends where its element ends."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.skip_at: list[int] = []  # stack indexes of elements whose content is skipped
        self.main_at: list[int] = []  # stack indexes of <main>/<article> elements
        self.all_parts: list[str] = []
        self.main_parts: list[str] = []
        self.has_main = False
        self.in_title = False
        self.title_parts: list[str] = []
        self.h1_parts: list[str] = []
        self.h1_at: int | None = None
        self.meta: dict[str, str] = {}
        self.language: str | None = None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html" and a.get("lang"):
            self.language = a["lang"][:20]
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key and a.get("content"):
                self.meta.setdefault(key, a["content"].strip())
            return
        if tag == "title":
            self.in_title = True
            return
        if tag in _VOID:
            if tag in _BLOCK:
                self._newline()
            return
        self.stack.append(tag)
        index = len(self.stack) - 1
        skip = (tag in _SKIP_TAGS or a.get("role", "").lower() in _SKIP_ROLES or a.get("aria-hidden") == "true"
                or "hidden" in a or _BOILERPLATE.search(a.get("class", "")) or _BOILERPLATE.search(a.get("id", "")))
        if skip and tag not in {"html", "body", "main", "article"}:
            self.skip_at.append(index)
        if tag in {"main", "article"}:
            self.has_main = True
            self.main_at.append(index)
        if tag == "h1" and self.h1_at is None:
            self.h1_at = index
        if tag in _BLOCK:
            self._newline()

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
            return
        if tag in _VOID:
            return
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i] == tag:
                if tag in _BLOCK:
                    self._newline()
                del self.stack[i:]  # implicitly closes unclosed children
                self.skip_at = [j for j in self.skip_at if j < i]
                self.main_at = [j for j in self.main_at if j < i]
                if self.h1_at is not None and self.h1_at >= i:
                    self.h1_at = -1  # first <h1> finished
                return
        # stray end tag without a matching start tag: ignore

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
            return
        if self.skip_at:
            return
        if self.h1_at is not None and self.h1_at >= 0:
            self.h1_parts.append(data)
        self.all_parts.append(data)
        if self.main_at:
            self.main_parts.append(data)

    def _newline(self):
        if self.skip_at:
            return
        self.all_parts.append("\n")
        if self.main_at:
            self.main_parts.append("\n")


def _clean(parts: list[str]) -> str:
    lines = []
    for line in "".join(parts).split("\n"):
        line = re.sub(r"[ \t\r\f\v ]+", " ", line).strip()
        if line:
            lines.append(line)
    text = "\n".join(lines)
    return text[:MAX_TEXT_CHARS]


def _first(*values: str | None) -> str | None:
    for value in values:
        if value and value.strip():
            return " ".join(value.split())[:500]
    return None


def extract_builtin(html: str) -> Extraction:
    parser = _TextParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # html.parser is lenient; any failure still yields what was parsed so far
        pass
    main = _clean(parser.main_parts) if parser.has_main else ""
    text = main if len(main) >= 200 else _clean(parser.all_parts)
    m = parser.meta
    return Extraction(
        title=_first(m.get("og:title"), "".join(parser.title_parts), "".join(parser.h1_parts)),
        text=text,
        author=_first(m.get("author"), m.get("article:author")),
        published=_first(m.get("article:published_time"), m.get("date"), m.get("dc.date")),
        language=parser.language,
        method="builtin",
    )


def extract_plain(text: str) -> Extraction:
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), None)
    return Extraction(title=_first(first_line), text=_clean([text]), method="plain")


def extract(content: str, content_type: str) -> Extraction:
    """Extract readable text from retrieved HTML or plain text."""
    if content_type == "text/plain":
        return extract_plain(content)
    return extract_builtin(content)
