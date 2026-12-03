"""Named, scoped API keys.

Replaces `settings.api_token` (`LIFEDASH_API_TOKEN`), which `/api-docs`
documented as enforced and which nothing in the code actually checked -- any
bearer, or none at all, got through. A key here is bound to an Actor (who it
speaks as), carries a scope per resource, and is shown in plaintext exactly
once, at creation; only its sha256 is ever stored.

`LIFEDASH_API_TOKEN` still works for one more release (see `verify()`), so an
existing deploy that set it doesn't wake up locked out.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.models import Actor, ApiKey, KVSetting, utcnow
from app.services import actors as actors_svc
from app.util import ensure_utc

# A resource not in this tuple is a typo, not a new feature --
# normalize_scopes() refuses it rather than silently storing it. An existing
# key's `scopes` JSON simply has no "projects" key until it's edited --
# allows() treats a missing key the same as an explicit None (no access), so
# adding a resource here never grants anything to a key that predates it.
RESOURCES = ("notes", "bookmarks", "posts", "projects", "lists")

_ACCESS_VALUES = ("r", "w", "rw", None)

# How often a key's last-used clock actually moves. A key firing on every
# poll (weather refresh, a check-in loop) would otherwise write the row on
# every single request; once a minute is plenty to answer "is this still
# being used" without turning every read into a write.
_LAST_USED_RESOLUTION_S = 60


class _LegacyKey:
    """What `verify()` returns for the old env-var token: full scope on every
    resource, bound to no Actor (there is no identity behind a shared secret
    that predates Actors existing at all). Never added to a session -- it is
    a stand-in, not a row."""

    id = None
    name = "legacy LIFEDASH_API_TOKEN"
    prefix = "legacy"
    actor = None
    revoked_at = None
    last_used_at = None

    def __init__(self) -> None:
        self.scopes = {resource: "rw" for resource in RESOURCES}


_LEGACY_KEY = _LegacyKey()


def normalize_scopes(raw: Any) -> dict[str, str | None]:
    """Validates and fills in a scopes dict: every resource in RESOURCES ends
    up a key, with a value of "r", "w", "rw" or None (no access). Raises
    ValueError naming the offending resource or value, same convention as
    services/bookmarks.py's save_all."""
    if not isinstance(raw, dict):
        raise ValueError("scopes must be an object")
    out: dict[str, str | None] = {resource: None for resource in RESOURCES}
    for key, value in raw.items():
        if key not in RESOURCES:
            raise ValueError(f"unknown resource '{key}'")
        if value not in _ACCESS_VALUES:
            raise ValueError(f"scope for '{key}' must be 'r', 'w', 'rw' or null")
        out[key] = value
    return out


def create_key(
    session: Session, *, name: str, actor: Actor, scopes: Any
) -> tuple[ApiKey, str]:
    """Mints a key. Returns (row, plaintext) -- the plaintext is never
    recoverable again after this call returns, so the caller must show it now
    or lose it.

    Creating the FIRST key in the whole database flips BOTH
    `api_require_key_for_reads` and `api_require_key_for_writes` on: an
    install that has never made a key has nothing to authenticate a read or a
    write against, so both stay open until there is at least one key that
    could plausibly hold one. Revoking that key later never flips either
    toggle back off (see revoke() below) -- the write lock this slice hardens
    is exactly "a key existed once, so writes stay closed until a person says
    otherwise in Settings", not "writes are open again the instant the last
    key is gone".

    ONE ACTIVE KEY PER ACTOR (v1.41): minting revokes whatever active key(s)
    the actor already held, in this same transaction, so a "regenerate" is
    one call (rotate_key() below) and an identity is never reachable through
    two credentials at once. The key that just stopped working keeps its row
    for one rotation -- name, prefix and last-used are the "this stopped on
    such-and-such a date" history revoke() has always left behind -- and any
    OLDER revoked rows of the same actor are deleted here, which is where the
    old "Delete all revoked" chore went: at most one dead key ever lingers
    per actor, and it goes the next time that actor's key turns over. The
    write-enforcement toggle is unaffected by that deletion (the new active
    row keeps the ApiKey count above zero for require_key_for_writes' own
    pre-toggle fallback), so nothing here can reopen an API by accident.
    """
    normalized = normalize_scopes(scopes)
    is_first_key = session.scalar(select(func.count()).select_from(ApiKey)) == 0

    for old in session.scalars(select(ApiKey).where(ApiKey.actor_id == actor.id)).all():
        if old.revoked_at is None:
            revoke(session, old)
        else:
            session.delete(old)

    plaintext = "ldk_" + secrets.token_urlsafe(24)
    random_part = plaintext[len("ldk_"):]
    prefix = "ldk_" + random_part[:8]
    key_hash = hashlib.sha256(plaintext.encode("utf-8")).hexdigest()

    key = ApiKey(
        actor_id=actor.id,
        name=(name or "").strip()[:120] or "unnamed key",
        prefix=prefix,
        key_hash=key_hash,
        scopes=normalized,
    )
    session.add(key)
    session.flush()

    if is_first_key:
        _set_kv(session, "api_require_key_for_reads", True)
        _set_kv(session, "api_require_key_for_writes", True)

    return key, plaintext


