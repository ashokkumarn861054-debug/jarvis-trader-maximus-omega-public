"""Reads a feed for feed readers (RSS or Atom). Everything in it is foreign text and is treated as data only.

A feed may not define or load anything of its own: a document type or an entity ends the reading. That closes the
known attacks through XML files. Markup is taken out of the text, hidden characters and phrases that try to instruct
an AI model are removed, and a link counts only when it leads to the publisher's own site over a secure connection.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from xml.parsers import expat
from zoneinfo import ZoneInfo

from core.security.guards import sanitize_untrusted_text

MOST_BYTES = 3_000_000
MOST_ITEMS = 300
_MOST_TEXT = 100_000
_DEEPEST = 60
_WANTED = {
    "title": "title", "link": "link", "description": "summary", "summary": "summary", "category": "category",
    "pubdate": "time", "published": "time", "date": "time", "updated": "changed", "nextreleasedate": "next_release",
}  # fmt: skip
_DAY = re.compile(r"^(\d{1,2})\s+([A-Za-z]{3})[a-z]*,?\s+(\d{4})(?:\s+([+-]\d{4}))?$")


class FeedError(Exception):
    """The feed cannot be used. The message is short and contains nothing from the feed itself."""


class _Refused(Exception):
    pass


@dataclass
class _Reader:
    """Collects the wanted texts that stand directly inside each ``item`` or ``entry``."""

    items: list[dict[str, str]] = field(default_factory=list)
    _depth: int = 0
    _inside: int = 0
    _name: str = ""
    _text: list[str] = field(default_factory=list)
    _size: int = 0

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        self._depth += 1
        if self._depth > _DEEPEST:
            raise _Refused("The feed is nested too deeply.")
        name = tag.rsplit(" ", 1)[-1].lower()
        if not self._inside:
            if name in ("item", "entry"):
                if len(self.items) >= MOST_ITEMS:
                    raise _Refused(f"The feed has more than {MOST_ITEMS} items.")
                self._inside = self._depth
                self.items.append({})
            return
        if self._depth == self._inside + 1:
            self._name, self._text, self._size = _WANTED.get(name, ""), [], 0
            # Atom puts the address into an attribute.
            if name == "link" and attributes.get("href") and attributes.get("rel", "alternate") == "alternate":
                self.items[-1].setdefault("link", attributes["href"])

    def text(self, data: str) -> None:
        if self._name and self._size < _MOST_TEXT:
            self._text.append(data)
            self._size += len(data)

    def end(self, _tag: str) -> None:
        if self._inside and self._depth == self._inside + 1 and self._name:
            value = "".join(self._text)[:_MOST_TEXT].strip()
            if value:
                self.items[-1].setdefault(self._name, value)
            self._name = ""
        if self._depth == self._inside:
            self._inside = 0
        self._depth -= 1


def read_items(raw: bytes) -> list[dict[str, str]]:
    """The items of a feed as plain texts, in the feed's order."""
    if len(raw) > MOST_BYTES:
        raise FeedError("The feed is larger than allowed.")
    reader = _Reader()
    parser = expat.ParserCreate(namespace_separator=" ")
    parser.buffer_text = True

    def refuse(*_: Any) -> int:
        raise _Refused("The feed defines a document type or an entity, which a feed has no need for.")

    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.ExternalEntityRefHandler = refuse
    parser.StartElementHandler = reader.start
    parser.EndElementHandler = reader.end
    parser.CharacterDataHandler = reader.text
    try:
        parser.Parse(raw, True)
    except _Refused as exc:
        raise FeedError(str(exc)) from None
    except (expat.ExpatError, ValueError, LookupError):
        raise FeedError("The answer was not a readable feed.") from None
    return reader.items


class _Words(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._skip += tag in ("script", "style")
        self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        self._skip = max(0, self._skip - (tag in ("script", "style")))
        self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def plain(raw: str, limit: int) -> tuple[str, bool]:
    """A text without markup and hidden characters, and whether a phrase meant for an AI model was cut out."""
    words = _Words()
    words.feed(html.unescape(raw[:_MOST_TEXT]) if "&lt;" in raw else raw[:_MOST_TEXT])
    words.close()
    cleaned, flagged, _ = sanitize_untrusted_text(html.unescape("".join(words.parts)))
    text = " ".join(cleaned.split())
    if len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return text, flagged


def publisher_link(raw: str, hosts: frozenset[str] | None) -> str | None:
    """The address if it is a secure one of the publisher. ``hosts=None`` accepts any public name."""
    raw = raw.strip()
    if len(raw) > 1_000 or any(c.isspace() or ord(c) < 32 for c in raw):
        return None
    try:
        parts = urlsplit(raw)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or port not in (None, 443, 80) or parts.username or "." not in host:
        return None
    if hosts is not None and host not in hosts:
        return None
    path = re.sub(r"/{2,}", "/", parts.path)
    return urlunsplit(("https", host, path, parts.query, ""))


def read_time(text: str, zone: ZoneInfo) -> tuple[datetime, bool] | None:
    """The moment a feed gives, and whether it includes a time of day. A time without a zone is the publisher's."""
    text = " ".join(text.split())
    if day := _DAY.match(text):
        try:
            at = datetime.strptime(f"{day[1]} {day[2].title()} {day[3]}", "%d %b %Y")
        except ValueError:
            return None
        return at.replace(tzinfo=zone).astimezone(UTC), False
    at_time: datetime | None = None
    for parse in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            at_time = parse(text)
            break
        except (ValueError, TypeError, IndexError, OverflowError):
            continue
    if at_time is None:
        return None
    try:
        return (at_time if at_time.tzinfo else at_time.replace(tzinfo=zone)).astimezone(UTC), True
    except OverflowError:
        return None
