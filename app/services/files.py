"""The Files page's own state: where the NAS is, and which folders are pinned.

Everything here is KVSetting rows, the same way home location is. Two rows and
not one, deliberately: the connection details are handed straight to a template,
and the password ciphertext lives somewhere a template context can never reach
it by accident.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import time
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.models import KVSetting, utcnow
from app.services import nas
from app.services import secrets as secrets_svc

log = logging.getLogger("lifedash.files")

CONFIG_KEY = "nas_smb"
SECRET_KEY = "nas_smb_secret"
SHORTCUTS_KEY = "files_shortcuts"

MAX_SHORTCUTS = 12


def _get(session: Session, key: str, default: Any = None) -> Any:
    row = session.get(KVSetting, key)
    return row.value if row is not None else default


def _set(session: Session, key: str, value: Any) -> None:
    row = session.get(KVSetting, key)
    if row is None:
        session.add(KVSetting(key=key, value=value, updated_at=utcnow()))
        # Flushed rather than left pending, because session.get() looks in the
        # identity map and a pending INSERT isn't in it yet: two writes to the
        # same key before a commit would otherwise both add, and the second
        # would fail the primary key on the way out.
        session.flush()
    else:
        row.value = value
        row.updated_at = utcnow()


# ------------------------------------------------------------------- config


def raw_config(session: Session) -> dict[str, Any]:
    return dict(_get(session, CONFIG_KEY, {}) or {})


def _entries(session: Session) -> list[dict[str, Any]]:
    return [dict(e) for e in (raw_config(session).get("hosts") or []) if isinstance(e, dict)]


def _tokens(session: Session) -> dict[str, str]:
    return dict((_get(session, SECRET_KEY, {}) or {}).get("tokens") or {})


def has_password(session: Session, entry_id: str) -> bool:
    return bool(_tokens(session).get(entry_id))


def load_config(session: Session) -> list[nas.NasConfig]:
    """Every configured host, in order, ready for the NAS layer.

    A password that no longer decrypts (a rotated or lost key) comes back as an
    empty string rather than as an exception. That host then fails with
    "refused those credentials", Settings shows its password as unset -- the
    honest state -- and re-typing it is the whole recovery. One host in that
    condition says nothing about the others.
    """
    tokens = _tokens(session)
    out: list[nas.NasConfig] = []
    for entry in _entries(session):
        host, share = str(entry.get("host") or ""), str(entry.get("share") or "")
        entry_id = str(entry.get("id") or "")
        if not host or not share or not entry_id:
            continue
        out.append(nas.NasConfig(
            host=host,
            share=share,
            root=str(entry.get("root") or ""),
            username=str(entry.get("username") or ""),
            password=secrets_svc.decrypt(tokens.get(entry_id)) or "",
            domain=str(entry.get("domain") or ""),
            port=int(entry.get("port") or 445),
            entry_id=entry_id,
            name=str(entry.get("name") or ""),
        ))
    return out


def apply_config(session: Session) -> list[nas.NasConfig]:
    """Point the NAS layer at whatever is currently stored, and return it.

    Called at the top of every Files request. configure() compares by value and
    no-ops when nothing changed, so this is cheap; it exists so a password
    edited in another tab takes effect on the next request rather than on the
    next restart.
    """
    cfgs = load_config(session)
    nas.configure(cfgs)
    return cfgs


def apply_host(session: Session, ident: str | None) -> str | None:
    """Choose the NAS for this request, after apply_config has run.

    Returns the entry id actually in use, or None when none was named and the
    default stands. An unknown name raises out of nas.use_host rather than
    being ignored -- a Files route that quietly answered from the wrong box
    would be indistinguishable from the NAS misbehaving.
    """
    return nas.use_host(ident)


def _next_id(entries: list[dict[str, Any]]) -> str:
    used = {str(e.get("id") or "") for e in entries}
    n = 1
    while f"h{n}" in used:
        n += 1
    return f"h{n}"


def save_host(
    session: Session, *, entry_id: str = "", name: str = "", host: str, share: str,
    root: str = "", username: str = "", domain: str = "", port: int = 445,
    default_path: str = "", password: str | None = None,
    clear_password: bool = False,
) -> str:
    """Add a host, or edit one in place. Returns its id.

    Blank password means "keep the one already saved" -- the form never receives
    the stored value, so blank cannot mean "set it to empty".
    """
    host, share = host.strip(), share.strip().strip("\\/")
    if not host:
        raise ValueError("a NAS needs a hostname or IP address")
    if not share:
        raise ValueError("a NAS needs a share name")

    entries = _entries(session)
    label = (name or "").strip() or host
    if any(
        str(e.get("id")) != entry_id and (str(e.get("name") or "") or str(e.get("host") or "")) == label
        for e in entries
    ):
        raise ValueError(f"there is already a NAS called '{label}' -- give this one another name")

    record = {
        "id": entry_id or _next_id(entries),
        "name": label,
        "host": host,
        "share": share,
        "root": nas.normalize_rel(root),
        "username": username.strip(),
        "domain": domain.strip(),
        "port": int(port or 445),
        "default_path": nas.normalize_rel(default_path),
    }
    for i, existing in enumerate(entries):
        if str(existing.get("id")) == record["id"]:
            entries[i] = record
            break
    else:
        entries.append(record)
    _set(session, CONFIG_KEY, {"v": 2, "hosts": entries})

    tokens = _tokens(session)
    if clear_password:
        tokens.pop(record["id"], None)
    elif password:
        token = secrets_svc.encrypt(password)
        if token is None:
            raise ValueError(
                "no encryption key is available, so a password can't be stored"
            )
        tokens[record["id"]] = token
    _set(session, SECRET_KEY, {"v": 2, "tokens": tokens})
    return record["id"]


def delete_host(session: Session, entry_id: str) -> None:
    """Forget a NAS, and its password with it.

    Shortcuts pointing at it are left alone: they carry the entry id, and an id
    is never reused, so a stale one resolves to nothing and falls back to the
    default rather than silently opening the same path on a different box.
    """
    entries = [e for e in _entries(session) if str(e.get("id")) != entry_id]
    _set(session, CONFIG_KEY, {"v": 2, "hosts": entries})
    tokens = _tokens(session)
    if tokens.pop(entry_id, None) is not None:
        _set(session, SECRET_KEY, {"v": 2, "tokens": tokens})


def default_path(session: Session, entry_id: str | None = None) -> str:
    """The folder a host opens on. Each has its own."""
    entry_id = entry_id or nas.active_entry_id()
    for entry in _entries(session):
        if str(entry.get("id")) == entry_id:
            return nas.normalize_rel(entry.get("default_path") or "")
    return ""


def settings_view(session: Session) -> dict[str, Any]:
    """What the Settings template is allowed to see. Never a token."""
    tokens = _tokens(session)
    hosts = []
    for entry in _entries(session):
        entry_id = str(entry.get("id") or "")
        hosts.append({
            "id": entry_id,
            "name": str(entry.get("name") or "") or str(entry.get("host") or ""),
            "host": entry.get("host", ""),
            "share": entry.get("share", ""),
            "root": entry.get("root", ""),
            "username": entry.get("username", ""),
            "domain": entry.get("domain", ""),
            "port": entry.get("port", 445),
            "default_path": entry.get("default_path", ""),
            "password_set": bool(tokens.get(entry_id)),
        })
    return {
        "hosts": hosts,
        "secrets_available": secrets_svc.available(),
        "configured": bool(hosts),
    }


# ---------------------------------------------------------------- shortcuts


def shortcuts(session: Session) -> list[dict[str, str]]:
    """Pinned folders. Each carries the host it is on.

    A row written before there was more than one host has no `host` key, which
    reads as the default -- the only NAS that existed when it was pinned, and
    still the one it meant.
    """
    out: list[dict[str, str]] = []
    for item in _get(session, SHORTCUTS_KEY, []) or []:
        try:
            path = nas.normalize_rel(str(item.get("path", "")))
        except nas.NasPathError:
            continue  # a bad row is dropped rather than crashing the page
        label = str(item.get("label") or "").strip() or (path.rsplit("/", 1)[-1] or "NAS")
        out.append({
            "label": label[:40],
            "path": path,
            "host": str(item.get("host") or "") or (nas.default_entry_id() or ""),
        })
    return out


def _same(item: dict[str, str], path: str, host: str) -> bool:
    """Two pins are the same pin only if they are the same folder on the same
    box -- /Photos on two different NASes are two different folders."""
    return item["path"] == path and item.get("host", "") == host


def add_shortcut(
    session: Session, *, path: str, label: str = "", host: str = "",
) -> list[dict[str, str]]:
    path = nas.normalize_rel(path)
    host = host or nas.active_entry_id() or ""
    current = shortcuts(session)
    if any(_same(s, path, host) for s in current):
        return current
    if len(current) >= MAX_SHORTCUTS:
        raise ValueError(f"that's the {MAX_SHORTCUTS}-shortcut limit -- unpin one first")
    label = (label or "").strip() or (path.rsplit("/", 1)[-1] or "NAS")
    current.append({"label": label[:40], "path": path, "host": host})
    _set(session, SHORTCUTS_KEY, current)
    return current


def rename_shortcut(
    session: Session, *, path: str, label: str, host: str = "",
) -> list[dict[str, str]]:
    """Give a pinned folder a readable name.

    The path is what the shortcut POINTS at and never changes here -- renaming
    a shortcut must not move or rename anything on the NAS, and keeping those
    two operations in different functions is how that stays true.
    """
    path = nas.normalize_rel(path)
    host = host or nas.active_entry_id() or ""
    label = (label or "").strip()[:40]
    current = shortcuts(session)
    for item in current:
        if _same(item, path, host):
            # An emptied label falls back to the folder's own name rather than
            # leaving a nameless chip nobody can identify.
            item["label"] = label or (path.rsplit("/", 1)[-1] or "NAS")
    _set(session, SHORTCUTS_KEY, current)
    return current


def remove_shortcut(session: Session, path: str, host: str = "") -> list[dict[str, str]]:
    path = nas.normalize_rel(path)
    host = host or nas.active_entry_id() or ""
    current = [s for s in shortcuts(session) if not _same(s, path, host)]
    _set(session, SHORTCUTS_KEY, current)
    return current


# ---------------------------------------------------------------- thumbnails
#
# Grid view for an image, and the 24px icon-column thumb in list view, both
# want a small JPEG rather than the original file -- a folder of 40 phone
# photos at their real resolution would be tens of megabytes of images to
# load for one screen of tiles. Generated from the SMB stream and cached on
# the data volume, same shape as notes.py's media_dir(): a subfolder next to
# the sqlite file, created on first use rather than baked into the image so
# `docker run -v` can point it wherever the rest of the data lives.

THUMB_DIRNAME = "thumbs"

# Comfortably past any phone photo or scanned document this feature is meant
# for, and small enough that reading one whole into memory to decode it never
# threatens a single-worker process the way a multi-gigabyte video someone
# renamed to .png would. Checked against stat() BEFORE a single byte is
# read -- see make_thumbnail's own comment -- which is what keeps this a
# real cap rather than a promise the code doesn't enforce.
MAX_THUMB_SOURCE_BYTES = 25 * 1024 * 1024

# Mirrors the note-asset and NAS-trash retention shape: opportunistic sweeps
# on page load rather than a cron this app doesn't run. A thumbnail earns a
# NEW cache entry the moment its source file changes (the cache key below
# folds in size and mtime), so this purge is only ever cleaning up entries
# for files that were deleted, renamed, or re-thumbnailed at another size --
# never a thumbnail still in use.
THUMB_MAX_AGE_DAYS = 30


def thumbs_dir() -> str:
    path = os.path.join(os.path.dirname(os.path.abspath(settings.db_path)), THUMB_DIRNAME)
    os.makedirs(path, exist_ok=True)
    return path


def _thumb_cache_name(host_id: str, rel: str, mtime: float, byte_size: int, size: int) -> str:
    """sha1(host|path|mtime|size|requested-size) -- the requested size is
    folded in too because a 24px list-view thumb and a 160px grid tile are
    different JPEGs for the same file, not the same one at two <img> widths;
    caching them under one key would mean whichever view rendered first wins
    and the other gets its scaled-down (or scaled-UP and blurry) leftovers.
    """
    key = f"{host_id}|{rel}|{mtime}|{byte_size}|{size}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest() + ".jpg"


def make_thumbnail(host_id: str, rel: str, *, size: int = 160) -> bytes | None:
    """A downscaled JPEG for one image file on the NAS, or None to mean "serve
    the generic icon instead" -- not an image extension this app decodes, too
    large to be worth reading, or bytes that don't decode as one of these
    (a renamed file, a truncated upload, a scanner that lied about its own
    format).

    Read-only shares still get thumbnails: nothing here writes to the NAS,
    only to this app's own cache directory, so the share's write permission
    has no bearing on whether a thumbnail can be made.
    """
    entry = nas.stat(rel)   # raises NasError; the caller translates it
    if entry.is_dir or not entry.is_image:
        return None
    if entry.size is not None and entry.size > MAX_THUMB_SOURCE_BYTES:
        return None

    mtime = entry.modified.timestamp() if entry.modified else 0.0
    cache_name = _thumb_cache_name(host_id, entry.rel_path, mtime, entry.size or 0, size)
    cache_path = os.path.join(thumbs_dir(), cache_name)
    try:
        with open(cache_path, "rb") as fh:
            return fh.read()
    except OSError:
        pass   # not cached yet (or the cache dir was cleared) -- build it below

    # Read via the streaming iterator with our own hard stop, exactly the
    # pattern /ui/files/preview already uses for its own size cap: entry.size
    # is what the NAS reported a moment ago, not a guarantee about what
    # arrives, so the cap is enforced on the bytes actually read too.
    chunks: list[bytes] = []
    total = 0
    for chunk in nas.iter_read(entry.rel_path):
        total += len(chunk)
        if total > MAX_THUMB_SOURCE_BYTES:
            return None
        chunks.append(chunk)

    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(b"".join(chunks))) as img:
            img = img.convert("RGB")   # drops any alpha/palette -- JPEG has neither
            img.thumbnail((size, size))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=82)
            data = out.getvalue()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        log.info("couldn't make a thumbnail for %s: %s", rel, exc)
        return None

    # Write-then-rename so a request that reads the cache file while another
    # is still building it never sees a partial JPEG -- os.replace is atomic
    # on both POSIX and Windows, unlike writing cache_path directly.
    tmp_path = f"{cache_path}.{os.getpid()}.tmp"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, cache_path)
    except OSError as exc:
        log.warning("couldn't cache a thumbnail for %s: %s", rel, exc)
        try:
            os.remove(tmp_path)
        except OSError:
            pass
    return data


def purge_old_thumbnails(days: int = THUMB_MAX_AGE_DAYS) -> int:
    """Delete cached thumbnail files older than `days`. Never raises: a stale
    cache directory is not worth failing the Files page over, the same rule
    every other opportunistic sweep here follows."""
    cutoff = time.time() - days * 86400
    removed = 0
    try:
        names = os.listdir(thumbs_dir())
    except OSError:
        return 0
    for name in names:
        path = os.path.join(thumbs_dir(), name)
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            continue
    return removed
