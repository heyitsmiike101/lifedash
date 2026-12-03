"""Actors: who a key speaks as, on the feed as much as through the API --
and, since v1.41, who a DEVICE acts as in the UI.

Split out of api_keys.py rather than grown inside it: a key's Actor used to be
just "who this credential is bound to" (see models.py's own comment on why
that table exists), and now it is also who a post's author is, who reacted,
who a mention resolved to and who an inbox item belongs to -- a second module
that only api_keys.py used to own alone.

The device half (current(), assign_device() and friends) is what lets a
second person's phone post as themselves without a login: a device is its
cookie name, a DeviceAssignment row maps that name to an actor, and every UI
write that has to decide who is acting asks current() instead of owner().
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models import Actor, DeviceAssignment, KVSetting, Post, utcnow
from app.services import device as device_svc
from app.services.notes import clean_color

# Same shape ApiKey creation already enforces by hand in routers/ui.py's
# _HANDLE_RE -- kept here too so a caller with no form validation in front of
# it (the migration backfill, an inline @mention) still ends up with a legal
# handle rather than one that merely looks like it came from a person who
# typed carefully.
_HANDLE_RE = re.compile(r"^[a-z0-9_-]{2,32}$")
_HANDLE_BAD = re.compile(r"[^a-z0-9_-]+")

# The OWNER is the seeded actor (bootstrap.py) every unassigned device acts as,
# and the one whose mentions buzz the phone. Its handle lives in
# kv_setting['owner_handle'] and is read fresh on every call (owner_handle()),
# never cached in a module constant: the name is chosen at install time
# (LIFEDASH_OWNER_NAME), not hardcoded. Any actor can be a person and a device
# can act as any of them; the owner is the FALLBACK.
OWNER_KEY = "owner_handle"


def clean_handle(raw: str | None) -> str:
    """Normalizes any string -- a `source` chip, a typed handle, an
    @mention's captured text -- into something matching ^[a-z0-9_-]{2,32}$.

    Lowercased, then every run of anything else collapsed to a single '-'
    (so "Research Run" becomes "research-run", not five separate dashes), then
    trimmed of leading/trailing '-' left over from a source that started or
    ended with punctuation. An empty result (a source that was ALL
    punctuation, or blank) falls back to "agent" rather than raising --
    exactly the note-colour convention in services/notes.py::clean_color:
    a caller passing garbage gets a plain, valid answer, not a 500 in the
    middle of filing something. Padded to two characters and capped at
    thirty-two, the same bounds routers/ui.py's own _HANDLE_RE already
    enforces on a hand-typed one.
    """
    handle = _HANDLE_BAD.sub("-", (raw or "").strip().lower()).strip("-")
    if not handle:
        handle = "agent"
    handle = handle[:32]
    if len(handle) < 2:
        handle = (handle + "00")[:2]
    return handle


def get_or_create(
    session: Session, handle: str, *, display_name: str | None = None, kind: str = "agent",
) -> Actor:
    """Idempotent upsert on handle -- the same "adopt by name" rule
    bookmarks_svc.create() uses for a category typed slightly differently
    from an existing one: whoever asks for a handle that already exists gets
    that actor back, never a second row for the same name.

    `handle` is run through clean_handle() first, so a caller that only has a
    raw source string (the v26 migration backfill, a post's own `source`
    fallback) doesn't have to clean it before calling.
    """
    cleaned = clean_handle(handle)
    actor = session.scalar(select(Actor).where(Actor.handle == cleaned))
    if actor is None:
        actor = Actor(handle=cleaned, display_name=(display_name or cleaned).strip() or cleaned, kind=kind)
        session.add(actor)
        session.flush()
    return actor


def list_actors(session: Session) -> list[Actor]:
    return list(session.scalars(select(Actor).order_by(Actor.handle)).all())


def owner_handle(session: Session) -> str | None:
    """The owner's handle, read fresh from kv_setting (never cached), or None
    on a database bootstrap() has never touched."""
    row = session.get(KVSetting, OWNER_KEY)
    return str(row.value) if row is not None and row.value else None


def owner(session: Session) -> Actor | None:
    """The seeded fallback actor, or None on a database bootstrap() has never
    touched (every test and every real deploy seeds it). A UI route deciding
    WHO is acting wants current() below, not this."""
    # One query: the owner's handle is stored as a JSON string in kv_setting.
    return session.scalar(
        select(Actor).join(
            KVSetting,
            and_(KVSetting.key == OWNER_KEY, Actor.handle == func.json_extract(KVSetting.value, "$")),
        )
    )


def is_agent(actor: Actor) -> bool:
    """The one thing `Actor.kind` still decides (v1.41): whether the feed
    draws an AGENT badge next to this actor's name. People and agents are
    otherwise the same thing -- both can hold a key, both can own a device,
    both post -- so this is a boolean in spirit and reads as one. Nothing
    else may branch on `kind`; tests/test_phase163_identity_model.py greps
    app/ for a second reader."""
    return actor.kind == "agent"


def parse_is_agent(kind: str | None = None, is_agent: bool | str | None = None) -> bool | None:
    """Turns whatever a caller was handed -- a `kind` radio ("human"/"agent"),
    a JSON `is_agent` boolean, an htmx checkbox ("1"/"on") -- into the one
    flag update_actor()/create_actor() take, or None for "not sent, leave it
    alone". Lives here so routers and MCP tools never compare `kind` against
    the literal words themselves (the grep in test_phase163 would flag them,
    and rightly: the words are this module's business). `is_agent` wins when
    both are given. A `kind` outside the two values raises ValueError naming
    the problem, same convention as the rest of this module."""
    if isinstance(is_agent, str):
        is_agent = is_agent.strip().lower() in ("1", "true", "on", "yes") if is_agent.strip() else None
    if is_agent is not None:
        return bool(is_agent)
    if kind is None or kind == "":
        return None
    if kind not in ("human", "agent"):
        raise ValueError("kind must be 'human' or 'agent'")
    return kind == "agent"


def suggest_handle(session: Session, display_name: str) -> str:
    """The handle a new actor gets from its display name -- `Alex` -> `alex`,
    `Research Scout` -> `research-scout` -- through clean_handle(), then
    made unique with a numeric suffix (`alex-2`, `alex-3`) if the derived one
    is already taken. Suffixed rather than refused: the person typing a
    display name into Settings never asked for a handle, so a clash is this
    function's problem to solve, not theirs. The result is a suggestion --
    15B shows it in an editable field and update_actor() accepts an edit --
    but it is always legal and always free at the moment it is returned.
    """
    base = clean_handle(display_name)
    taken = set(session.scalars(select(Actor.handle)).all())
    if base not in taken:
        return base
    n = 2
    while True:
        # Keep the suffix inside the 32-character cap clean_handle() enforces
        # rather than letting a long name push it off the end.
        suffix = f"-{n}"
        candidate = base[: 32 - len(suffix)].rstrip("-") + suffix
        if candidate not in taken:
            return candidate
        n += 1


def create_actor(
    session: Session, *, display_name: str, color: str | None = None,
    is_agent: bool = False, handle: str | None = None,
) -> Actor:
    """A new identity from Settings (15B's create form). The handle is
    derived from the display name via suggest_handle() unless the caller
    passes one explicitly -- an explicit handle is cleaned and must be free,
    raising ValueError naming the clash (a typed handle that is taken is a
    decision for the person, unlike a derived one, which suggest_handle()
    suffixes on its own). A blank display name is refused the same way.
    """
    cleaned_name = (display_name or "").strip()[:120]
    if not cleaned_name:
        raise ValueError("display name is required")
    if handle is not None and handle.strip():
        cleaned_handle = clean_handle(handle)
        if session.scalar(select(Actor).where(Actor.handle == cleaned_handle)) is not None:
            raise ValueError(f"@{cleaned_handle} already exists")
    else:
        cleaned_handle = suggest_handle(session, cleaned_name)
    actor = Actor(
        handle=cleaned_handle, display_name=cleaned_name,
        kind="agent" if is_agent else "human", color=clean_color(color),
    )
    session.add(actor)
    session.flush()
    return actor


def search_people(session: Session, q: str = "", limit: int = 50) -> list[Actor]:
    """Actors whose display name contains `q` (case-insensitive substring),
    the owner first then alphabetical -- the Projects assignee picker's data
    source. A blank `q` lists everyone."""
    needle = (q or "").strip().lower()
    owner_h = owner_handle(session)
    rows = [
        a for a in session.scalars(select(Actor)).all()
        if not needle or needle in (a.display_name or "").lower()
    ]
    rows.sort(key=lambda a: (a.handle != owner_h, (a.display_name or "").lower(), a.handle))
    return rows[:limit]


def find_or_create_person(session: Session, display_name: str) -> tuple[Actor, bool]:
    """The assignee picker's "Add <name>": the existing actor whose display
    name matches `display_name` exactly (case-insensitive), else a new one
    made the way Settings makes an identity -- display name only, handle from
    suggest_handle(), NO API key. Returns (actor, created). Raises ValueError
    on a blank name."""
    cleaned = (display_name or "").strip()[:120]
    if not cleaned:
        raise ValueError("display name is required")
    for actor in session.scalars(select(Actor)).all():
        if (actor.display_name or "").strip().lower() == cleaned.lower():
            return actor, False
    return create_actor(session, display_name=cleaned), True


def update_actor(
    session: Session, actor: Actor, *, display_name: str | None = None,
    handle: str | None = None, color: str | None = ..., is_agent: bool | None = None,
) -> Actor:
    """The edits the identity panel offers inline, reduced (v1.41) to the
    four fields an actor still has: display name, handle, colour and the
    agent flag. `color` defaults to the sentinel `...` (not None) so a caller
    can tell "leave this alone" apart from "clear it" -- `color=None` really
    does mean "no colour", the same distinction services/notes.py's own
    update_note draws.

    A display-name change NEVER touches the handle: the handle keys every
    @mention, inbox row and post in the feed's history, so renaming "Scout"
    to "Research Scout" keeps @scout exactly where it was. A handle only
    changes when `handle` is passed explicitly, and then it is cleaned, must
    be free (ValueError naming the clash), and the owner's own handle is refused
    outright -- it is how notify() and every "is this the owner" fallback
    find the seeded row.

    Raises ValueError naming the offending field, same convention as
    api_keys.py::normalize_scopes, so the settings form can show a sentence
    rather than a 500.
    """
    if display_name is not None:
        cleaned_name = display_name.strip()[:120]
        actor.display_name = cleaned_name or actor.handle

    if handle is not None:
        cleaned_handle = clean_handle(handle)
        if cleaned_handle != actor.handle:
            if actor.handle == owner_handle(session):
                raise ValueError("The owner's handle can't be changed")
            clash = session.scalar(select(Actor).where(Actor.handle == cleaned_handle))
            if clash is not None:
                raise ValueError(f"@{cleaned_handle} already exists")
            actor.handle = cleaned_handle

    if color is not ...:
        actor.color = clean_color(color)

    if is_agent is not None:
        actor.kind = "agent" if is_agent else "human"

    session.flush()
    return actor


def delete_actor(session: Session, actor: Actor) -> int:
    """Deletes `actor`, keeping every post it authored rather than orphaning
    or cascading them away (a later decision, reversing 15A's
    "refuse while it has posts" rule). Each post/reply's `source` -- the
    legacy chip that predates Actors and that post_card.html already falls
    back to whenever `author` is None -- is snapshotted to the actor's
    display name, and `author_id` is cleared, so the feed goes on showing
    "Fable" on all of them, with the plain (source-based) avatar, forever
    after this row is gone.

    Nothing else here needs an explicit delete: reactions and inbox rows
    the actor made cascade with it (models.py's `reaction.actor_id` and
    `inbox_item.actor_id` are ON DELETE CASCADE), an inbox row's
    `from_actor_id` -- and a mention's `actor_id` -- go NULL/CASCADE the
    same way, and its device assignments cascade too (15A already tests
    that a device it owned falls back to the owner). Its own key row, if it
    still has a revoked one lying around, cascades along with everything
    else -- an ACTIVE key is refused before this function is ever called
    (ui.py's own guard), so nothing live is ever left credential-less.

    Returns the number of posts kept this way, for the caller's own use
    (nothing here needs it, but a future confirm message might).
    """
    posts = session.scalars(select(Post).where(Post.author_id == actor.id)).all()
    for post in posts:
        post.source = actor.display_name
        post.author_id = None
    session.delete(actor)
    session.flush()
    return len(posts)


# ------------------------------------------------------------------- devices
#
# Who a DEVICE acts as (v1.41). A device is its cookie's `name` and nothing
# more -- see models.py::DeviceAssignment for why that string is the key.


def _request_device_name(request: Any) -> str:
    """The `name` from this request's own view cookie, or "" -- the same
    read routers/ui.py::_device_name does, without the None-for-unnamed
    convention (an empty name simply matches no assignment)."""
    if request is None:
        return ""
    raw = request.cookies.get(device_svc.COOKIE_NAME)
    return str(device_svc.read(raw).get("name") or "")


def current(session: Session, request: Any) -> Actor | None:
    """The actor this request's device acts as in the UI: the assignment for
    the device cookie's `name` if one exists, else owner(session). Every UI
    write that has to decide WHO is acting -- posting, replying, reacting,
    marking an inbox seen -- and every read of "my inbox" (the sidebar
    badge, the Mentions/Unread views) goes through this, never through
    owner() directly.

    None only on a database bootstrap() never touched (same as owner()), so
    callers keep the `is None` guard they already had. `request` may be None
    (a background render with no browser behind it) and falls back to the owner.
    """
    name = _request_device_name(request)
    if not name:
        return owner(session)
    owner_h = (
        select(func.json_extract(KVSetting.value, "$")).where(KVSetting.key == OWNER_KEY).scalar_subquery()
    )
    # ONE query, not "look up the assignment, then fall back to the owner": this
    # runs on every pulse poll (/ui/posts/pulse, every 10s per open tab) and
    # tests/test_phase139_performance.py holds a pulse route to three
    # queries in total. The outer join tags the assigned actor's row with the
    # device name and the OR keeps the owner's row in the result either way, so
    # whichever of the two rows carries the name is the answer.
    rows = session.execute(
        select(Actor, DeviceAssignment.device_name, (Actor.handle == owner_h).label("is_owner"))
        .outerjoin(
            DeviceAssignment,
            and_(DeviceAssignment.actor_id == Actor.id, DeviceAssignment.device_name == name),
        )
        .where(or_(Actor.handle == owner_h, DeviceAssignment.device_name == name))
    ).all()
    for actor, assigned_name, _ in rows:
        if assigned_name is not None:
            return actor
    for actor, _, is_owner in rows:
        if is_owner:
            return actor
    return None


def assign_device(session: Session, actor: Actor, device_name: str) -> DeviceAssignment:
    """Makes `device_name` act as `actor`. A device already assigned to
    someone else is MOVED (one row per device, so this is an update, not a
    second row); re-assigning to the same actor is a no-op that returns the
    existing row. Raises ValueError on a blank name -- an unnamed device is
    not a device this app can tell apart from any other."""
    cleaned = device_svc._clean_name(device_name)
    if not cleaned:
        raise ValueError("device name is required")
    row = session.scalar(select(DeviceAssignment).where(DeviceAssignment.device_name == cleaned))
    if row is None:
        row = DeviceAssignment(device_name=cleaned, actor_id=actor.id)
        session.add(row)
    elif row.actor_id != actor.id:
        row.actor_id = actor.id
        row.assigned_at = utcnow()
    session.flush()
    return row


def unassign_device(session: Session, device_name: str) -> None:
    """Drops `device_name`'s assignment, so it acts as the owner again. A name
    with no row is simply nothing to do."""
    cleaned = device_svc._clean_name(device_name)
    row = session.scalar(select(DeviceAssignment).where(DeviceAssignment.device_name == cleaned))
    if row is not None:
        session.delete(row)
        session.flush()


def devices_for(session: Session, actor: Actor) -> list[str]:
    """The device names assigned to `actor`, alphabetical."""
    return list(session.scalars(
        select(DeviceAssignment.device_name)
        .where(DeviceAssignment.actor_id == actor.id)
        .order_by(DeviceAssignment.device_name)
    ).all())


def assignments(session: Session) -> dict[str, int]:
    """Every assignment at once, device_name -> actor_id -- one query for
    the identity panel to paint a device chip on each actor's row."""
    return {
        name: actor_id
        for name, actor_id in session.execute(
            select(DeviceAssignment.device_name, DeviceAssignment.actor_id)
        ).all()
    }


def known_device_names(session: Session) -> list[str]:
    """Device names this install has SEEN, for a picker in Settings rather
    than a free-text box. Honest about the source: a device leaves its name
    behind in exactly three places -- a NoteRevision it wrote (`device`),
    the collab presence registry while it holds a note open, and a
    DeviceAssignment row it already has -- because the cookie that names a
    device is never otherwise written to this database. A device that has
    only ever read pages is therefore NOT here, and 15B should offer the
    requesting device's own cookie name (device_view["name"]) plus a
    free-text fallback alongside this list. Alphabetical, de-duplicated.
    """
    from app.models import NoteRevision
    from app.services import collab

    names: set[str] = set()
    for name in session.scalars(
        select(NoteRevision.device).where(NoteRevision.device.is_not(None)).distinct()
    ).all():
        if name and name.strip():
            names.add(name.strip())
    for name in session.scalars(select(DeviceAssignment.device_name)).all():
        names.add(name)
    for present in collab.presence().values():
        for name in present:
            if name and name.strip():
                names.add(name.strip())
    return sorted(names, key=str.lower)


# How often last_seen_at actually moves -- same reasoning, and the same
# number, as api_keys.py's _LAST_USED_RESOLUTION_S: a key firing on every
# poll would otherwise write this row on every single request.
_LAST_SEEN_RESOLUTION_S = 60


def touch_last_seen(session: Session, actor: Actor) -> None:
    """Bumps `actor.last_seen_at`, at most once a minute -- called from
    app/auth.py::require_scope whenever a key with an actor is used, the
    cheapest possible "is this still being used" signal for the Agents panel."""
    from app.util import ensure_utc

    now = utcnow()
    if actor.last_seen_at is None or (
        now - ensure_utc(actor.last_seen_at)
    ).total_seconds() >= _LAST_SEEN_RESOLUTION_S:
        actor.last_seen_at = now
