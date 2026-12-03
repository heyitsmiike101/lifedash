"""Bookmarks: a wall of the places you keep going back to.

Two levels, category then bookmark, both explicitly ordered. Two kinds of tile:
a LINK, which opens somewhere, and an INFO tile, which holds a value and copies
it when clicked. Exactly one of `url` / `info` is set on any bookmark, and that
rule is enforced here rather than by a database CHECK so a violation comes back
as a sentence naming the offending bookmark.

The whole page is edited on one screen and saved in one write. save_all() is
therefore a RECONCILE, not an append: it receives the tree the editor is showing
and makes the database match it. Rows are matched by id so a star, and the date
something was added, survive a rename or a move to another category.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Any, NamedTuple
from urllib.parse import urljoin, urlparse, urlsplit

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import Bookmark, BookmarkCategory, KVSetting, utcnow
from app.services import link_preview as link_preview_svc

log = logging.getLogger("lifedash.bookmarks")

# The same rule the markdown renderer applies to a link in a note. These are
# rendered as real anchors on a page the owner clicks without reading, so `javascript:`
# and `data:` never get to be one.
SAFE_SCHEMES = ("http://", "https://")

MAX_NAME = 120
MAX_VALUE = 2048


def _hostname(url: str) -> str:
    """The second line on a link tile. Computed here rather than in the
    template: it is derived from the data, and a Jinja filter that can raise on
    a malformed URL would take the page down with it."""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def list_grouped(session: Session, *, recent_days: int | None = None) -> list[dict[str, Any]]:
    """Every category with its bookmarks, both in their stored order.

    `recent_days`, when given, is the API's `?recent=` -- the same "added in
    the last N days" filter the page's own chip applies client-side (see
    bookmarks.js), for an agent that wants the same view without downloading
    the whole wall to compute it. A category left with nothing recent in it
    is dropped rather than returned empty, the same way the page's chip hides
    a group with nothing shown under it.
    """
    categories = session.scalars(
        select(BookmarkCategory)
        .options(selectinload(BookmarkCategory.bookmarks))
        .order_by(BookmarkCategory.position, BookmarkCategory.id)
    ).all()
    since = utcnow() - timedelta(days=recent_days) if recent_days is not None else None
    out = []
    for c in categories:
        marks = c.bookmarks
        if since is not None:
            marks = [b for b in marks if b.created_at and b.created_at.replace(tzinfo=b.created_at.tzinfo or UTC) >= since]
            if not marks:
                continue
        out.append({"id": c.id, "name": c.name, "bookmarks": [to_dict(b, c.name) for b in marks]})
    return out


def starred(session: Session) -> list[dict[str, Any]]:
    """What the homepage shows, in page order."""
    rows = session.scalars(
        select(Bookmark)
        .join(BookmarkCategory)
        .where(Bookmark.starred.is_(True))
        .order_by(BookmarkCategory.position, BookmarkCategory.id, Bookmark.position)
        .options(selectinload(Bookmark.category))
    ).all()
    return [to_dict(b, b.category.name if b.category else "") for b in rows]


# How far back "recently added" looks, on both the Bookmarks page chip and the
# homepage card. A week, not a rolling "new since you last looked": the chip's
# count has to mean the same thing to whoever glances at it, and a per-viewer
# high-water mark is a second thing to store for a single-user dashboard.
RECENT_DAYS = 7


def count_recent(session: Session, days: int = RECENT_DAYS) -> int:
    """How many tiles the "Recently added" chip/card line would show."""
    since = utcnow() - timedelta(days=days)
    return int(
        session.scalar(select(func.count()).select_from(Bookmark).where(Bookmark.created_at >= since))
        or 0
    )


def search(session: Session, q: str, limit: int = 8) -> list[dict[str, Any]]:
    """Bookmarks' half of the homepage's one search box.

    The wall's own filter box (bm-search) works over tiles already sitting in
    the DOM -- fine for a page that renders the whole wall on load, useless for
    a box that has nothing rendered yet. This is the SQL version of the same
    match: name, url and info, case-insensitively, the same
    `func.lower(...).like(...)` shape list_notes() uses so the two read the
    same at a glance.
    """
    q = (q or "").strip()
    if not q:
        return []
    needle = f"%{q.lower()}%"
    rows = session.scalars(
        select(Bookmark)
        .join(BookmarkCategory)
        .where(or_(
            func.lower(Bookmark.name).like(needle),
            func.lower(func.coalesce(Bookmark.url, "")).like(needle),
            func.lower(func.coalesce(Bookmark.info, "")).like(needle),
        ))
        .order_by(BookmarkCategory.position, BookmarkCategory.id, Bookmark.position)
        .options(selectinload(Bookmark.category))
        .limit(limit)
    ).all()
    return [to_dict(b, b.category.name if b.category else "") for b in rows]


def to_dict(b: Bookmark, category: str = "") -> dict[str, Any]:
    return {
        "id": b.id,
        "name": b.name,
        "url": b.url,
        "info": b.info,
        "hostname": _hostname(b.url) if b.url else "",
        "starred": bool(b.starred),
        "category": category,
        # The monogram. First character of the name for a link; '#' for a value,
        # which is the one mark in the grid that cannot be mistaken for a letter
        # somebody chose.
        "mono": ("#" if b.info else (b.name.strip()[:1].upper() or "?")),
        # The cached favicon's filename, or None until the icon-fetch tick gets
        # to it (or gives up on it). The tile falls back to the monogram above.
        "icon": b.icon,
        "created_at": b.created_at,
        # Epoch seconds, computed here rather than left to the template: a
        # value read back from SQLite is naive-but-always-UTC (see
        # UTCModel's own note in schemas.py), and `datetime.timestamp()` on a
        # naive value assumes LOCAL time -- the same trap link_preview.py's
        # `_stale()` labels UTC before subtracting for. This is what the
        # "Recently added" chip's client-side filter compares against.
        "added_ts": int(b.created_at.replace(tzinfo=b.created_at.tzinfo or UTC).timestamp()) if b.created_at else 0,
    }


def set_starred(session: Session, bookmark_id: int, on: bool | None = None) -> Bookmark | None:
    """Star or unstar. `on=None` toggles."""
    b = session.get(Bookmark, bookmark_id)
    if b is None:
        return None
    b.starred = (not b.starred) if on is None else bool(on)
    return b


def _clean(raw: Any) -> str:
    return str(raw or "").strip()


def save_all(session: Session, payload: Any) -> None:
    """Make the stored tree match the one the editor is showing.

    Silently DROPPED, because the editor always has a blank row waiting at the
    bottom and an unfinished one is not an error worth a dialog:
      - a category with no name, and everything in it
      - a bookmark with no name, or with neither a url nor a value

    REFUSED loudly, because it is a mistake rather than an omission:
      - a link that isn't http(s)

    Anything with an id that the payload doesn't mention is deleted -- that is
    what makes the × in the editor mean anything.
    """
    if not isinstance(payload, list):
        raise ValueError("expected a list of categories")

    existing_cats = {c.id: c for c in session.scalars(select(BookmarkCategory)).all()}
    by_name = {c.name.lower(): c for c in existing_cats.values()}
    existing_marks = {b.id: b for b in session.scalars(select(Bookmark)).all()}
    kept_cats: set[int] = set()
    kept_marks: set[int] = set()
    seen_names: set[str] = set()

    for c_pos, raw_cat in enumerate(payload):
        if not isinstance(raw_cat, dict):
            continue
        name = _clean(raw_cat.get("name"))[:MAX_NAME]
        if not name:
            continue
        if name.lower() in seen_names:
            raise ValueError(f"there are two categories called '{name}'")
        seen_names.add(name.lower())

        cat = existing_cats.get(raw_cat.get("id"))
        if cat is None:
            # Adopted by name when the id doesn't find one. Category names are
            # unique, so a new row called "Media" while a "Media" still exists
            # is not two categories -- it is this one, arriving without its id.
            # Creating it anyway would collide on the constraint and take the
            # whole save down over what the user reads as a rename.
            cat = by_name.get(name.lower())
        if cat is None:
            cat = BookmarkCategory(name=name, position=c_pos)
            session.add(cat)
            # Flushed so the bookmarks below can reference its id.
            session.flush()
            by_name[name.lower()] = cat
        else:
            by_name.pop(cat.name.lower(), None)
            cat.name = name
            cat.position = c_pos
            by_name[name.lower()] = cat
        kept_cats.add(cat.id)

        for b_pos, raw_mark in enumerate(raw_cat.get("bookmarks") or []):
            if not isinstance(raw_mark, dict):
                continue
            b_name = _clean(raw_mark.get("name"))[:MAX_NAME]
            url = _clean(raw_mark.get("url"))[:MAX_VALUE]
            info = _clean(raw_mark.get("info"))[:MAX_VALUE]
            if not b_name or not (url or info):
                continue
            if url and not url.lower().startswith(SAFE_SCHEMES):
                raise ValueError(
                    f"'{b_name}': a bookmark has to link to http:// or https://"
                )

            mark = existing_marks.get(raw_mark.get("id"))
            if mark is None:
                mark = Bookmark(category_id=cat.id)
                session.add(mark)
            mark.name = b_name
            mark.category_id = cat.id
            mark.position = b_pos
            # Exactly one, always. A row carrying both would render as a link
            # and copy as a value, which is two tiles wearing one coat.
            mark.url = url or None
            mark.info = None if url else (info or None)
            if mark.id is not None:
                kept_marks.add(mark.id)
            session.flush()
            kept_marks.add(mark.id)

    for mark_id, mark in existing_marks.items():
        if mark_id not in kept_marks:
            session.delete(mark)
    for cat_id, cat in existing_cats.items():
        if cat_id not in kept_cats:
            session.delete(cat)   # cascades to its bookmarks


# ------------------------------------------------------------------ API CRUD
#
# save_all() above is a whole-tree RECONCILE -- right for the editor, which
# always posts everything it's showing, wrong for an agent that wants to add
# or change one tile without resending every other one. These are the
# single-row equivalents, sharing the same url/info invariant and the same
# "adopt an existing category by name" rule save_all uses.


def _find_category(session: Session, name: str) -> BookmarkCategory | None:
    return session.scalar(
        select(BookmarkCategory).where(func.lower(BookmarkCategory.name) == name.lower())
    )


def _get_or_create_category(session: Session, name: str) -> BookmarkCategory:
    cat = _find_category(session, name)
    if cat is not None:
        return cat
    max_pos = session.scalar(select(func.max(BookmarkCategory.position))) or 0
    cat = BookmarkCategory(name=name, position=max_pos + 1)
    session.add(cat)
    session.flush()
    return cat


def get(session: Session, bookmark_id: int) -> Bookmark | None:
    return session.get(Bookmark, bookmark_id)


def create(
    session: Session, *, category: str, name: str,
    url: str | None = None, info: str | None = None, starred: bool = False,
) -> Bookmark:
    category_name = _clean(category)[:MAX_NAME]
    if not category_name:
        raise ValueError("category is required")
    clean_name = _clean(name)[:MAX_NAME]
    if not clean_name:
        raise ValueError("name is required")
    clean_url = _clean(url)[:MAX_VALUE]
    clean_info = _clean(info)[:MAX_VALUE]
    if bool(clean_url) == bool(clean_info):
        raise ValueError("exactly one of url or info is required")
    if clean_url and not clean_url.lower().startswith(SAFE_SCHEMES):
        raise ValueError("a bookmark has to link to http:// or https://")

    cat = _get_or_create_category(session, category_name)
    max_pos = session.scalar(
        select(func.max(Bookmark.position)).where(Bookmark.category_id == cat.id)
    ) or 0
    mark = Bookmark(
        category_id=cat.id, name=clean_name,
        url=clean_url or None, info=None if clean_url else (clean_info or None),
        starred=bool(starred), position=max_pos + 1,
    )
    session.add(mark)
    session.flush()
    return mark


def update(
    session: Session, mark: Bookmark, *,
    category: str | None = None, name: str | None = None,
    url: str | None = None, info: str | None = None, starred: bool | None = None,
) -> Bookmark:
    if category is not None:
        category_name = _clean(category)[:MAX_NAME]
        if not category_name:
            raise ValueError("category cannot be blank")
        mark.category_id = _get_or_create_category(session, category_name).id

    if url is not None or info is not None:
        new_url = _clean(url) if url is not None else (mark.url or "")
        new_info = _clean(info) if info is not None else (mark.info or "")
        if bool(new_url) == bool(new_info):
            raise ValueError("exactly one of url or info is required")
        if new_url and not new_url.lower().startswith(SAFE_SCHEMES):
            raise ValueError("a bookmark has to link to http:// or https://")
        mark.url = new_url or None
        mark.info = None if new_url else (new_info or None)

    if name is not None:
        clean_name = _clean(name)[:MAX_NAME]
        if not clean_name:
            raise ValueError("name cannot be blank")
        mark.name = clean_name

    if starred is not None:
        mark.starred = bool(starred)

    return mark


def delete(session: Session, mark: Bookmark) -> None:
    session.delete(mark)


# ------------------------------------------------------------------ import
#
# Bringing in a browser's own bookmarks export (Chrome/Firefox/Safari/Edge all
# write the same "Netscape bookmarks" HTML -- a format older than any of them,
# and the one thing every bookmark manager still reads and writes for exactly
# that reason). The shape is a nested `<DL>` of `<DT>` rows: an `<A HREF=...>`
# is a link, an `<H3>` right before a `<DL>` is that DL's folder name. Parsed
# with the stdlib's html.parser rather than a regex -- the same call
# link_preview.py makes about its own head-of-page scrape, for the same
# reason: a hand-rolled regex over somebody else's HTML is a bug waiting in
# the one place that reads it.


class ImportRow(NamedTuple):
    category: str
    name: str
    url: str
    added_at: datetime | None


class ParsedImport(NamedTuple):
    rows: list[ImportRow]
    # Links this parser refused to carry forward -- `javascript:` bookmarklets
    # being the main case a browser export actually contains. Reported as a
    # count in the preview rather than silently dropped, so an import that
    # looks short has somewhere to point.
    dropped: int


class _NetscapeParser(HTMLParser):
    """Walks a Netscape bookmarks export. Folder nesting is tracked with a
    stack of names pushed on `<DL>` and popped on `</DL>`; nested folders join
    with " / " so "Work / Clients" reads as one category rather than a tree
    this app doesn't have. A top-level link -- inside the root `<DL>` with no
    `<H3>` above it -- lands in "Imported", the same bucket a link dropped
    with no category anywhere else in this app ends up in.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[ImportRow] = []
        self.dropped = 0
        self._folders: list[str | None] = []
        self._in_h3 = False
        self._pending_folder: str | None = None
        self._in_a = False
        self._link: dict[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = {name: (value or "") for name, value in attrs}
        if tag == "h3":
            self._in_h3 = True
            self._pending_folder = ""
        elif tag == "dl":
            # A <DL> right after an <H3> is that heading's folder; a <DL> with
            # no heading pending (the very first one, or one <DT> straight
            # after another) is an anonymous scope -- pushed as None so it
            # still balances against its own </DL> without becoming a
            # category called "None".
            self._folders.append((self._pending_folder or "").strip() or None)
            self._pending_folder = None
        elif tag == "a":
            self._in_a = True
            self._link = {"href": found.get("href", ""), "add_date": found.get("add_date", ""), "name": ""}

    def handle_endtag(self, tag: str) -> None:
        if tag == "h3":
            self._in_h3 = False
        elif tag == "dl":
            if self._folders:
                self._folders.pop()
        elif tag == "a":
            self._in_a = False
            if self._link is not None:
                self._finish_link()

    def handle_data(self, data: str) -> None:
        if self._in_h3:
            self._pending_folder = (self._pending_folder or "") + data
        elif self._in_a and self._link is not None:
            self._link["name"] += data

    def _finish_link(self) -> None:
        link, self._link = self._link, None
        url = (link["href"] or "").strip()
        if not url.lower().startswith(SAFE_SCHEMES):
            self.dropped += 1
            return
        name = " ".join(link["name"].split()).strip() or url
        category = " / ".join(f for f in self._folders if f) or "Imported"
        added_at = None
        if link["add_date"]:
            try:
                added_at = datetime.fromtimestamp(int(link["add_date"]), tz=UTC)
            except (ValueError, OSError, OverflowError):
                added_at = None
        self.rows.append(
            ImportRow(category=category[:MAX_NAME], name=name[:MAX_NAME], url=url[:MAX_VALUE], added_at=added_at)
        )


def parse_netscape(html: str) -> ParsedImport:
    parser = _NetscapeParser()
    parser.feed(html)
    return ParsedImport(rows=parser.rows, dropped=parser.dropped)


MAX_IMPORT_BYTES = 5 * 1024 * 1024


class ImportTooLarge(Exception):
    """The uploaded export was bigger than MAX_IMPORT_BYTES."""


async def read_capped_upload(upload: Any, max_bytes: int = MAX_IMPORT_BYTES) -> bytes:
    """Read an UploadFile with a hard ceiling, without the streaming-to-disk
    machinery notes_svc.store_upload_stream needs for attachments that can
    legitimately be gigabytes. A bookmarks export is a few hundred KB of HTML
    at most; the cap exists to refuse an honest mistake (the wrong file
    picked) rather than to defend against a file large enough to need
    streaming."""
    data = bytearray()
    while True:
        chunk = await upload.read(65536)
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > max_bytes:
            raise ImportTooLarge(f"that file is larger than {max_bytes // (1024 * 1024)}MB")
    return bytes(data)


def preview_import(session: Session, rows: list[ImportRow]) -> dict[str, Any]:
    """Counts per category, with duplicates (URL already on the wall, OR
    repeated earlier in this same file) called out separately -- what the
    confirm step's "skip duplicates" checkbox needs a person to actually
    decide about before it does anything.

    `existing` grows as rows are walked, the same way import_rows() below
    does -- two rows in one export sharing a URL are a duplicate of each
    other the second time, not just of whatever was already on the wall,
    so this count matches what confirm actually skips.
    """
    existing = {b.url for b in session.scalars(select(Bookmark).where(Bookmark.url.is_not(None))).all()}
    by_category: dict[str, dict[str, int]] = {}
    duplicates = 0
    for row in rows:
        is_dup = row.url in existing
        if is_dup:
            duplicates += 1
        else:
            existing.add(row.url)
        entry = by_category.setdefault(row.category, {"count": 0, "duplicates": 0})
        entry["count"] += 1
        if is_dup:
            entry["duplicates"] += 1
    return {
        "categories": [
            {"name": name, "count": c["count"], "duplicates": c["duplicates"]}
            for name, c in by_category.items()
        ],
        "total": len(rows),
        "duplicates": duplicates,
    }


def import_rows(session: Session, rows: list[ImportRow], *, skip_duplicates: bool = True) -> dict[str, int]:
    """Files every row, creating whatever category it names (case-insensitive
    match to an existing one, same rule save_all() and create() use). Not a
    reconcile like save_all() -- an import only ever adds, never deletes what
    was already on the wall.

    Icons are deliberately NOT fetched here: `icon`/`icon_checked_at` are left
    at their defaults, so a freshly imported row is picked up by the next
    housekeeping tick like any other iconless bookmark, rather than this
    request blocking on however many network round-trips the import just
    created.
    """
    existing = {b.url for b in session.scalars(select(Bookmark).where(Bookmark.url.is_not(None))).all()}
    imported = 0
    skipped = 0
    for row in rows:
        if skip_duplicates and row.url in existing:
            skipped += 1
            continue
        cat = _get_or_create_category(session, row.category or "Imported")
        max_pos = session.scalar(
            select(func.max(Bookmark.position)).where(Bookmark.category_id == cat.id)
        ) or 0
        mark = Bookmark(
            category_id=cat.id,
            name=row.name or row.url,
            url=row.url,
            position=max_pos + 1,
            created_at=row.added_at or utcnow(),
        )
        session.add(mark)
        existing.add(row.url)
        imported += 1
    session.flush()
    return {"imported": imported, "skipped": skipped}


# -------------------------------------------------------------------- icons
#
# A daemon-tick job, not a page-render one -- see link_preview.py's own module
# note for why fetching a URL somebody else chose is a security question, not
# just a slow one. Every candidate goes through link_preview.check_url before
# a byte is requested, the same SSRF guard notes' link previews use, because a
# bookmark's `url` is exactly as untrusted: it can be written over the API by
# an agent, not just typed in by the owner.

ICON_SUBDIR = "icons"
MAX_ICON_BYTES = 64 * 1024
ICON_TIMEOUT_SECONDS = 3.0
# How long a failed (or simply absent -- most sites have no /favicon.ico AND
# no <link rel=icon>) fetch is left alone before the tick tries again. Not
# "forever": a site that grows a favicon later is worth noticing eventually,
# and it costs nothing to check once a day.
ICON_RETRY_HOURS = 24
# Per hour, per the brief -- twenty checked HTTP requests an hour is nothing
# to this box and everything to not hammering twenty different sites' favicon
# endpoints in the same second the tick wakes up.
ICON_BATCH_LIMIT = 20

ICON_TYPES = {
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    # No SVG here either -- see link_preview.ALLOWED_IMAGE_TYPES's own note:
    # it is a document that can carry script, not a picture.
}

# Same "token + one extension" shape link_preview.py's own _SAFE_NAME checks --
# duplicated rather than imported so this module doesn't reach into another
# module's private name for a two-line regex.
_ICON_SAFE_NAME = re.compile(r"^[A-Za-z0-9_-]{8,64}\.[a-zA-Z0-9]{1,12}$")


def icon_dir() -> str:
    path = os.path.join(link_preview_svc.preview_dir(), ICON_SUBDIR)
    os.makedirs(path, exist_ok=True)
    return path


def icon_path(filename: str) -> str | None:
    """Resolve a cached icon for serving -- same double-check image_path() in
    link_preview.py uses: the name is pattern-checked AND the resolved path
    has to still be inside the icon directory."""
    if not filename or not _ICON_SAFE_NAME.match(filename):
        return None
    base = os.path.realpath(icon_dir())
    path = os.path.realpath(os.path.join(base, filename))
    if os.path.commonpath([base, path]) != base or not os.path.isfile(path):
        return None
    return path


class _IconLinkParser(HTMLParser):
    """Pulls `<link rel="icon"|"shortcut icon" href=...>` out of a page's
    `<head>`, the fallback for a site that doesn't answer /favicon.ico or
    /favicon.png but does say where its icon lives."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.href: str | None = None
        self._done = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._done:
            return
        if tag == "body":
            self._done = True
            return
        if tag != "link" or self.href:
            return
        found = {name: (value or "") for name, value in attrs}
        rel = found.get("rel", "").lower()
        if "icon" in rel.split() and found.get("href"):
            self.href = found["href"]


def _checked_get(client: httpx.Client, url: str, *, max_bytes: int) -> httpx.Response | None:
    """One checked GET, following redirects by hand so every hop passes
    check_url -- the same shape link_preview._get() uses, kept separate
    rather than imported because that one is written to return the body
    alongside the response and this one only ever wants a capped `.content`."""
    seen = 0
    while True:
        try:
            link_preview_svc.check_url(url)
        except link_preview_svc.PreviewRefused as exc:
            log.info("icon fetch refused for %s: %s", url, exc)
            return None
        try:
            with client.stream("GET", url, follow_redirects=False) as response:
                if response.is_redirect:
                    seen += 1
                    if seen > link_preview_svc.MAX_REDIRECTS:
                        return None
                    location = response.headers.get("location", "")
                    if not location:
                        return None
                    url = urljoin(url, location)
                    continue
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) >= max_bytes:
                        break
                return httpx.Response(
                    response.status_code, headers=response.headers, content=bytes(body[:max_bytes]),
                )
        except httpx.HTTPError:
            return None
        except link_preview_svc.PreviewRefused as exc:
            # The pinned transport re-resolves at connect time and refuses
            # there too (a rebinding answer, or no answer at all). One bad
            # bookmark is a failed fetch, not the end of the hourly sweep.
            log.info("icon fetch refused at connect for %s: %s", url, exc)
            return None


def _icon_from_response(response: httpx.Response | None) -> tuple[bytes, str] | None:
    if response is None or response.status_code != 200 or not response.content:
        return None
    content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
    extension = ICON_TYPES.get(content_type)
    if not extension:
        return None
    return response.content, extension


def _fetch_icon(client: httpx.Client, page_url: str) -> tuple[bytes, str] | None:
    """/favicon.ico, then /favicon.png, then whatever `<link rel=icon>` the
    page's own head names. First one that answers with an allowed image type
    wins."""
    parsed = urlparse(page_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    origin = f"{parsed.scheme}://{parsed.netloc}"

    for path in ("/favicon.ico", "/favicon.png"):
        found = _icon_from_response(_checked_get(client, origin + path, max_bytes=MAX_ICON_BYTES))
        if found:
            return found

    page = _checked_get(client, page_url, max_bytes=MAX_ICON_BYTES)
    if page is None or page.status_code != 200:
        return None
    head_parser = _IconLinkParser()
    try:
        head_parser.feed(page.content.decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001 -- a malformed head must not break the tick
        return None
    if not head_parser.href:
        return None
    return _icon_from_response(_checked_get(client, urljoin(page_url, head_parser.href), max_bytes=MAX_ICON_BYTES))


def icons_enabled(session: Session) -> bool:
    row = session.get(KVSetting, "bookmark_icons_enabled")
    return bool(row.value) if row is not None else True  # on by default, per the brief


def set_icons_enabled(session: Session, on: bool) -> None:
    row = session.get(KVSetting, "bookmark_icons_enabled")
    if row is None:
        # autoflush is off (see db.py) -- a row added earlier in this same
        # transaction is still only in session.new, same reasoning
        # api_keys.py::_set_kv spells out for its own toggle.
        row = next(
            (o for o in session.new if isinstance(o, KVSetting) and o.key == "bookmark_icons_enabled"), None,
        )
    if row is None:
        session.add(KVSetting(key="bookmark_icons_enabled", value=bool(on), updated_at=utcnow()))
    else:
        row.value = bool(on)
        row.updated_at = utcnow()


def fetch_icons_tick(session: Session) -> int:
    """Fetch up to ICON_BATCH_LIMIT missing favicons. Called from
    notes_svc.housekeeping_tick once an hour -- never from a page render (see
    this module's own note above) and never more than the setting allows.

    A bookmark already carrying an icon is never revisited; one that failed
    (or simply has none) waits out ICON_RETRY_HOURS before it's tried again,
    which is what `icon_checked_at` is for on every row this touches, hit or
    miss.

    Does not commit -- same shape as every other sweep housekeeping_tick
    calls; the caller commits once, after all of them.
    """
    if not icons_enabled(session):
        return 0
    retry_before = utcnow() - timedelta(hours=ICON_RETRY_HOURS)
    candidates = session.scalars(
        select(Bookmark)
        .where(Bookmark.url.is_not(None))
        .where(Bookmark.icon.is_(None))
        .where(or_(Bookmark.icon_checked_at.is_(None), Bookmark.icon_checked_at < retry_before))
        .order_by(Bookmark.icon_checked_at.is_(None).desc(), Bookmark.icon_checked_at.asc())
        .limit(ICON_BATCH_LIMIT)
    ).all()
    if not candidates:
        return 0

    fetched = 0
    headers = {"User-Agent": link_preview_svc.USER_AGENT}
    with link_preview_svc.make_client(headers=headers, timeout=ICON_TIMEOUT_SECONDS) as client:
        for mark in candidates:
            mark.icon_checked_at = utcnow()
            found = _fetch_icon(client, mark.url) if mark.url else None
            if not found:
                continue
            data, extension = found
            filename = f"{secrets.token_urlsafe(16)}{extension}"
            with open(os.path.join(icon_dir(), filename), "wb") as fh:
                fh.write(data)
            mark.icon = filename
            fetched += 1
    return fetched
