"""Text helpers: escaping text for ITFlow and extracting text from ITFlow HTML (frozen contract).

ITFlow stores ticket details, notes and descriptions as unsanitised HTML, so every
text sent must pass through ``to_itflow_html`` and every text read back through
``from_itflow_html``. Standard library only.
"""

from __future__ import annotations

import contextlib
import hashlib
import html
from html.parser import HTMLParser

from .models import Identity

REF_PREFIX = "MCP-REF:"
REF_HASH_LENGTH = 16

_BLOCK_TAGS = frozenset(
    {
        "p", "div", "li", "ul", "ol", "tr", "table", "blockquote", "pre",
        "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "header", "footer",
    }
)  # fmt: skip
_SKIPPED_TAGS = frozenset({"script", "style"})


def to_itflow_html(text: str) -> str:
    """Escape ``text`` so ITFlow stores it as inert HTML.

    ``&``, ``<``, ``>`` and quotes are escaped, ``\r\n`` and ``\r`` become ``\n``,
    and each ``\n`` becomes ``<br>``.
    """
    escaped = html.escape(text, quote=True)
    normalized = escaped.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.replace("\n", "<br>")


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def _newline(self) -> None:
        if self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self._skip_depth += 1
        elif tag == "br":
            self.parts.append("\n")
        elif tag in _BLOCK_TAGS and not self._skip_depth:
            self._newline()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK_TAGS and not self._skip_depth:
            self._newline()

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def from_itflow_html(value: str | None) -> str:
    """Return plain text for an HTML fragment from ITFlow.

    Nothing is executed or loaded. ``script`` and ``style`` content is dropped, tags
    are removed, ``<br>`` and block-level tags become newlines and entities are
    decoded. Leading and trailing newlines are stripped. Never raises: ``None`` gives
    an empty string and malformed markup gives the best-effort text.

    ``from_itflow_html(to_itflow_html(s)) == s`` holds for any ``s`` without leading or
    trailing newlines and without ``\r``.
    """
    if not value:
        return ""
    parser = _TextExtractor()
    with contextlib.suppress(Exception):  # malformed input must never break a read
        parser.feed(str(value))
        parser.close()
    return "".join(parser.parts).strip("\n")


def operation_ref(identity: Identity, operation_id: str) -> str:
    """Return the reference written into ITFlow to find an operation again.

    Format: ``MCP-REF:`` followed by the first 16 hexadecimal characters of
    ``SHA-256("{identity.name}\x00{operation_id}")``. Stable for the same pair.
    """
    digest = hashlib.sha256(f"{identity.name}\x00{operation_id}".encode()).hexdigest()
    return f"{REF_PREFIX}{digest[:REF_HASH_LENGTH]}"


def contains_ref(text: str | None, ref: str) -> bool:
    """Return True if ``text`` (plain or HTML) contains the exact reference ``ref``.

    The reference must not be followed by another hexadecimal character, so a
    shorter prefix of a longer value does not match.
    """
    if not text or not ref:
        return False
    start = 0
    while (index := text.find(ref, start)) != -1:
        end = index + len(ref)
        if end >= len(text) or text[end] not in "0123456789abcdefABCDEF":
            return True
        start = index + 1
    return False
