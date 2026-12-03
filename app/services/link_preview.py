"""Preview cards for links posted in a note.

A note that is just a URL tells you nothing about what is behind it. This
fetches the page's own OpenGraph card -- title, description, picture -- and
stores it, so the wall shows what was linked rather than a blue string.

THE SECURITY PROBLEM THIS MODULE IS, and how it is answered:

Fetching a URL that arrived in a note body means this server makes a request
somebody else chose. Note bodies can be written by an agent over the API, so
"somebody else" is not necessarily the owner. That is server-side request forgery,
and on a machine sitting inside a home LAN the interesting targets are all
local: the router's admin page, the NAS, a metadata endpoint, something on
127.0.0.1 that trusts anything that can reach it.

So every hop is checked before it is followed:

  * http and https only. No file://, no gopher://, nothing that can read a disk.
  * The hostname is RESOLVED and every address it resolves to must be a public
    one. Private, loopback, link-local, multicast, reserved and unspecified
    ranges are all refused, for v4 and v6 alike.
  * Redirects are followed by hand, three at most, each one re-checked. Letting
    the client library follow them would check the first URL and fetch the last.
  * The response is read with a byte ceiling and a timeout, so a hostile or
    merely enormous page cannot exhaust memory or hold a worker open.
  * Only an allowlisted image type is stored, capped, and served back from this
    app's own origin -- the browser never talks to the linked site, which keeps
    a note about a house from telling that site who is reading it.

DNS rebinding is closed by pinning (`PinnedTransport`): the TCP connect itself
resolves the name, refuses unless EVERY address it got is public, and dials one
of those exact addresses. There is no second, unchecked lookup between check and
connect for an attacker's DNS server to answer differently. Only the TCP target
changes -- the URL, the Host header, TLS SNI and certificate verification all
still use the original hostname. `check_url` stays as the early, friendly
refusal (and runs per redirect hop); the transport is what makes it binding.
Every client in the app that fetches a user-supplied URL must be built with
`make_client`, including the bookmark favicon tick.

The User-Agent is honest. It says what this is and where it came from, and no
part of this pretends to be a browser. That is the correct thing to do, and it
also works better: Zillow, the site this feature was asked for, answers an
honest agent with a full card and answers a spoofed Chrome string with a 403.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import secrets
import socket
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpcore
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import LinkPreview

log = logging.getLogger("lifedash.link_preview")

PREVIEW_DIRNAME = "link_previews"

USER_AGENT = "LifeDashBot/1.0 (personal dashboard; link preview)"

# Enough to hold any sane <head>. Cards live in the first few KB; a megabyte of
# a listing page's inlined JSON is not something to read into memory to find a
# title. Zillow's own page is ~1MB and its card is inside the first slice.
MAX_PAGE_BYTES = 512 * 1024
MAX_IMAGE_BYTES = 6 * 1024 * 1024
TIMEOUT_SECONDS = 8.0
MAX_REDIRECTS = 3

# Same list the uploader allows, minus nothing: these are the types a browser
# renders as a picture and this app is willing to serve from its own origin.
# No SVG -- it is a document that can carry script.
ALLOWED_IMAGE_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/avif": ".avif",
}


# What a stored picture's name may look like: what secrets.token_urlsafe makes,
# plus one plain extension. Anything else never reaches the filesystem.
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_-]{8,64}\.[a-zA-Z0-9]{1,12}$")


class PreviewRefused(Exception):
    """The URL is not one this server is willing to fetch."""


def preview_dir() -> str:
    path = os.path.join(
        os.path.dirname(os.path.abspath(settings.db_path)), PREVIEW_DIRNAME
    )
    os.makedirs(path, exist_ok=True)
    return path


# ------------------------------------------------------------------ the guard


def _addresses(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise PreviewRefused(f"cannot resolve {host}") from exc
    found = []
    for info in infos:
        try:
            found.append(ipaddress.ip_address(info[4][0]))
        except ValueError:
            continue
    if not found:
        raise PreviewRefused(f"no addresses for {host}")
    return found


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Public in the sense that matters here: not somewhere on this machine or
    this LAN. `is_global` alone is not enough -- it answers False for plenty of
    ranges that are also not local, and True is the only answer that lets a
    fetch proceed, so the test is written as an explicit list of refusals."""
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _validated_addresses(host: str) -> list[str]:
    """Resolve `host` ONCE and return its addresses as strings, refusing the
    lot if any one of them is not public. The caller dials these exact
    strings, so what was checked is what is connected to."""
    addresses = _addresses(host)
    for address in addresses:
        if not _is_public(address):
            raise PreviewRefused(f"{host} resolves to {address}, which is local")
    return [str(a) for a in addresses]