def _set_kv(session: Session, key: str, value: Any) -> None:
    row = session.get(KVSetting, key)
    if row is None:
        # autoflush is off (see db.py), so a row added earlier in this same
        # transaction is still only in session.new and session.get() cannot
        # see it -- two toggles set before a flush used to become two INSERTs
        # for one primary key.
        row = next(
            (o for o in session.new if isinstance(o, KVSetting) and o.key == key), None,
        )
    if row is None:
        session.add(KVSetting(key=key, value=value, updated_at=utcnow()))
    else:
        row.value = value
        row.updated_at = utcnow()


def require_key_for_reads(session: Session) -> bool:
    row = session.get(KVSetting, "api_require_key_for_reads")
    return bool(row.value) if row is not None else False


def set_require_key_for_reads(session: Session, on: bool) -> None:
    _set_kv(session, "api_require_key_for_reads", bool(on))


def require_key_for_writes(session: Session) -> bool:
    """The persistent half of write enforcement: once ON (always, the moment
    the first key is created -- see create_key above), stays on even after
    every key is revoked, until a person turns it back off here. Before this
    slice, revoking your only key silently reopened writes the instant
    `any_active_key` in app/auth.py::require_scope went false; this toggle is
    what makes that reopening a decision instead of an accident."""
    row = session.get(KVSetting, "api_require_key_for_writes")
    if row is not None:
        return bool(row.value)
    # No row at all means an install whose keys predate this toggle (v1.30-1.33
    # minted keys without ever writing it). For them the honest default is "a
    # key has existed here, so writes are meant to be protected" -- otherwise
    # revoking the last of those older keys would reopen the API exactly the
    # way this toggle exists to prevent. A fresh install with no key rows
    # stays open, as documented.
    return bool(session.scalar(select(func.count()).select_from(ApiKey)))


def set_require_key_for_writes(session: Session, on: bool) -> None:
    _set_kv(session, "api_require_key_for_writes", bool(on))


def verify(session: Session, bearer: str | None) -> ApiKey | _LegacyKey | None:
    """The bearer from an `Authorization: Bearer …` header, or None if it
    doesn't name a live key. Constant-time compare against every active key's
    hash (there are never many), so a timing attack can't narrow down a
    prefix match. Updates `last_used_at`, at most once a minute, on a hit."""
    if not bearer:
        return None

    # Legacy: kept for one release so a deploy that set LIFEDASH_API_TOKEN
    # doesn't wake up locked out. Checked with the same constant-time compare.
    if settings.api_token and hmac.compare_digest(bearer, settings.api_token):
        return _LEGACY_KEY

    computed = hashlib.sha256(bearer.encode("utf-8")).hexdigest()
    match: ApiKey | None = None
    for row in session.scalars(select(ApiKey).where(ApiKey.revoked_at.is_(None))).all():
        if hmac.compare_digest(row.key_hash, computed):
            match = row
            break
    if match is None:
        return None

    now = utcnow()
    if match.last_used_at is None or (
        now - ensure_utc(match.last_used_at)
    ).total_seconds() >= _LAST_USED_RESOLUTION_S:
        match.last_used_at = now

    return match


def revoke(session: Session, key: ApiKey) -> None:
    key.revoked_at = utcnow()


def active_key_for(session: Session, actor: Actor) -> ApiKey | None:
    """The one unrevoked key `actor` holds, or None. "The one" is what
    create_key() guarantees since v1.41; on a database that predates that
    rule and somehow still has two (migration v32 collapses them, so this
    is belt-and-braces), the most recently used wins, then the most recently
    created -- the same tie-break v32 itself applies."""
    rows = session.scalars(
        select(ApiKey).where(ApiKey.actor_id == actor.id, ApiKey.revoked_at.is_(None))
    ).all()
    if not rows:
        return None
    return max(rows, key=_recency)


def _recency(key: ApiKey) -> tuple:
    """Sort key for "which of these keys is the live one": last used first,
    then created. Datetimes are compared with UTC applied, since a row that
    came back from SQLite may be naive (see app/util.py::ensure_utc)."""
    used = ensure_utc(key.last_used_at) if key.last_used_at else None
    created = ensure_utc(key.created_at) if key.created_at else None
    floor = datetime.min.replace(tzinfo=timezone.utc)
    return (used or floor, created or floor, key.id or 0)


def set_scopes(session: Session, key: ApiKey, scopes: Any) -> None:
    """Change what an existing key may do, in place. The plaintext doesn't
    change, so an agent already holding the key keeps working and simply
    gains (or loses) access on its next call. Before v1.48.1 only a
    regenerate applied the chart, and a Save that looked like it had granted
    access quietly hadn't -- an agent then got 403 on everything."""
    key.scopes = normalize_scopes(scopes)


