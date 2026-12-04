"""Fetches a public RSS/Atom feed without letting it reach anything internal.

https on port 443 only, no credentials in the address, every resolved IP must be public, the request
goes to the IP that was checked (no second DNS answer), each redirect is checked again, and size, time
and content type are limited. Feed text is data: it is never executed nor treated as instructions.
"""

import html
import http.client
import ipaddress
import re
import socket
import ssl
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
TOTAL_SECONDS = 20.0
MAX_ITEMS = 60
USER_AGENT = "MarketPilot-FeedReader/1.0"
ACCEPT = "application/rss+xml, application/atom+xml, application/xml, text/xml"
_TYPES = ("xml", "rss", "atom")


class FeedError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Entry:
    title: str
    url: str
    summary: str
    published_at: datetime


def public_addresses(host: str) -> list[str]:
    try:
        found = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise FeedError("feed_host_not_found") from None
    return sorted({str(info[4][0]) for info in found})


def check_url(
    url: str, resolve: Callable[[str], list[str]] = public_addresses
) -> tuple[str, str, str]:
    """(host, checked public IP, path with query) or FeedError."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise FeedError("feed_url_invalid") from None
    if (
        parts.scheme != "https"
        or not parts.hostname
        or port not in (None, 443)
        or parts.username is not None
        or parts.password is not None
        or len(url) > 500
        or any(ord(c) < 33 for c in url)
    ):
        raise FeedError("feed_url_invalid")
    addresses = resolve(parts.hostname)
    if not addresses:
        raise FeedError("feed_host_not_found")
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            raise FeedError("feed_host_not_public")
    chosen = next((a for a in addresses if ":" not in a), addresses[0])
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return parts.hostname, chosen, path


class Answer(Protocol):
    status: int

    def getheader(self, name: str, default: str = "") -> str: ...

    def read(self, amount: int) -> bytes: ...


class _Pinned(http.client.HTTPSConnection):
    """TLS to an address already checked; the certificate must be the host's."""

    def __init__(self, host: str, ip: str) -> None:
        super().__init__(host, 443, timeout=8.0)
        self._ip = ip

    def connect(self) -> None:
        raw = socket.create_connection((self._ip, 443), 8.0)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)


@contextmanager
def _open(host: str, ip: str, path: str) -> Iterator[Answer]:
    connection = _Pinned(host, ip)
    try:
        connection.request("GET", path, headers={"User-Agent": USER_AGENT, "Accept": ACCEPT})
        yield connection.getresponse()  # type: ignore[misc]
    finally:
        connection.close()


def _read(response: Answer, deadline: float) -> bytes:
    if response.status != 200:
        raise FeedError("feed_unreachable")
    kind = (response.getheader("Content-Type") or "").lower()
    if not any(t in kind for t in _TYPES):
        raise FeedError("feed_content_type")
    data = bytearray()
    while chunk := response.read(65536):
        data += chunk
        if len(data) > MAX_BYTES:
            raise FeedError("feed_too_large")
        if time.monotonic() > deadline:
            raise FeedError("feed_timeout")
    return bytes(data)


def fetch(
    url: str,
    resolve: Callable[[str], list[str]] = public_addresses,
    open_: Callable[[str, str, str], object] = _open,
) -> bytes:
    deadline = time.monotonic() + TOTAL_SECONDS
    for _ in range(MAX_REDIRECTS + 1):
        host, ip, path = check_url(url, resolve)
        try:
            with open_(host, ip, path) as response:  # type: ignore[attr-defined]
                if response.status not in (301, 302, 303, 307, 308):
                    return _read(response, deadline)
                url = urljoin(url, response.getheader("Location") or "")
        except (OSError, http.client.HTTPException, UnicodeError):
            raise FeedError("feed_unreachable") from None
    raise FeedError("feed_too_many_redirects")


def _plain(value: str | None, limit: int) -> str:
    text = re.sub(r"<[^>]*>", " ", html.unescape(value or ""))
    return " ".join(html.unescape(text).split())[:limit]


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).astimezone(UTC)


def parse(data: bytes) -> list[Entry]:
    """Entries with a title, an https link and a date. Documents with a DTD are refused."""
    upper = data.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper or b"\x00" in data:
        raise FeedError("feed_unsafe_xml")
    try:
        root = ElementTree.fromstring(data)  # noqa: S314 - DTD and entities refused above
    except ElementTree.ParseError:
        raise FeedError("feed_not_xml") from None
    entries: list[Entry] = []
    for node in root.iter():
        if node.tag.rpartition("}")[2] not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        for child in node:
            name = child.tag.rpartition("}")[2].lower()
            if name == "link" and child.get("href"):
                if child.get("rel") in (None, "alternate"):
                    fields.setdefault("link", child.get("href") or "")
            elif child.text:
                fields.setdefault(name, child.text)
        title = _plain(fields.get("title"), 300)
        link = fields.get("link", "").strip()
        dates = (fields.get(k) for k in ("pubdate", "published", "date", "updated"))
        when = _date(next((d for d in dates if d), None))
        if not title or when is None or not link.startswith("https://") or len(link) > 800:
            continue
        summary = _plain(fields.get("description") or fields.get("summary"), 600)
        entries.append(Entry(title, link, summary, when))
        if len(entries) >= MAX_ITEMS:
            break
    if not entries:
        raise FeedError("feed_without_entries")
    return entries