class _PinnedBackend(httpcore.SyncBackend):
    """httpcore network backend that only ever dials validated addresses.

    httpcore hands `connect_tcp` the origin's hostname and runs the TLS
    handshake afterwards with `server_hostname` taken from the origin, not from
    whatever we dial, so SNI and certificate verification stay bound to the
    real hostname."""

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        last: Exception | None = None
        for ip in _validated_addresses(host):
            try:
                return super().connect_tcp(
                    ip, port, timeout=timeout, local_address=local_address,
                    socket_options=socket_options,
                )
            except httpcore.ConnectError as exc:
                last = exc
        raise last or httpcore.ConnectError(f"no address to connect to for {host}")


class PinnedTransport(httpx.HTTPTransport):
    """An `httpx.HTTPTransport` whose connections are pinned (see the module
    note). httpx does not expose the network backend, so it is swapped on the
    pool -- and if a future httpx moves that, this refuses to build rather than
    quietly falling back to an unpinned client."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        pool = getattr(self, "_pool", None)
        if not isinstance(pool, httpcore.ConnectionPool) or not hasattr(pool, "_network_backend"):
            raise RuntimeError("cannot pin connections: unexpected httpx/httpcore internals")
        pool._network_backend = _PinnedBackend()


def make_client(**kwargs) -> httpx.Client:
    """The one way to build a client that fetches a user-supplied URL."""
    return httpx.Client(transport=PinnedTransport(), **kwargs)


def check_url(url: str) -> str:
    """Return the URL if this server may fetch it, or raise PreviewRefused.

    Exported because it is the whole security boundary of this module, and a
    boundary that cannot be called directly is a boundary that cannot be tested.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise PreviewRefused(f"scheme '{parsed.scheme}' is not fetchable")
    if not parsed.hostname:
        raise PreviewRefused("no host")
    _validated_addresses(parsed.hostname)
    return url


# ------------------------------------------------------------------ the parse