def rotate_key(session: Session, actor: Actor, *, scopes: Any) -> tuple[ApiKey, str]:
    """The "regenerate" button's one call: a fresh key for `actor` with the
    given scopes, the old one revoked in the same transaction (create_key's
    own one-active-per-actor rule does the revoking). Returns (row,
    plaintext) exactly like create_key(); the name carries over from the key
    being replaced so the panel's row reads the same before and after, and
    falls back to "<handle>'s key" for an actor that had none."""
    previous = active_key_for(session, actor)
    name = previous.name if previous is not None else f"{actor.handle}'s key"
    return create_key(session, name=name, actor=actor, scopes=scopes)


def delete(session: Session, key: ApiKey) -> None:
    """Hard-deletes a key row -- the Settings "revoked keys" fold's own
    cleanup, distinct from revoke() above: revoke stops a key from working
    but keeps its row (name, prefix, last-used) around as history; this
    erases the row entirely, which only makes sense for a key that is
    already dead. Refuses (ValueError) on one that isn't -- an active key
    deleted this way would be a credential an agent still holds with no
    record left in this table at all, where revoking it first at least
    leaves "this stopped working on such-and-such a date" behind."""
    if key.revoked_at is None:
        raise ValueError("revoke this key before deleting it")
    session.delete(key)


def delete_revoked(session: Session) -> int:
    """Deletes every already-revoked key in one call. Since v1.41 this is
    mostly a no-op waiting to happen: create_key() clears an actor's older
    revoked rows every time its key turns over, so at most one dead key per
    actor ever lingers. Kept for the settings route that still calls it (the
    fold's own button, until 15B's panel decides what to show) and for an
    install upgrading with a pile of pre-v1.41 revoked rows -- those are
    left in place by migration v32 and go here, or on their actor's next
    rotation, whichever comes first. Returns how many rows went; nothing
    here ever touches an active key."""
    revoked = session.scalars(select(ApiKey).where(ApiKey.revoked_at.is_not(None))).all()
    for row in revoked:
        session.delete(row)
    return len(revoked)


def list_keys(session: Session) -> list[ApiKey]:
    return session.scalars(
        select(ApiKey)
        .options(selectinload(ApiKey.actor))
        .order_by(ApiKey.created_at.desc())
    ).all()


def resolve_access(
    session: Session, bearer: str | None, *, resource: str, access: str
) -> tuple[ApiKey | _LegacyKey | None, bool]:
    """The enforcement decision behind every gated call, REST or MCP: given a
    bearer token and the (resource, access) a caller wants, resolves which
    key (if any) it names and whether that resource/access pair is currently
    enforced at all.

    Pulled out of `app/auth.py::require_scope`'s dependency body so `/mcp`'s
    own auth layer (`app/mcp/auth.py`) can ask the exact same question a REST
    route asks, without importing FastAPI's `Depends`/`Request` machinery or
    reimplementing the "any active key exists" / legacy-token / persistent-
    toggle rule a second time. `require_scope` is unchanged in behaviour --
    it now just calls this and turns the two return values into an
    HTTPException, same as before this refactor (see tests/test_phase108).

    Also does the same "a real key just proved it's alive" bookkeeping
    `require_scope` always has: touches the key's actor's `last_used_at`
    (throttled to once a minute inside `verify()` and `touch_last_seen()`)
    and commits, so that update isn't lost with a caller's session at
    teardown before its own handler gets to call `session.commit()`.
    """
    if resource not in RESOURCES:
        raise ValueError(f"unknown resource '{resource}'")
    if access not in ("r", "w"):
        raise ValueError("access must be 'r' or 'w'")

    key = verify(session, bearer)
    if key is not None and getattr(key, "id", None) is not None:
        if key.actor is not None:
            actors_svc.touch_last_seen(session, key.actor)
        session.commit()

    if access == "w":
        any_active_key = bool(
            session.scalar(
                select(func.count()).select_from(ApiKey).where(ApiKey.revoked_at.is_(None))
            )
        )
        enforced = any_active_key or bool(settings.api_token) or require_key_for_writes(session)
    else:
        enforced = require_key_for_reads(session)

    return key, enforced


def allows(key: ApiKey | _LegacyKey | None, resource: str, access: str) -> bool:
    """Whether `key` may do `access` ("r" or "w") on `resource`. A "w" scope
    implies read too -- a key that can write something can obviously see it,
    so nobody has to grant the same resource twice to get both."""
    if key is None:
        return False
    scope = (key.scopes or {}).get(resource)
    if scope is None:
        return False
    if access == "r":
        return scope in ("r", "w", "rw")
    if access == "w":
        return scope in ("w", "rw")
    raise ValueError("access must be 'r' or 'w'")
