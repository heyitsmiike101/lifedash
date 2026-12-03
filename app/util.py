"""Small shared helpers with no dependencies on app internals."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo
from typing import Any
from urllib.parse import quote


def ensure_utc(dt: datetime) -> datetime:
    """SQLite has no native timezone-aware storage: a datetime written
    tz-aware comes back naive after a round trip through the DB. We only ever
    write UTC, so a naive value just needs the label restored, not a real
    conversion. Any code doing arithmetic on a datetime that might have come
    from a fresh SELECT (not the same in-memory object it was created on)
    should pass it through this first -- hit twice already (scoring's
    freshness component, weather's cache-age check) before being pulled out
    into one place.
    """
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


# glibc's "no zero padding" strftime extension, by hand. `%-I` and `%-d` render
# fine in the Linux container and raise "ValueError: Invalid format string" on
# Windows -- which meant the suite could not be run on the machine this project
# is actually developed on, only inside Docker. Substituting the number in
# before strftime gives byte-identical output on both.
_NO_PAD = {
    "%-d": lambda dt: str(dt.day),
    "%-m": lambda dt: str(dt.month),
    "%-H": lambda dt: str(dt.hour),
    "%-I": lambda dt: str(dt.hour % 12 or 12),
    "%-M": lambda dt: str(dt.minute),
    "%-S": lambda dt: str(dt.second),
    "%-j": lambda dt: str(dt.timetuple().tm_yday),
}


def strftime(dt: datetime, fmt: str) -> str:
    """``dt.strftime(fmt)``, with glibc-only ``%-x`` directives made portable."""
    for token, value in _NO_PAD.items():
        if token in fmt:
            fmt = fmt.replace(token, value(dt))
    return dt.strftime(fmt)


def canonical_hash(payload: Any) -> str:
    """Stable hash of a JSON-able structure.

    Used for ``search_query.params_hash`` so that re-proposing an identical query
    collides with the existing row instead of creating a duplicate lineage.
    Sorted keys + tight separators make it order-insensitive.
    """
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def slugify(value: str, max_len: int = 64) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return value[:max_len] or "item"


_PRICE_BUCKETS = (2500, 10000, 50000, 250000)


def dedupe_key(source: str, title: str, price_cents: int | None) -> str:
    """Catch relists: same item, new external_id, next week.

    Title is aggressively normalized (case, punctuation, stopwords-ish noise) and
    price is bucketed so a $5 haggle doesn't read as a different item.
    """
    norm = re.sub(r"[^a-z0-9 ]+", " ", title.lower())
    norm = re.sub(r"\b(obo|new|used|like|great|excellent|condition|for|sale)\b", " ", norm)
    norm = " ".join(sorted(set(norm.split())))[:120]

    if price_cents is None:
        bucket = "na"
    else:
        step = next((b for b in _PRICE_BUCKETS if price_cents <= b * 20), _PRICE_BUCKETS[-1])
        bucket = str(price_cents // step)
    return f"{source}|{norm}|{bucket}"


# The set a `filename=` may contain after stripping. Deliberately narrow: this
# is what goes inside the quoted form that every browser has understood since
# forever, and the real name travels in `filename*` alongside it.
_HEADER_SAFE = re.compile(r"[^A-Za-z0-9._ ()\[\]+,'@&-]")


def content_disposition(
    original_name: str | None, *, inline: bool = True, fallback: str | None = None
) -> str | None:
    """A ``Content-Disposition`` naming a download, or None if there is no name.

    Two encodings on purpose, per RFC 6266: a stripped-to-ASCII ``filename=``
    that every browser has always understood, and a percent-encoded
    ``filename*=`` carrying the real name, accents and all. A browser that
    knows ``filename*`` prefers it; one that doesn't still gets something
    readable rather than a random token.

    The name arrives from an upload or off a NAS, so it is neither trusted nor
    repaired beyond what a header can hold. Two rules do the work:

    * A name is not a path. Everything up to the last ``/`` or ``\\`` is
      dropped, so ``C:\\Users\\alex\\report.pdf`` and ``../../etc/passwd``
      name ``report.pdf`` and ``passwd`` -- and a traversal attempt cannot
      reach the header at all.
    * A control character is dropped, never substituted. A bare newline in a
      header value is a second header, and "sanitised into an underscore" is a
      guess about intent where there is nothing to guess: no filename contains
      a line break on purpose.

    `inline` decides the disposition type, and the default is deliberate: an
    image pasted into a note has to keep RENDERING in the page, and `inline`
    still supplies the name a Save As uses. Pass ``inline=False`` for something
    that is only ever a download.
    """
    name = (original_name or "").strip()
    # Path first, controls second: a name of "evil\n/x.pdf" must not have its
    # newline survive by hiding in a segment that gets dropped later.
    name = re.split(r"[/\\]", name)[-1]
    name = "".join(ch for ch in name if ch >= " " and ch != "\x7f")
    # "." and ".." name a directory, not a file, and quoting either produces a
    # header that says nothing.
    if name in {"", ".", ".."}:
        name = (fallback or "").strip()
        if not name:
            return None
    name = name[:255]

    ascii_name = _HEADER_SAFE.sub("_", name).strip() or "download"
    encoded = quote(name, safe="")
    kind = "inline" if inline else "attachment"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


def local_today(tz: str | None = None) -> date:
    """Today's date where the owner lives, not where the server's clock is. Every
    "is this due today" comparison goes through here: the DB stores UTC, and
    at 11pm Eastern utcnow().date() is already tomorrow -- which made an item
    due tomorrow read "Today" on the homepage. Imported lazily from config so
    util stays import-light."""
    from app.config import settings
    return datetime.now(ZoneInfo(tz or settings.tz)).date()