class _CardParser(HTMLParser):
    """Pulls the card out of a page's <head>.

    A parser rather than a regex over the source: an attribute can be quoted
    three different ways and a regex that gets it wrong on a hostile page is a
    bug in the one place that reads somebody else's HTML.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self._in_title = False
        self._done = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._done:
            return
        if tag == "title":
            self._in_title = True
            return
        if tag == "body":
            # The card is a <head> thing. Anything claiming to be one down in
            # the body is page content, not metadata.
            self._done = True
            return
        if tag != "meta":
            return
        found = {name: (value or "") for name, value in attrs}
        key = (found.get("property") or found.get("name") or "").lower()
        content = found.get("content") or ""
        if key and content and key not in self.meta:
            self.meta[key] = content

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title and not self.title:
            self.title = data.strip()


def _clean(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


# ------------------------------------------------------------------ the fetch


def _get(client: httpx.Client, url: str, *, max_bytes: int) -> tuple[httpx.Response, bytes]:
    """One checked GET, following redirects by hand so every hop is checked."""
    seen = 0
    while True:
        check_url(url)
        with client.stream("GET", url, follow_redirects=False) as response:
            if response.is_redirect:
                seen += 1
                if seen > MAX_REDIRECTS:
                    raise PreviewRefused("too many redirects")
                location = response.headers.get("location", "")
                if not location:
                    raise PreviewRefused("redirect with no location")
                url = urljoin(url, location)
                continue
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) >= max_bytes:
                    break
            return response, bytes(body[:max_bytes])


def _store_image(client: httpx.Client, url: str) -> str | None:
    """Cache the card's picture locally. Returns the stored filename.

    Served back from this app rather than hot-linked, for two reasons: the
    browser never tells the linked site who is reading the note, and the card
    keeps working when the far end changes its mind about the file.
    """
    try:
        response, data = _get(client, url, max_bytes=MAX_IMAGE_BYTES)
    except (PreviewRefused, httpx.HTTPError) as exc:
        log.info("preview image refused or failed for %s: %s", url, exc)
        return None
    if response.status_code != 200 or not data:
        return None
    content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
    extension = ALLOWED_IMAGE_TYPES.get(content_type)
    if not extension:
        log.info("preview image for %s is '%s', not an allowed image", url, content_type)
        return None

    filename = f"{secrets.token_urlsafe(16)}{extension}"
    with open(os.path.join(preview_dir(), filename), "wb") as fh:
        fh.write(data)
    return filename


def fetch(url: str) -> dict[str, str | None]:
    """Fetch one URL's card.

    Always returns a dict; `ok` says whether there is anything worth showing.
    A failure is a normal outcome -- plenty of sites refuse robots, and a note
    whose link cannot be previewed is a note with a link in it, which is what it
    was before this feature existed.
    """
    result: dict[str, str | None] = {
        "ok": None, "title": None, "description": None,
        "site_name": None, "image": None, "error": None,
    }
    try:
        check_url(url)
    except PreviewRefused as exc:
        result["error"] = str(exc)
        return result

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        with make_client(timeout=TIMEOUT_SECONDS, headers=headers) as client:
            response, body = _get(client, url, max_bytes=MAX_PAGE_BYTES)
            if response.status_code != 200:
                result["error"] = f"HTTP {response.status_code}"
                return result
            content_type = (response.headers.get("content-type") or "").lower()
            if "html" not in content_type:
                result["error"] = f"not html ({content_type.split(';')[0]})"
                return result

            parser = _CardParser()
            parser.feed(body.decode(response.encoding or "utf-8", errors="replace"))
            meta = parser.meta

            title = meta.get("og:title") or meta.get("twitter:title") or parser.title
            description = (
                meta.get("og:description")
                or meta.get("twitter:description")
                or meta.get("description")
                or ""
            )
            site = meta.get("og:site_name") or urlparse(url).hostname or ""
            image_url = meta.get("og:image") or meta.get("twitter:image") or ""

            result["title"] = _clean(title, 200) or None
            result["description"] = _clean(description, 400) or None
            result["site_name"] = _clean(site, 100) or None
            if image_url:
                result["image"] = _store_image(client, urljoin(url, image_url))
            # A card with nothing but a hostname is not worth drawing.
            result["ok"] = "1" if (result["title"] or result["image"]) else None
            if not result["ok"]:
                result["error"] = "no card on the page"
    except PreviewRefused as exc:
        result["error"] = str(exc)
    except httpx.HTTPError as exc:
        result["error"] = f"{type(exc).__name__}"
    return result


# ------------------------------------------------------------------ the cache

# How long a card is trusted. A listing changes its price and its photo; a
# failure is worth another try in case the far end was only having a bad day.
# Neither is urgent enough to refetch while somebody is looking at the wall.
FRESH_HOURS = 24 * 7
RETRY_HOURS = 6


def _stale(preview: "LinkPreview", now: datetime) -> bool:
    age = now - preview.fetched_at.replace(tzinfo=preview.fetched_at.tzinfo or UTC)
    return age > timedelta(hours=FRESH_HOURS if preview.ok else RETRY_HOURS)


def get_or_fetch(session: Session, url: str) -> LinkPreview | None:
    """The cached card for a URL, fetching it if it is missing or stale.

    Returns None only when the URL is one this server refuses outright -- a
    fetch that merely failed still gets a row, so the next render of the wall
    does not go and ask a site that has already said no.
    """
    url = (url or "").strip()
    if not url or len(url) > 2048:
        return None

    now = datetime.now(UTC)
    preview = session.scalar(select(LinkPreview).where(LinkPreview.url == url))
    if preview is not None and not _stale(preview, now):
        return preview

    card = fetch(url)
    if preview is None:
        preview = LinkPreview(url=url)
        session.add(preview)
    # Replacing a card means the old picture is nobody's: drop it here rather
    # than leaving the directory to grow one file per refetch forever.
    old_image = preview.image
    preview.ok = bool(card["ok"])
    preview.title = card["title"]
    preview.description = card["description"]
    preview.site_name = card["site_name"]
    preview.image = card["image"]
    preview.error = card["error"]
    preview.fetched_at = now
    if old_image and old_image != preview.image:
        discard_image(old_image)
    session.commit()
    return preview


def set_style(session: Session, url: str, *, card: bool) -> LinkPreview | None:
    """Remember how this link should be drawn.

    Goes through get_or_fetch first so that turning the card ON for a link
    nobody has looked at yet actually fetches one, rather than storing a
    preference for a card that does not exist.
    """
    preview = get_or_fetch(session, url)
    if preview is None:
        return None
    preview.show_card = card
    session.commit()
    return preview


def discard_image(filename: str) -> None:
    """Delete a cached picture, refusing anything that isn't a plain name."""
    if not filename or not _SAFE_NAME.match(filename):
        return
    try:
        os.remove(os.path.join(preview_dir(), filename))
    except OSError:
        pass


def image_path(filename: str) -> str | None:
    """Resolve a stored picture for serving.

    Same rule as the media route: the name is pattern-checked AND the resolved
    path has to still be inside the preview directory. A name from a URL never
    gets to pick a path on disk.
    """
    if not filename or not _SAFE_NAME.match(filename):
        return None
    base = os.path.realpath(preview_dir())
    path = os.path.realpath(os.path.join(base, filename))
    if os.path.commonpath([base, path]) != base or not os.path.isfile(path):
        return None
    return path
