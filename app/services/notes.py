"""Notes: one scrolling wall of short captures.

The design rule is that capture must never be a decision. No title required, no
folder to pick, no category to file it under -- you type, you hit save, it is at
the top of the wall. Structure is retroactive: tags come out of the body text
itself, so tagging is something you do *while* writing rather than a second form
field you skip and then regret.

Markdown is stored as source and rendered on read (see services/markdown.py).
Storing rendered HTML would mean a note could only ever be re-edited as HTML,
and the whole point is that the box you edit in is the box you wrote in.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import String, delete, func, or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.db import session_scope
from app.util import ensure_utc, strftime
from app.models import KVSetting, Note, NoteAsset, NoteRevision, utcnow
from app.services import links as links_svc
from app.services import markdown as md
from app.services.notify import notify

log = logging.getLogger("lifedash.notes")

# Uploads live next to the database on the same volume, so one backup covers
# both and a note's attachments survive a redeploy exactly as its text does.
MEDIA_DIRNAME = "media"
# Images stay on a tight leash -- they render inline and a 12MB photo is already
# a big thing to put in a note. That cap is about page weight, not transfer,
# and it stays put.
MAX_UPLOAD_BYTES = 12 * 1024 * 1024
# Everything else is an attachment you click, and per the owner: no max size.
# 1000GB is the formality standing in for "none" -- big enough that nothing
# real ever hits it, kept as a number rather than an actual absence of a cap
# because store_upload_stream() below still needs SOME bound to check against
# while it writes, if only to give an upload that goes wrong somewhere else
# (a client that never sends EOF, say) a place to stop. See
# store_upload_stream() for how a cap this size is survivable at all: the
# bytes are never held in memory, only ever a chunk at a time on their way to
# disk.
MAX_ATTACHMENT_BYTES = 1000 * 1024**3

# Raster formats a phone or a screenshot tool actually produces, plus SVG's
# deliberate absence: an SVG is a document that can carry script, and this app
# serves uploads from its own origin.
ALLOWED_IMAGE_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "image/avif": ".avif",
}

# Extensions that are ACTIVE CONTENT when a browser opens them from this app's
# own origin. /media serves everything with nosniff and no Content-Disposition,
# but an .html or .svg attachment would still be a same-origin document with
# script -- on a dashboard with no login, that is stored XSS with extra steps.
# Refused at upload rather than papered over at serve time.
BLOCKED_UPLOAD_EXTENSIONS = frozenset({
    ".html", ".htm", ".xhtml", ".svg", ".xml", ".xsl", ".mhtml", ".swf",
})

# The right-click "Preview" menu on an attachment chip (notes.js), the same
# menu on a NAS row (files.js), and the /ui/media/*/preview, /ui/media/*/edit,
# /ui/files/preview (GET and POST) routes all gate on this one set --
# extensions plain enough to read as text and safe enough that rendering them
# as an escaped <pre> or loading them into the in-place editor can't turn into
# anything else. Without the leading dot, unlike BLOCKED_UPLOAD_EXTENSIONS
# above, because that is how a chip's href suffix and a stored filename's
# suffix both arrive here.
#
# html/htm/svg/xml etc. are deliberately absent: BLOCKED_UPLOAD_EXTENSIONS
# already refuses them at upload, so nothing on disk could ever carry one --
# listing them here would just be an allowlist entry with no file that could
# ever match it.
#
# Kept in step BY HAND with TEXT_ATTACHMENT_EXT in app/static/fileview.js --
# one Python set and one JS object, no shared source, because the two
# runtimes don't share one. That single JS copy is loaded by both notes.js's
# page and files.js's page (see fileview.js's own header) so there is no
# THIRD copy to drift. The server list is the one that actually decides what
# a request can do; the client list only decides whether to offer the menu
# item for it, and is a suggestion a request can't rely on.
TEXT_EDITABLE_EXTENSIONS = frozenset({
    "json", "txt", "md", "markdown", "py", "ps1", "psm1", "sh", "bash",
    "js", "ts", "css", "csv", "log", "yaml", "yml", "toml", "ini", "cfg",
    "conf", "sql", "bat",
})

# Comfortably past any file this feature is for -- a config, a script, a
# markdown draft -- and small enough that rendering the whole thing into one
# <pre> or loading it whole into a <textarea> never stalls a phone.
MAX_TEXT_EDIT_BYTES = 2 * 1024 * 1024

_SAFE_EXT = re.compile(r"^\.[A-Za-z0-9]{1,12}$")
_TAG_CLEAN = re.compile(r"[^a-z0-9_-]+")
# Kept in step with the renderer's own task pattern -- if one learns a new
# bullet character the other has to as well, or the indices stop lining up.
_TASK_LINE = re.compile(r"^(\s*)([-*+])\s+\[([ xX])\]\s+(.*)$")
_FENCE = re.compile(r"^\s*```")


def media_dir() -> str:
    path = os.path.join(os.path.dirname(os.path.abspath(settings.db_path)), MEDIA_DIRNAME)
    os.makedirs(path, exist_ok=True)
    return path


def clean_tag(raw: str) -> str:
    return _TAG_CLEAN.sub("", (raw or "").strip().lstrip("#").lower())[:32]


def merge_tags(body: str, extra: list[str] | None) -> list[str]:
    """Tags typed inline plus tags entered in the composer's tag field.

    Both are kept in one list because they mean the same thing; the composer
    field exists only so a tag can be added without editing the sentence.
    """
    tags = md.extract_tags(body)
    for raw in extra or []:
        tag = clean_tag(raw)
        if tag and tag not in tags:
            tags.append(tag)
    return tags


# The one machine-managed tag. Reserved: it is never something a person or an
# agent gets to assert, only something the note's own body proves.
FILES_TAG = "files"


def reconcile_files_tag(body: str, tags: list[str]) -> list[str]:
    """Enforce the `files` tag invariant: present iff the body has an attachment.

    This is the ONLY place that may add or remove `files` on a note, and it
    must run last -- after inline #tag extraction and after any explicit
    tags= a caller supplied -- because the tag is RESERVED. A hand-added
    `files` on a note with nothing attached (via the widget, the API, or
    typing "#files" inline) is stripped here rather than trusted: the tag's
    whole value is that "this note has files" is never a lie, in either
    direction. assets_in() is the one authoritative "has attachments" check
    (see its docstring/usage above) -- this reuses it rather than growing a
    second opinion.

    Called from create_note() and update_note() only. Those two are the
    choke point every write path already funnels through: the API (create +
    PATCH), the UI editor/autosave, the composer, the read-only tile's
    POST /ui/notes/{id}/attach (which appends attachment markdown and then
    calls update_note), and the collab sync persist path in
    app/services/collab.py (its merge3 result and its title/tags LWW fields
    both land via update_note). Nothing downstream of those two can bypass
    the rule.
    """
    has_files = bool(assets_in(body or ""))
    cleaned = [t for t in tags if t != FILES_TAG]
    if has_files:
        cleaned.append(FILES_TAG)
    return cleaned


# The whole menu, in spectrum order so the picker reads as a strip of colour
# rather than a bag of options. Eight is still a set you can tell apart at a
# glance across a wall of notes; a full colour wheel is a decision to make every
# time you write one down.
#
# No yellow: the yellow ring means PINNED, and a note that could be either would
# make pinning stop meaning anything. Orange is as close as this gets, and it is
# far enough away in treatment too -- a coloured note carries a 4px edge, a
# pinned one a hairline.
#
# An unknown colour is stored as NULL rather than refused: an agent guessing
# "chartreuse" should get a plain note, not a 500 in the middle of writing one.
NOTE_COLORS = ("red", "orange", "green", "teal", "blue", "purple", "pink", "gray")


def clean_color(value: str | None) -> str | None:
    colour = (value or "").strip().lower()
    return colour if colour in NOTE_COLORS else None


# The spacing "My order" leaves between two adjacent positions -- both at
# backfill (migration v23) and at every fresh placement below. Wide enough
# that ordinary use (a handful of drags a day) never runs out of integers to
# floor-divide between two neighbours; when it eventually does, reorder_note()
# renumbers just the affected pinned/unpinned block back to this same
# spacing rather than growing it, so the gap never has to be "big enough for
# a lifetime" -- only "big enough between renumberings".
REORDER_GAP = 1000


def _top_of_group_position(session: Session, *, pinned: bool) -> int:
    """One less than the smallest position anywhere in this pinned/unpinned
    block (archived and templates excluded, same as every other reader of
    this column) -- or 0 for a block with nothing positioned yet. Used only
    by create_note() below, to land a brand-new note on top of "My order"
    without renumbering anything else."""
    lowest = session.scalar(
        select(func.min(Note.sort_position)).where(
            Note.archived.is_(False), Note.is_template.is_(False),
            Note.kind == "note", Note.pinned.is_(pinned), Note.sort_position.isnot(None),
        )
    )
    return (lowest - 1) if lowest is not None else 0


def create_note(
    session: Session, *, body: str, title: str | None = None,
    tags: list[str] | None = None, pinned: bool = False, source: str = "ui",
    color: str | None = None, kind: str = "note",
) -> Note:
    note = Note(
        title=(title or "").strip() or None,
        body=body or "",
        tags=reconcile_files_tag(body or "", merge_tags(body or "", tags)),
        pinned=pinned,
        color=clean_color(color),
        source=source,
        # "item" for a project card (see services/projects.py::create_item),
        # "note" for everything else -- see Note.kind's own docstring in
        # models.py for why every wall/search/homepage/export/all_tags
        # reader defaults to excluding "item".
        kind=kind if kind in ("note", "item") else "note",
        # Always assigned, whichever order the wall happens to be viewed in
        # right now -- see REORDER_GAP above -- so a note created while
        # "Date" is showing already sits correctly on top of "My order" the
        # moment anyone switches to it, with no renumbering pass needed.
        sort_position=_top_of_group_position(session, pinned=pinned),
    )
    session.add(note)
    session.flush()
    # "note" (not `kind`): normalise() resolves note-vs-item from Note.kind
    # itself at read time, so the value passed here only has to be A valid
    # way to name this row -- see links.py's module docstring.
    links_svc.reindex(session, "note", note.id, note.body or "")
    return note


# Autosave posts on every pause in typing (notes.js's AUTOSAVE_DELAY), so a
# revision per pause would be noise, not history -- this caps it at roughly
# one revision per device per this many seconds of continuous editing. A
# DIFFERENT device's write always snapshots regardless of age (see
# _snapshot_previous_state below): that's the collab case a history panel
# exists to protect, two people editing the same note is exactly when
# "what did it say before they touched it" matters most.
REVISION_COALESCE_S = 600

# Retention: oldest pruned back to this many per note after every insert (see
# _prune_revisions). A note's history is a safety net, not an archive of its
# own -- fifty past states is generous for "I can undo my last few sessions
# of editing" and still bounded, so one note kept open for years never grows
# an unbounded side table.
REVISION_MAX_PER_NOTE = 50

# What a history row calls the route that wrote it. Kept next to
# REVISION_COALESCE_S/REVISION_MAX_PER_NOTE rather than in the router, since
# routers/ui.py's history routes and this module's own snapshot logic both
# need to agree on the same four strings.
REVISION_SOURCE_LABELS = {
    "ui": "This device", "api": "API", "collab": "Collab sync", "restore": "Restore",
}


def revision_size_hint(body: str) -> str:
    """A one-line size hint for a history row -- "~120 words", or "empty" for
    a revision that WAS blank (still worth showing: "this note used to say
    nothing" is real history). Word count, not byte count: a person scanning
    a list of past versions is asking "how much was here", not how many
    bytes the markdown took."""
    words = len((body or "").split())
    return f"~{words} word{'s' if words != 1 else ''}" if words else "empty"


def _snapshot_previous_state(
    session: Session, note: Note, *, title: str | None, body: str, tags: list[Any],
    actor_device: str | None, actor_source: str,
) -> None:
    """Record the state a write is about to displace, unless the newest
    revision is recent AND came from the same device+source -- see
    REVISION_COALESCE_S above for why. The age/actor check reads the
    newest revision rather than the note's own updated_at, because
    updated_at moves on every write (pin, colour, a reminder) while a
    revision is only ever written by THIS function -- comparing against
    the wrong clock would coalesce across an edit that a pin toggle
    happened to land between.
    """
    newest = session.scalar(
        select(NoteRevision)
        .where(NoteRevision.note_id == note.id)
        .order_by(NoteRevision.saved_at.desc())
    )
    if newest is not None:
        age_s = (utcnow() - ensure_utc(newest.saved_at)).total_seconds()
        if age_s < REVISION_COALESCE_S and newest.device == actor_device and newest.source == actor_source:
            return
    session.add(NoteRevision(
        note_id=note.id, title=title, body=body, tags=list(tags),
        device=actor_device, source=actor_source,
    ))
    session.flush()
    _prune_revisions(session, note.id)


def _prune_revisions(session: Session, note_id: int) -> None:
    """Delete everything past REVISION_MAX_PER_NOTE, oldest first. Run after
    every insert rather than on a schedule -- same "opportunistic, on the way
    through" convention as purge_expired_archives -- so the table never grows
    past the cap even by one row between inserts."""
    stale_ids = session.scalars(
        select(NoteRevision.id)
        .where(NoteRevision.note_id == note_id)
        .order_by(NoteRevision.saved_at.desc())
        .offset(REVISION_MAX_PER_NOTE)
    ).all()
    if stale_ids:
        session.execute(delete(NoteRevision).where(NoteRevision.id.in_(stale_ids)))


def update_note(
    session: Session, note: Note, *,
    actor_device: str | None = None, actor_source: str = "ui", **fields: Any,
) -> Note:
    previous_body = note.body or ""
    previous_title = note.title
    previous_tags = list(note.tags or [])
    if "body" in fields and fields["body"] is not None:
        note.body = fields["body"]
        # An attachment removed from the text has its file binned too, on the
        # same 30-day grace. Otherwise "remove the file from the note" only
        # removes the link and the bytes sit on the volume forever with nothing
        # pointing at them.
        trash_orphaned_assets(session, before=previous_body, after=note.body or "")
    if "title" in fields:
        note.title = (fields["title"] or "").strip() or None
    if "pinned" in fields and fields["pinned"] is not None:
        note.pinned = bool(fields["pinned"])
    # Present-but-empty is how the picker says "back to no colour", so this
    # tests for the KEY, not for a truthy value.
    if "color" in fields:
        note.color = clean_color(fields["color"])
    if "archived" in fields and fields["archived"] is not None:
        was_archived = bool(note.archived)
        note.archived = bool(fields["archived"])
        # The Trash purge selects on archived_at; without the stamp a note
        # trashed through this path (API PATCH, the Projects bulk Delete)
        # stayed in Trash forever.
        if note.archived and not was_archived:
            note.archived_at = utcnow()
        elif not note.archived:
            note.archived_at = None
        # Same mutual-exclusion rule archive_note() enforces on its own
        # dedicated write path -- a generic PATCH through this function
        # must not be the back door that leaves a note both trashed and
        # shelved (see Note.shelved's own docstring in models.py).
        if note.archived:
            note.shelved = False
            note.shelved_at = None
    # The owner's own "put this away" archive, separate from `archived`
    # above -- see shelve_note()/unshelve_note()'s own docstrings for the
    # full story. Exposed here too (not just through those two functions) so
    # PATCH /api/v1/notes/{id} can set it in the same request as any other
    # field, mirroring how `archived` itself has always worked through this
    # function. Scoped to kind="note", same as shelve_note(): setting it on
    # an item or a template is silently ignored rather than raised, since an
    # agent's bulk PATCH touching a mix of notes and items should not have to
    # special-case which of them this field even applies to.
    if "shelved" in fields and fields["shelved"] is not None and note.kind == "note" and not note.is_template:
        note.shelved = bool(fields["shelved"])
        note.shelved_at = utcnow() if note.shelved else None
        if note.shelved:
            note.archived = False
            note.archived_at = None
    # Present-but-empty (None) is how a reminder is cleared, so this tests
    # for the KEY, same as colour above. Either way -- a new time or a clear
    # -- remind_sent_at is reset: a rescheduled reminder has to fire again,
    # and a cleared one has nothing left to have been sent.
    if "remind_at" in fields:
        note.remind_at = fields["remind_at"]
        note.remind_sent_at = None
    # Recomputed from the (possibly new) body every time, so deleting a #tag
    # from the text actually removes it rather than leaving it stuck on the row.
    #
    # But only the tags that CAME from the text. A tag that was never written
    # inline can only have been set deliberately -- through the composer's tag
    # field, or by an agent passing tags= -- and rebuilding the list from the
    # body alone deleted every one of them on the next edit of that body. An
    # edit that never mentioned tags is not a request to drop them.
    if "tags" in fields and fields["tags"] is not None:
        extra = fields["tags"]
    else:
        was_inline = set(md.extract_tags(previous_body))
        extra = [t for t in (note.tags or []) if t not in was_inline]
    note.tags = reconcile_files_tag(note.body or "", merge_tags(note.body or "", extra))

    # History: only body or title changing is a moment worth remembering --
    # a pin, a colour, a tags-only or reminder-only write touches none of
    # the two fields compared here, so it never snapshots. Compared against
    # the FINAL values (after every field above has been applied) rather
    # than against `fields` directly, so this also catches the tags-derived
    # body/title paths above -- there are none today, but it means this
    # never has to be revisited if one is added.
    if note.body != previous_body or note.title != previous_title:
        _snapshot_previous_state(
            session, note, title=previous_title, body=previous_body, tags=previous_tags,
            actor_device=actor_device, actor_source=actor_source,
        )

    note.updated_at = utcnow()
    session.flush()
    # Cheap even when the body didn't change (see reindex()'s own docstring):
    # a no-op set-equals-set comparison against whatever is already there.
    # Run unconditionally rather than gated on "body" in fields, because a
    # collab merge or a restore can change the body without a plain 'body='
    # kwarg ever appearing in `fields`.
    links_svc.reindex(session, "note", note.id, note.body or "")
    # A rename carries the new name out to the links that spell it (
    # "If a list name is changed, the links to the list should change their
    # names as well"). Only ever the links whose text still reads as the OLD
    # name -- see retitle_references' own docstring for why a link the owner
    # rewrote in their own words is left saying what they wrote.
    #
    # Here, not in the route, so the API, the MCP tool and the editor's
    # autosave all get it from the one funnel they already share. It cannot
    # recurse: it changes BODIES, and a body-only update_note leaves the
    # title exactly where it was.
    if note.title != previous_title:
        links_svc.retitle_references(
            session, "note", note.id, previous_title, note.title,
            actor_device=actor_device, actor_source=actor_source,
        )
    return note


def set_template(session: Session, note: Note, on: bool) -> Note:
    """Flip the is_template flag -- the whole of "save as template" and its
    inverse, "move back to notes".

    Nothing else about the row changes either direction: moving a template
    back to notes clears no tags, no colour, no attachments, because the note
    itself was never anything other than a note that lived off the wall for a
    while. updated_at DOES move, same as any other write -- a template that
    just left the library is exactly as "just edited" as one that just had a
    line added to it.

    A project item can never become a template: it lives on a board, not in
    the library, and "use template" (below) always produces a plain note --
    there is no meaning to "the template version of this Kanban card" that
    isn't just the card itself. Raises ValueError rather than silently
    refusing, same convention as services/bookmarks.py's own invariant errors.
    """
    if on and note.kind == "item":
        raise ValueError("a project item can't be saved as a template")
    note.is_template = bool(on)
    note.updated_at = utcnow()
    session.flush()
    return note


def _template_copy_title(template_title: str | None) -> str:
    """"<template title> — Aug 24", or "Untitled — Aug 24" for a template with
    no title of its own -- never a bare date on its own, which would read as
    the note's whole title rather than as a stamp on a copy of something."""
    base = (template_title or "").strip() or "Untitled"
    return f"{base} — {strftime(utcnow(), '%b %-d')}"


def use_template(
    session: Session, note: Note, *, actor_device: str | None = None, kind: str = "note",
) -> Note:
    """"Use template": a normal note, seeded from this one, dated rather than
    "Copy of" the way ui_duplicate_note's own copy is -- a template is meant
    to be used again and again, so every use needs its own name rather than
    all of them colliding on the same "Copy of X".

    Reuses create_note() exactly as the duplicate route's own copy does: same
    body/tags/colour, source="ui", never pinned (pinning is a decision about
    ONE note, not something a template's use should inherit) and never a
    template itself -- create_note()'s default is_template=False handles
    that with no extra argument needed here. actor_device is accepted for
    symmetry with the rest of this module's write paths but unused today --
    the copy has no history yet to attribute a device to.

    `kind` lets Projects seed a board card from a template
    (services/projects.py::create_item's own "from a template" path, added
    for 3B/3C) without a second copy of this function -- the template row
    itself is never an item (see set_template's own refusal above), only
    what USING it produces can be.
    """
    return create_note(
        session,
        body=note.body or "",
        title=_template_copy_title(note.title),
        tags=list(note.tags or []),
        pinned=False,
        color=note.color,
        source="ui",
        kind=kind,
    )


READING_LIST_TITLE = "Reading List"


def add_to_reading_list(session: Session, *, title: str, url: str | None) -> Note:
    """File one line into the standing "Reading List" note, creating it the
    first time it's needed.

    One note, not one-per-article: a reading list is a single list you scan
    and clear later, not two hundred single-line notes crowding the wall. The
    match is by exact title against active (non-archived) notes -- archiving
    the list starts a fresh one rather than silently resurrecting the old one.
    """
    line = f"- [{title}]({url})" if url else f"- {title}"
    existing = session.scalar(
        select(Note)
        # is_template excluded for the same reason list_notes() defaults
        # closed: a "Reading List" saved as a template lives in the library,
        # not on the wall, and must not be mistaken for the live list this
        # appends to.
        .where(
            Note.title == READING_LIST_TITLE, Note.archived.is_(False),
            Note.is_template.is_(False),
        )
        .order_by(Note.id.desc())
    )
    if existing is not None:
        # Adding the same article twice is a double-click, not two entries.
        if line not in (existing.body or "").splitlines():
            update_note(session, existing, body=(existing.body or "").rstrip("\n") + "\n" + line)
        return existing
    return create_note(session, title=READING_LIST_TITLE, body=line, source="ui")


ARCHIVE_RETENTION_DAYS = 30


def count_archived(session: Session) -> int:
    return session.scalar(
        select(func.count()).select_from(Note).where(Note.archived.is_(True))
    ) or 0


def archive_note(session: Session, note_id: int) -> bool:
    """"Delete" from the wall's point of view. Soft: the note leaves the wall
    immediately and is gone for good in 30 days, but for that window it's a
    mistake waiting to be undone rather than a mistake already made. The label
    on the button stays "Delete" -- that's the verb for the action being taken,
    even though what happens underneath is reversible for a while.

    This is Trash, NOT the Archive the owner asked for in -- see
    shelve_note() below for that. A note is in exactly one of live/shelved/
    trashed at a time, so a shelved note moving here has that state cleared
    on the way in: Trash's own 30-day purge and Archive's "never expires"
    promise would otherwise be trying to both apply to the same row.
    """
    note = session.get(Note, note_id)
    if note is None or note.archived:
        return False
    note.archived = True
    note.archived_at = utcnow()
    note.shelved = False
    note.shelved_at = None
    session.flush()
    return True


def restore_note(session: Session, note_id: int) -> bool:
    note = session.get(Note, note_id)
    if note is None or not note.archived:
        return False
    note.archived = False
    note.archived_at = None
    session.flush()
    return True


def count_shelved(session: Session) -> int:
    return session.scalar(
        select(func.count()).select_from(Note).where(Note.shelved.is_(True))
    ) or 0


def shelve_note(session: Session, note_id: int) -> bool:
    """The owner's own "put this away" archive,
    kept apart from Trash above: a shelved note leaves the wall exactly the
    way a trashed one does, but it is never auto-purged (there is no shelved
    counterpart to purge_expired_archives) and it never leaves search, the
    command palette, the link picker or the linked panel -- list_notes()'s own
    `shelved` parameter is the one place that split from the wall/homepage/
    pulse is drawn, and every one of those search-shaped callers passes
    `shelved=None` to see live and shelved notes together.

    Scoped to kind="note": a project item lives on a board, not this wall,
    and shelving a Kanban card was not part of what asked for (see
    BRIEF_12B's own note on that decision) -- Projects has its own
    `archived_at` for a board, unrelated to this column. A template is
    likewise refused: it was never on the wall to begin with, so "take it off
    the wall" means nothing for one.

    Refuses a note already trashed or already shelved, the same "no-op
    returns False" shape archive_note()/restore_note() use above -- a note is
    in exactly one of the three states at a time, and this is the writer that
    keeps that true from the "start shelving" side.
    """
    note = session.get(Note, note_id)
    if note is None or note.kind != "note" or note.is_template:
        return False
    if note.archived or note.shelved:
        return False
    note.shelved = True
    note.shelved_at = utcnow()
    session.flush()
    return True


def unshelve_note(session: Session, note_id: int) -> bool:
    """The inverse of shelve_note() -- back onto the wall and back into "My
    order" exactly where it would already sort: shelving never touches
    sort_position, so there is nothing to restore there."""
    note = session.get(Note, note_id)
    if note is None or not note.shelved:
        return False
    note.shelved = False
    note.shelved_at = None
    session.flush()
    return True


def purge_expired_archives(session: Session, days: int | None = None) -> int:
    """Hard-delete anything archived more than `days` ago (default: the
    configured Settings -> Trash retention, see retention_days()).

    Called opportunistically on the way into the notes page rather than on a
    schedule -- this app runs no cron, and a note sitting in the archive a few
    hours past 30 days because nobody opened Notes that day costs nothing.
    """
    days = retention_days(session) if days is None else days
    cutoff = utcnow() - timedelta(days=days)
    expired = session.scalars(
        select(Note).where(Note.archived.is_(True), Note.archived_at < cutoff)
    ).all()
    for note in expired:
        session.delete(note)
    if expired:
        session.flush()
    return len(expired)


def is_empty_note(note: Note) -> bool:
    """The one test for "this note was never actually written" -- shared by
    the discard-empty route and the sweep below, so "empty" never quietly
    means two slightly different things in two places.

    Title and body both blank (whitespace-only counts as blank), and no
    tags. No separate /media/ scan for an attachment: reconcile_files_tag()
    already guarantees the `files` tag is present iff the body has one, and
    the body test above already requires the body to have nothing in it --
    so "no tags" already covers "no attachment" for free.
    """
    return (
        not (note.title or "").strip()
        and not (note.body or "").strip()
        and not (note.tags or [])
    )


# A note this young might just be one nobody has typed into yet -- the tab is
# still open, or a phone got locked mid-thought. An hour is long enough that
# "still writing it" stops being a believable excuse for an empty row, and
# short enough that this sweep almost never has anything to do: the ordinary
# path is notes.js's own leave()-time discard (POST
# /ui/notes/{id}/discard-empty), which runs the instant the note closes. This
# is only the backstop for the tab that never got a graceful close at all.
EMPTY_NOTE_SWEEP_HOURS = 1


def sweep_empty_notes(session: Session, *, hours: int = EMPTY_NOTE_SWEEP_HOURS) -> int:
    """Hard-delete /ui/notes/start rows nobody ever wrote a word into and
    nobody ever explicitly closed -- the abandoned-tab case notes.js's own
    client-side discard cannot cover, because that only runs when something
    actually calls leave().

    Same emptiness test as the discard-empty route, and the same two
    carve-outs: a note with a live collab session (someone has it open right
    now, blank or not, and is not "abandoned") and a note with NoteRevision
    rows (it said something once -- that history belongs in the archive's
    own grace period, via purge_expired_archives, not erased outright just
    because it was cleared back to nothing before anyone closed it).

    Runs the same "opportunistic, on the way into the page" way every other
    sweep in this module does -- no cron here, see purge_expired_archives.
    """
    from app.services import collab as collab_svc  # deferred: collab imports this module

    cutoff = utcnow() - timedelta(hours=hours)
    candidates = session.scalars(
        select(Note).where(
            Note.archived.is_(False), Note.is_template.is_(False),
            Note.created_at < cutoff,
        )
    ).all()
    removed = 0
    for note in candidates:
        if not is_empty_note(note):
            continue
        if collab_svc.has_live_session(note.id):
            continue
        has_history = session.scalar(
            select(func.count()).select_from(NoteRevision)
            .where(NoteRevision.note_id == note.id)
        ) or 0
        if has_history:
            continue
        session.delete(note)
        removed += 1
    if removed:
        session.flush()
    return removed


def delete_note(session: Session, note_id: int) -> bool:
    """Hard delete. Only reachable from the archive view now -- see
    archive_note() for what the wall's own delete button actually does."""
    note = session.get(Note, note_id)
    if note is None:
        return False
    session.delete(note)
    session.flush()
    return True


def _custom_sort_key(note: Note) -> tuple[bool, int, float]:
    """Ascending "My order" within ONE pinned/unpinned block -- see
    list_notes(order="custom") and reorder_note() below, the only two callers.

    A NULL sort_position sinks to the end of its block rather than sorting as
    0 (which would read as "top", the opposite of what a never-positioned row
    should do), tie-broken by created_at DESC -- the same stable fallback
    list_notes()'s own default order uses, for the notes most likely to still
    be missing one: nothing today leaves a live note without a position (the
    v23 backfill and create_note() both always assign one), so this only ever
    matters for a row that somehow arrived from outside that pair, and even
    then it sorts exactly where "Date" would have put it.
    """
    return (
        note.sort_position is None,
        note.sort_position if note.sort_position is not None else 0,
        -(note.created_at.timestamp() if note.created_at else 0.0),
    )


def _custom_group(
    session: Session, *, pinned: bool, exclude_id: int | None = None,
) -> list[Note]:
    """Every live (non-archived, non-template) note in ONE pinned/unpinned
    block, in today's "My order" -- GLOBAL, unfiltered by any tag or search a
    wall might currently be viewed through (see reorder_note()'s own
    docstring for why a reorder's positions are global even when the drag
    happened inside a filtered view).
    """
    rows = session.scalars(
        select(Note).where(
            Note.archived.is_(False), Note.is_template.is_(False),
            Note.kind == "note", Note.pinned.is_(pinned),
        )
    ).all()
    ordered = sorted((n for n in rows if n.id != exclude_id), key=_custom_sort_key)
    return ordered


def list_notes(
    session: Session, *, tag: str | None = None, q: str | None = None,
    archived: bool = False, shelved: bool | None = False, limit: int = 200,
    templates: bool | None = False, order: str = "date", kind: str | None = "note",
) -> list[Note]:
    """Newest first, pinned above everything -- or, with ``order="custom"``,
    "My order": pinned above everything still, but each block in whatever
    arrangement reorder_note() below last left it in rather than by date. Or,
    with ``order="updated"``/``"updated_asc"``, "Updated": pinned above
    everything still (same block convention as every other order this
    function offers), each block by ``updated_at`` -- most-recently-touched
    first for "updated", least-recently for "updated_asc". That second value
    is the owner's "click it again to see the other end" request: a plain
    ORDER BY direction flip, not a second independent axis, so it lives as one
    more value ``order`` can take rather than a separate parameter -- see the
    Updated chip in notes_body.html and _sort_chip's-worth of toggle logic in
    routers/ui.py for how a click on the same chip twice lands on each one.

    Ordering is the whole interaction model: the wall is a feed, and the thing
    you just wrote has to be the thing you see. Sorting by updated_at BY
    DEFAULT would make editing a six-month-old note yank it to the top, which
    is the opposite of what a feed of captures should do -- that's still true,
    which is why "date" (by created_at) stays the default and "Updated" is an
    opt-in beside it, for the person who specifically wants to know what they
    last touched. "My order" exists alongside both for the person who wants to
    hand-arrange the wall instead -- see the sort toggle in notes_body.html and
    _resolve_note_order in routers/ui.py for how a request or a device's own
    cookie picks between all three.

    `templates` is the is_template split, and it defaults CLOSED: a template
    is not a note the wall, a search, the homepage or an export's own "notes"
    folder should ever surface on its own, so every caller that doesn't say
    otherwise gets the wall's usual view with the library's contents left out
    of it. Pass True for the library's own listing (only templates), or None
    to see both -- the one caller that needs that is the archive-wide export
    folder and the archive's own hard-delete sweep, neither of which cares
    which side of the split an archived row started on.

    `kind` is the same closed-by-default shape as `templates`: a project
    item (Note.kind="item", see models.py) is not a note the wall, a search,
    the homepage or the "notes" export folder should ever surface -- Projects
    shows it instead (services/projects.py's own board/table/gantt readers
    query Note directly, not through this function). Every caller that
    doesn't say otherwise gets "note" only, which is why every existing call
    site in this codebase needed no changes when this parameter was added.
    Pass "item" for Projects' own use, or None to see both -- the one caller
    that needs that is ui_export_notes's archive/trash folder, which is a
    deleted note OR item either way.

    `shelved` is the split for the owner's own "put this away" archive (,
    migration v31) -- a state entirely separate from `archived`/Trash above.
    It defaults CLOSED, same shape as `templates`: False (the default) is the
    wall's own view and every other "what's currently active" reader (the
    homepage card, the pulse fingerprint, reminders), which must not surface
    a note the owner deliberately put away. Pass True to browse the archive itself
    (the one caller is the archive page), or None to see live AND shelved
    notes together -- that is what every SEARCH-shaped caller passes
    (/ui/search, the command palette, the link picker, `/api/v1/notes?q=`),
    because "always in search" was the other half of what asked
    for. A trashed note is never shelved (shelve_note()/archive_note() keep
    the two columns mutually exclusive), so this filter is meaningless
    for the `archived=True` view and every one of its callers passes
    `shelved=None` there rather than reasoning about the interaction.
    """
    stmt = select(Note).where(Note.archived.is_(bool(archived)))
    if shelved is not None:
        stmt = stmt.where(Note.shelved.is_(bool(shelved)))
    if templates is not None:
        stmt = stmt.where(Note.is_template.is_(bool(templates)))
    if kind is not None:
        stmt = stmt.where(Note.kind == kind)

    if tag:
        cleaned = clean_tag(tag)
        # LIKE against the JSON array text. The corpus is small and this avoids
        # a second table for something whose whole value is being weightless.
        stmt = stmt.where(
            func.lower(func.cast(Note.tags, String)).like(f'%"{cleaned}"%')
        )

    if q and q.strip():
        needle = f"%{q.strip().lower()}%"
        conditions = [
            func.lower(func.coalesce(Note.title, "")).like(needle),
            func.lower(Note.body).like(needle),
        ]
        # The note IDs are now visible on every tile, and typing one in is the
        # other half of that feature. When the search is an ID (like "#47" or
        # "47"), match by Note.id directly. The text match stays because a bare
        # number is also a perfectly good word to search note bodies for.
        match = re.match(r"^#?(\d+)$", q.strip())
        if match:
            conditions.append(Note.id == int(match.group(1)))
        stmt = stmt.where(or_(*conditions))

    if order == "custom":
        # Filtered in Python rather than by an ORDER BY expression: a NULLS
        # LAST that also ties to a second column is dialect-specific in a way
        # plain SQLite doesn't offer for free, and the wall this ever runs
        # against is bounded at a couple hundred notes -- the same trade-off
        # all_tags() above already makes for its own full scan.
        rows = list(session.scalars(stmt).all())
        pinned = sorted((n for n in rows if n.pinned), key=_custom_sort_key)
        unpinned = sorted((n for n in rows if not n.pinned), key=_custom_sort_key)
        return (pinned + unpinned)[:limit]

    if order in ("updated", "updated_asc"):
        # Same pinned-block convention as every order above: pinned notes stay
        # a block of their own at the top, each block independently sorted by
        # updated_at rather than the whole result flattened by it -- a pinned
        # note that hasn't been touched in months shouldn't fall in among
        # unpinned ones just because "Updated" is active.
        updated_col = Note.updated_at.asc() if order == "updated_asc" else Note.updated_at.desc()
        stmt = stmt.order_by(Note.pinned.desc(), updated_col, Note.id.desc())
        return list(session.scalars(stmt.limit(limit)).all())

    stmt = stmt.order_by(Note.pinned.desc(), Note.created_at.desc(), Note.id.desc())
    return list(session.scalars(stmt.limit(limit)).all())


def reorder_note(session: Session, note_id: int, before_id: int | None) -> bool:
    """Move one note to a new spot in "My order". `before_id` names the note
    the moved one should now sit directly ABOVE; None sends it to the end of
    its own pinned/unpinned block. Returns False (a no-op) for a note that
    doesn't exist, is archived, or is a template -- none of those are ever on
    a wall a drag could have happened on.

    PINNED RULE, enforced here rather than trusted from the client: a pinned
    note may only land among pinned notes, unpinned among unpinned. A
    `before_id` naming a note on the OTHER side of that line is CLAMPED to
    this note's own block instead of refused -- a completed drag gesture
    landing nowhere, because the one spot it named turned out illegal, is a
    worse experience than snapping it to the nearest legal spot, and
    notes.js's own no-drop cursor (dragover) is meant to stop this case
    before it ever reaches here anyway; the clamp is only the SERVER's half
    of that rule, for a stale drag or a race with another device re-pinning
    the target mid-gesture.

    `before_id` naming a note that no longer exists, or that isn't in this
    note's own block once the pinned check above resolves, falls back to
    "end of block" the same way -- a drag that raced a delete should still
    land somewhere sane rather than bouncing the whole gesture with a 4xx.

    GLOBAL positions: this is computed against EVERY live note in the
    relevant block, not just whatever a tag filter or a search happened to be
    showing when the drag started -- see _custom_group() above. Reordering
    inside a filtered wall is allowed and computes `before_id` from the
    nearest VISIBLE neighbour exactly as it would unfiltered; the number this
    writes still slots it in among every note in that block, filtered or not,
    which is the only sensible meaning "the wall's order" can have once a
    filter is only ever a view onto it.

    POSITIONING SCHEME: gap-based integers (REORDER_GAP apart at backfill and
    at every fresh placement -- see create_note()), not fractions -- the
    column is a plain SQLite INTEGER, so the scheme has to work in integers.
    An ordinary move floor-divides the gap between its two new neighbours and
    touches no row but the one that moved. That gap is finite, though: drag a
    note into the same slot enough times and its neighbours eventually end up
    1 apart with no integer between them. When that happens, this renumbers
    just the affected block back to even REORDER_GAP spacing before computing
    the move -- rare enough in practice, and cheap enough (one block, not the
    whole table), that doing it eagerly costs nothing worth avoiding.
    """
    note = session.get(Note, note_id)
    if note is None or note.archived or note.is_template or note.kind == "item":
        return False

    pinned = note.pinned
    before = session.get(Note, before_id) if before_id is not None else None
    if before is not None and (before.id == note.id or before.archived or before.is_template):
        before = None

    clamp_to_start = False
    if before is not None and before.pinned != pinned:
        if pinned:
            # A pinned note dropped past the pinned block's own end: as far
            # as it can go is the BOTTOM of the pinned block.
            before = None
        else:
            # An unpinned note dropped above/into the pinned block: as far as
            # it can go is the TOP of the unpinned block.
            clamp_to_start = True
            before = None

    siblings = _custom_group(session, pinned=pinned, exclude_id=note.id)

    def _renumber() -> None:
        for i, sib in enumerate(siblings):
            sib.sort_position = (i + 1) * REORDER_GAP
        session.flush()

    if any(sib.sort_position is None for sib in siblings):
        _renumber()

    if clamp_to_start:
        index = 0
    elif before is None:
        index = len(siblings)
    else:
        try:
            index = siblings.index(before)
        except ValueError:
            index = len(siblings)

    left = siblings[index - 1].sort_position if index > 0 else 0
    right = siblings[index].sort_position if index < len(siblings) else None

    if right is None:
        new_position = left + REORDER_GAP
    else:
        if right - left <= 1:
            _renumber()
            left = siblings[index - 1].sort_position if index > 0 else 0
            right = siblings[index].sort_position
        new_position = (left + right) // 2

    note.sort_position = new_position
    session.flush()
    return True


def all_tags(session: Session, limit: int = 60) -> list[tuple[str, int]]:
    """Every tag in use with its count, most-used first.

    Computed in Python rather than SQL: tags are a JSON array, the note count
    is in the hundreds, and a GROUP BY over json_each is a lot of machinery to
    save a millisecond.

    kind="note" only, same as list_notes()'s own default -- the wall's tag
    chips are for the wall, and an item's own tags belong to the board's own
    filter (services/projects.py's `hidden_tags`), not this list.
    """
    counts: dict[str, int] = {}
    for note in session.scalars(
        select(Note).where(Note.archived.is_(False), Note.kind == "note")
    ).all():
        for tag in note.tags or []:
            counts[tag] = counts.get(tag, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]


def toggle_task(session: Session, note: Note, index: int) -> bool:
    """Flip the nth `- [ ]` in a note's markdown, counting from zero.

    The source of truth is the note body, not the DOM: a checkbox you could tick
    without the stored markdown changing would be a lie about what the note
    says the moment you reloaded. Fenced code is skipped for the same reason the
    renderer skips it -- a `- [ ]` inside a code block is text about a checkbox,
    not one.
    """
    lines = (note.body or "").splitlines()
    seen = -1
    in_code = False

    for i, line in enumerate(lines):
        if _FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        match = _TASK_LINE.match(line)
        if not match:
            continue
        seen += 1
        if seen != index:
            continue
        mark = "x" if match.group(3).lower() == " " else " "
        lines[i] = f"{match.group(1)}{match.group(2)} [{mark}] {match.group(4)}"
        note.body = "\n".join(lines)
        note.updated_at = utcnow()
        session.flush()
        return True

    return False


def task_state(body: str | None, index: int) -> bool | None:
    """Whether the nth `- [ ]`/`- [x]` line (counting from zero, fenced code
    skipped) is currently checked, or None if there is no task at that
    index. Same walk as toggle_task, read-only -- so a caller that only
    wants to know a task's CURRENT state (see the API's task-check verb,
    which is asked for a state rather than a flip) never has to flip it
    first to find out.
    """
    seen = -1
    in_code = False
    for line in (body or "").splitlines():
        if _FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        match = _TASK_LINE.match(line)
        if not match:
            continue
        seen += 1
        if seen == index:
            return match.group(3).lower() == "x"
    return None


def task_progress(body: str | None) -> tuple[int, int] | None:
    """Done/total count of a note's `- [ ]` / `- [x]` lines, or None if it has
    none at all -- the wall tile shows nothing rather than a "0/0" badge on
    the vast majority of notes that were never a checklist.

    Walks fenced code the same way toggle_task above does, and reuses its
    _TASK_LINE pattern rather than a second one, so a checkbox this counts is
    exactly one toggle_task could flip.
    """
    done = 0
    total = 0
    in_code = False
    for line in (body or "").splitlines():
        if _FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        match = _TASK_LINE.match(line)
        if not match:
            continue
        total += 1
        if match.group(3).lower() == "x":
            done += 1
    return (done, total) if total else None


# ------------------------------------------------------------ AI check-ins
#
# "@claude" in a note's body is a hook for an EXTERNAL agent (running in
# an AI agent on the LAN, not in this app) to notice and answer -- this app stays
# AI-free and only provides the surgical write verbs an agent needs so it
# never has to send a whole body back: append_to_body() below (used by
# POST /api/v1/notes/{id}/append) and toggle_task() above (used by
# POST /api/v1/notes/{id}/tasks/{index}). Finding the mentions themselves is
# find_mentions() below. The answer convention -- an attributed blockquote,
# then flipping the marker to "@claude ✓" -- lives in docs_content.py,
# not here: this module only has to make the marker findable and the write
# surgical, never enforce how an agent answers.

_HEADING_LINE = re.compile(r"^(#{1,6})\s+(.*)$")

# Same grammar app/services/markdown.py::_MENTION renders: "@handle" (any
# actor handle, ^[a-z0-9_-]{2,32}$), at a word boundary, optionally followed
# by " ✓" (a literal space then U+2713 CHECK MARK) which is what marks it
# resolved. Kept as its own copy rather than an import -- markdown.py's copy
# runs over one already html-escaped, code-stashed line of a rendered note;
# this one runs over raw markdown source, and the two have no code to share
# beyond the pattern text itself matching.
#
# The GRAMMAR is shared with the feed's own multi-actor mentions (Phase 2),
# but this module's own hook predates actors and stays scoped to exactly one
# handle: _count_mentions below only counts a captured handle of "claude",
# same as the old @claude-only pattern did before generalising the regex
# text. Nothing here resolves OTHER handles to actors -- that is
# services/posts.py's job for the feed, over its own copy of this pattern in
# markdown.py.
_MENTION = re.compile(r"(?<![\w@])@([a-z0-9_-]{2,32})(?: ✓)?(?!\w)", re.IGNORECASE)
_RESOLVED_MENTION = re.compile(r"(?<![\w@])@([a-z0-9_-]{2,32}) ✓(?!\w)", re.IGNORECASE)


def _find_heading_section(lines: list[str], heading: str) -> tuple[int, int] | None:
    """The (start, end) line-index range of one heading's SECTION -- the
    lines after the FIRST heading whose text matches `heading`
    case-insensitively (any level), up to but not including the next heading
    at the SAME OR HIGHER level (fewer '#'s). `end` is len(lines) if nothing
    ends it. None if no heading in the body matches at all.

    Fenced code is walked past rather than read, same as toggle_task and
    extract_tags above -- a line that looks like "# heading" inside a code
    block is text about a heading, not one.
    """
    needle = heading.strip().lower()
    in_code = False
    found_at: int | None = None
    found_level: int | None = None
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        match = _HEADING_LINE.match(line)
        if not match:
            continue
        level = len(match.group(1))
        if found_at is None:
            if match.group(2).strip().lower() == needle:
                found_at = i
                found_level = level
            continue
        if level <= found_level:  # type: ignore[operator]
            return (found_at + 1, i)
    if found_at is None:
        return None
    return (found_at + 1, len(lines))


def append_to_body(body: str, markdown: str, under: str | None = None) -> str:
    """Pure body-transform: `markdown` appended to the end of the body, or --
    with `under` -- to the end of that heading's own section. No side effects,
    no session; the only thing that turns this into a write is update_note()
    via append_to_note() below, which is what gives it history, the `files`
    tag reconciliation and everything else every other write path gets for
    free.

    Raises ValueError(under) if `under` names a heading the body doesn't have,
    so the router can 404 naming it rather than silently appending somewhere
    the caller didn't ask for.
    """
    body = body or ""
    markdown = markdown.strip("\n")

    if under is None:
        # rstrip rather than a check for "did the body already end in a
        # blank line": however much trailing whitespace the body already
        # had, exactly one blank line separates it from what's appended --
        # never a stack of them from a note that had already picked up a
        # few blank lines at its end.
        stripped = body.rstrip()
        if not stripped:
            return markdown
        return f"{stripped}\n\n{markdown}"

    lines = body.split("\n")
    section = _find_heading_section(lines, under)
    if section is None:
        raise ValueError(under)
    start, end = section

    # Trim trailing blanks INSIDE the section first, so a section that
    # already picked up a few blank lines at its end (from an earlier
    # append, say) still gets exactly one separator rather than a stack.
    trimmed_end = end
    while trimmed_end > start and lines[trimmed_end - 1].strip() == "":
        trimmed_end -= 1

    before = lines[:trimmed_end]
    after = lines[end:]

    out = list(before)
    if before and before[-1].strip() != "":
        out.append("")
    out.extend(markdown.split("\n"))
    if after:
        out.append("")
        out.extend(after)
    return "\n".join(out)


def append_to_note(
    session: Session, note: Note, *, markdown: str, under: str | None = None,
    actor_device: str | None = None, actor_source: str = "api",
) -> Note:
    """append_to_body() run through the normal update_note() write path, so
    merge-with-live-collab (a live editor session notices the change on its
    next periodic recheck, the same way an API PATCH already does -- see
    collab.py's WAIT_DB_RECHECK_S), history snapshots, the `files` tag rule
    and tags-recomputed-from-body all apply with zero new machinery.
    """
    new_body = append_to_body(note.body or "", markdown, under)
    return update_note(
        session, note, body=new_body, actor_device=actor_device, actor_source=actor_source,
    )


def _count_mentions(body: str) -> tuple[int, int]:
    """(total, resolved) "@claude" markers in `body` -- fenced code skipped
    line-by-line (the _FENCE convention this module already uses for tasks
    and tags), inline code and markdown link/image targets blanked out on
    every scannable line the same way extract_tags() blanks them before
    scanning for #tags, so a marker somebody is only talking ABOUT --
    quoting it in a code sample, say -- is never counted as a real one.

    _MENTION/_RESOLVED_MENTION now match ANY handle (see their own comment
    above), so every match is filtered down to the literal handle "claude" --
    this function's whole contract predates actors and stays exactly what it
    was: a check-in hook named "claude", not a general mentions count.
    """
    total = 0
    resolved = 0
    in_code = False
    for line in (body or "").splitlines():
        if _FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        scannable = re.sub(r"`[^`]+`", " ", line)
        # An escaped "\@claude" is markdown.py's own literal-text convention
        # (see _ESCAPED_INLINE there) -- blanked here the same way inline
        # code is, so a marker somebody deliberately wrote OUT of is never
        # counted as one still open.
        scannable = re.sub(r"\\@", "  ", scannable)
        total += sum(1 for m in _MENTION.finditer(scannable) if m.group(1).lower() == "claude")
        resolved += sum(
            1 for m in _RESOLVED_MENTION.finditer(scannable) if m.group(1).lower() == "claude"
        )
    return total, resolved


def find_mentions(session: Session, *, open_only: bool = False) -> list[dict[str, Any]]:
    """Every non-archived, non-template note whose body carries an "@claude"
    marker (see _MENTION above), with its mention/open counts -- the answer
    to "what does an agent need to look at right now".

    "Open" vs "resolved" is IN-BODY, zero schema: a mention reading
    "@claude ✓" is resolved, and flipping it is the answering agent's own
    job (documented in docs_content.py, not enforced here). This only counts
    what the body already says.
    """
    results: list[dict[str, Any]] = []
    for note in session.scalars(
        select(Note).where(Note.archived.is_(False), Note.is_template.is_(False))
    ).all():
        total, resolved = _count_mentions(note.body or "")
        if not total:
            continue
        open_count = total - resolved
        if open_only and open_count <= 0:
            continue
        results.append({
            "id": note.id, "title": note.title, "updated_at": note.updated_at,
            "mention_count": total, "open_count": open_count,
        })
    results.sort(key=lambda r: r["updated_at"], reverse=True)
    return results


# --------------------------------------------------------------- reminders


def reminders_today(session: Session, *, hidden_tags: set[str] | None = None) -> list[Note]:
    """Every live note whose reminder is still waiting and falls on today,
    the owner's-timezone today -- the homepage Today card's own row (slice 9F).

    Not due_reminders_tick's own "remind_at <= now" (that's "due right now,
    across all time" -- a reminder set for last week that somehow never
    fired would count) -- this is "scheduled for a moment somewhere in
    today's 24 hours", which is what a glance at the homepage actually wants
    to answer: "what's coming up today", not "what's overdue". A reminder
    already pushed (remind_sent_at set) is left out for the same reason the
    Posts card's own unread pill only counts what hasn't been seen yet --
    the point already landed once.
    """
    from zoneinfo import ZoneInfo

    from app.config import settings

    now_local = utcnow().astimezone(ZoneInfo(settings.tz))
    start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    start = start_local.astimezone(UTC)
    end = end_local.astimezone(UTC)

    notes = session.scalars(
        select(Note).where(
            Note.archived.is_(False),
            # A note the owner put away (own archive, not Trash) is not
            # top of mind by definition -- see Note.shelved's own docstring
            # -- so it gets no push either, same treatment as `archived`
            # above and is_template below.
            Note.shelved.is_(False),
            Note.is_template.is_(False),
            Note.remind_at.isnot(None),
            Note.remind_at >= start,
            Note.remind_at < end,
            Note.remind_sent_at.is_(None),
        ).order_by(Note.remind_at)
    ).all()
    if not hidden_tags:
        return list(notes)
    return [n for n in notes if not (hidden_tags & set(n.tags or []))]


def due_reminders_tick(session: Session) -> int:
    """Push every note whose reminder has come due, once each. Returns how
    many were processed.

    "Due" is remind_at <= now, remind_sent_at IS NULL, and not archived --
    archiving a note is deliberately not a reason to also clear remind_at
    (restoring it before it fires should still fire), but it should not push
    a reminder for a note nobody can currently see on the wall.

    remind_sent_at is stamped for every note this looks at, REGARDLESS of
    whether notify() actually sent anything. notify() already writes its own
    Notification row -- sent, failed, or suppressed (quiet hours, or ntfy not
    configured) -- so that trade-off is not losing the audit trail, it is
    choosing not to retry. The alternative, stamping only on an actual send,
    turns a reminder set during quiet hours into a tick-every-~30s retry loop
    until quiet hours end, which is worse for the person than a reminder that
    tried once, was suppressed, and is now done.

    notify() is contracted to never raise -- it wraps its own body in a
    try/except (see services/notify.py) -- but this loop wraps each call
    anyway, and per-note rather than around the whole loop: notify() breaking
    that contract on one note must not also skip the note after it, and this
    is what a caller (the reminder loop's own tick, or a test standing in for
    it) relies on to keep the batch moving.
    """
    now = utcnow()
    due = session.scalars(
        select(Note).where(
            Note.archived.is_(False),
            # Same "not top of mind" exclusion reminders_today above applies --
            # see Note.shelved's own docstring in models.py.
            Note.shelved.is_(False),
            # A template is never ON the wall, so a reminder set before it was
            # saved as a template (or one that somehow got set while it was
            # already a template) must not fire either -- there is no note
            # visible anywhere for the push to be "about". set_template()
            # itself doesn't clear remind_at on the way in, on purpose:
            # moving it back to notes should not have silently lost a
            # reminder that was legitimately waiting its turn.
            Note.is_template.is_(False),
            Note.remind_at.isnot(None),
            Note.remind_at <= now,
            Note.remind_sent_at.is_(None),
        )
    ).all()
    for note in due:
        try:
            title = f"Reminder: {(note.title or '').strip() or 'untitled note'}"
            body = md.plain_text(note.body)
            # click_url is left unset. ntfy's Click header wants an absolute
            # URL to open on tap, and this app has no notion of its own
            # externally-reachable address at runtime -- the LAN host:port in
            # DEPLOY.md / docs_content.py's BASE_URL is a placeholder the
            # operator fills in by hand for the docs, never a setting this
            # process can read. A relative "/notes?note=<id>" would resolve
            # against the ntfy SERVER's own origin, not this one, so it
            # would open a dead link on tap -- worse than a notification
            # with no link at all. (There were also no other notify()
            # callers in the codebase to mirror a convention from -- this is
            # the first one.)
            notify(session, title=title, body=body)
        except Exception as exc:  # noqa: BLE001 -- see the docstring above
            log.warning("reminder notify failed for note %s: %s", note.id, exc)
        note.remind_sent_at = now
    if due:
        session.flush()
    return len(due)


# Whether the reminder loop spawns its own daemon thread at all. The test
# seam weather.py's REFRESH_IN_BACKGROUND is -- tests flip this off (see
# tests/conftest.py) and drive due_reminders_tick() directly, because a real
# ~30s-interval thread ticking against the test database while assertions run
# against those same rows is exactly the kind of flake nobody could reproduce.
REMINDER_LOOP_ENABLED = True

# How often the loop wakes up to check. Reminders are set to the minute at
# the finest, so this does not need to be tighter than it is -- it only needs
# to be short enough that "due" reads as "now" to whoever is looking at their
# phone.
REMINDER_TICK_SECONDS = 30

# How often the SAME loop also runs housekeeping (see housekeeping_tick
# below). An hour, not 30s: none of those sweeps are time-critical the way a
# reminder is, and running them 120x more often than they need to be would
# just be 120x more log noise on a bad tick for no benefit.
HOUSEKEEPING_TICK_SECONDS = 3600


def _reminder_loop(stop: threading.Event) -> None:
    """The body of the daemon thread. Runs off the request thread entirely
    -- there is no request, this starts from app/main.py's lifespan -- so it
    opens its own Session per tick rather than being handed one: a
    SQLAlchemy Session is not thread-safe and nothing else here would even
    have one alive across a 30s sleep.

    Every tick is wrapped in its own try/except: one bad tick (a notify()
    call that somehow still raised, a transient DB error) must never end the
    loop for the rest of the process's life, the same rule weather.py's own
    background refresh follows.

    Housekeeping rides the same thread rather than getting its own, on its
    own slower cadence (see HOUSEKEEPING_TICK_SECONDS): one daemon thread to
    reason about instead of two, and `last_housekeeping` starting at 0 means
    the very first iteration always runs it -- a fresh boot gets the sweep
    immediately rather than waiting an hour for its first pass.
    """
    last_housekeeping = 0.0
    while not stop.is_set():
        try:
            with session_scope() as session:
                due_reminders_tick(session)
        except Exception as exc:  # noqa: BLE001 -- a bad tick must not kill the loop
            log.warning("reminder loop tick failed: %s", exc)

        now = time.monotonic()
        if now - last_housekeeping >= HOUSEKEEPING_TICK_SECONDS:
            last_housekeeping = now
            try:
                with session_scope() as session:
                    housekeeping_tick(session)
            except Exception as exc:  # noqa: BLE001 -- a bad tick must not kill the loop
                log.warning("housekeeping tick failed: %s", exc)

        stop.wait(REMINDER_TICK_SECONDS)


def housekeeping_tick(session: Session) -> None:
    """The daemon's guarantee that the sweeps below happen at least once an
    hour, whether or not anyone opens the page that used to be the only thing
    that ran them.

    Before this, purge_expired_archives / purge_trashed_assets /
    trash_orphaned_uploads / sweep_empty_notes only ran opportunistically on
    the way into /notes (see ui.py::section_page), and purge_weather_history
    only ran on the way into /weather -- fine for a house someone opens every
    day, not fine for the week nobody clicks Notes and the archive just grows.
    The page-open calls stay; they're cheap and tests rely on them. This is
    the guarantee underneath them, not a replacement.

    One session, one commit, same rollback-on-failure shape as the page-open
    callers -- a sweep that goes wrong must cost nothing beyond itself, and
    must never take the reminder tick sharing this loop iteration down with
    it (see the try/except around this call in _reminder_loop).
    """
    from app.services import bookmarks as bookmarks_svc  # deferred: same reasoning as the two imports below
    from app.services import lists as lists_svc  # deferred: lists.py imports this module (retention_days)
    from app.services import projects as projects_svc  # deferred: projects.py imports this module
    from app.services import weather as weather_svc  # deferred: notes.py is imported well before weather is needed anywhere else in this module

    purge_expired_archives(session)
    purge_trashed_assets(session)
    trash_orphaned_uploads(session)
    sweep_empty_notes(session)
    lists_svc.purge_expired_trashed_boards(session)
    weather_svc.purge_weather_history(session)
    projects_svc.projects_digest_tick(session)
    bookmarks_svc.fetch_icons_tick(session)
    session.commit()


def start_reminder_loop() -> threading.Event:
    """Starts the daemon thread (unless REMINDER_LOOP_ENABLED is off) and
    hands back the Event that stops it. Called once from app/main.py's
    lifespan, before yield; the Event is set() after yield to stop it."""
    stop = threading.Event()
    if REMINDER_LOOP_ENABLED:
        threading.Thread(target=_reminder_loop, args=(stop,), daemon=True).start()
    return stop


# ------------------------------------------------------------------ uploads


def is_image(content_type: str) -> bool:
    return (content_type or "").lower() in ALLOWED_IMAGE_TYPES


def upload_extension(content_type: str, original_name: str | None) -> str:
    """The extension to store the file under.

    An image's extension comes from its allowlisted content type, never from the
    name. Everything else falls back to the name's own suffix, because there is
    no allowlist to look a .dwg up in -- but the suffix is pattern-checked and
    dropped entirely if it looks like anything other than a plain extension, so
    a name from outside still cannot choose an arbitrary string on disk.
    """
    known = ALLOWED_IMAGE_TYPES.get((content_type or "").lower())
    if known:
        return known
    _, ext = os.path.splitext(original_name or "")
    ext = ext.lower()
    if not _SAFE_EXT.match(ext):
        return ".bin"
    if ext in BLOCKED_UPLOAD_EXTENSIONS:
        raise ValueError(f"'{ext}' files can't be attached -- a browser would run them")
    return ext


def store_upload(
    session: Session, *, data: bytes, content_type: str, original_name: str | None,
    note_id: int | None = None, images_only: bool = False,
) -> NoteAsset:
    """Write an upload to the data volume and record it.

    The stored name is random, not the uploaded one: two phone screenshots are
    both IMG_0001.png, and a filename that came from outside has no business
    deciding a path on disk. The original travels in `original_name`, which is
    display text and never touches the filesystem.
    """
    content_type = (content_type or "").lower()
    image = is_image(content_type)
    if images_only and not image:
        raise ValueError(f"unsupported image type '{content_type}'")

    extension = upload_extension(content_type, original_name)
    cap = MAX_UPLOAD_BYTES if image else MAX_ATTACHMENT_BYTES
    if len(data) > cap:
        raise ValueError(
            f"{'image' if image else 'file'} is larger than {cap // (1024 * 1024)}MB"
        )
    if not data:
        raise ValueError("empty upload")

    filename = f"{secrets.token_urlsafe(16)}{extension}"
    with open(os.path.join(media_dir(), filename), "wb") as fh:
        fh.write(data)

    asset = NoteAsset(
        filename=filename,
        original_name=(original_name or "")[:255] or None,
        content_type=content_type or "application/octet-stream",
        size_bytes=len(data),
        note_id=note_id,
    )
    session.add(asset)
    session.flush()
    return asset


class UploadTooLarge(ValueError):
    """A streamed attachment went over MAX_ATTACHMENT_BYTES mid-transfer.

    Its own class rather than a plain ValueError so the route can hand this
    one back as 413 (too large) and everything else -- a blocked extension,
    an empty body -- back as the 422 (bad request) it already was. Still a
    ValueError underneath, so any code that only ever meant to catch
    store_upload()'s validation errors in general keeps working unchanged.
    """


# Chunk size for streaming an attachment to disk in store_upload_stream().
# Big enough that a multi-gigabyte file isn't dominated by per-call overhead,
# small enough that only a sliver of it is ever off the wire and in memory
# at once -- which is the entire point now that MAX_ATTACHMENT_BYTES no
# longer bounds anything real.
ATTACHMENT_CHUNK_BYTES = 4 * 1024 * 1024


def _silently_remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


async def store_upload_stream(
    session: Session, *, upload: Any, content_type: str, original_name: str | None,
    note_id: int | None = None,
) -> NoteAsset:
    """Write a non-image attachment to disk one chunk at a time.

    store_upload() above reads its whole `data` argument into memory before
    it ever sees a byte limit -- fine at the 12MB image cap, and it was fine
    at the old 256MB attachment cap. It is not fine at 1000GB: `await
    file.read()` on a body that size is a guaranteed OOM on the little server
    this app runs on. So this is a different shape entirely -- `upload` is
    anything with an async `read(n)` (an UploadFile qualifies), and the bytes
    it hands back are written straight through to a temp file and never held
    as one big buffer.

    The cap is still enforced, just DURING the stream instead of after a full
    read: the moment the running total passes MAX_ATTACHMENT_BYTES this
    raises UploadTooLarge and the partial temp file is removed -- there is
    never a byte on disk under a name a /media link could reach until the
    whole transfer finished under the cap.

    The temp file lives in the same directory as the final one and is moved
    into place with os.replace(), which is atomic on the same filesystem --
    so a request that dies mid-stream (network drop, this function's own
    cap check, anything) never leaves a half-written file sitting under the
    random name callers are about to treat as complete.

    Naming and sizing follow store_upload()'s own rules exactly: a random
    name that owes nothing to the content or the original filename, the
    extension decided by upload_extension() the same way, and size_bytes read
    off how much was actually written rather than trusted from any header.
    """
    content_type = (content_type or "").lower()
    if is_image(content_type):
        # Nothing calls this with an image today -- the router keeps that
        # path on the buffered, fully-read store_upload() above, where 12MB
        # in memory is cheap. Defensive rather than reachable: the two paths
        # must never quietly swap caps just because a caller got this wrong.
        raise ValueError(f"unsupported image type '{content_type}'")

    # Decided (and, for a blocked extension, refused) before anything is
    # opened on disk -- there is nothing to clean up yet if this raises.
    extension = upload_extension(content_type, original_name)
    cap = MAX_ATTACHMENT_BYTES

    directory = media_dir()
    tmp_path = os.path.join(directory, f".tmp-{secrets.token_urlsafe(16)}")
    written = 0
    try:
        fh = await run_in_threadpool(open, tmp_path, "wb")
        try:
            while True:
                chunk = await upload.read(ATTACHMENT_CHUNK_BYTES)
                if not chunk:
                    break
                written += len(chunk)
                if written > cap:
                    raise UploadTooLarge(
                        f"file is larger than {cap // (1024 ** 3)}GB"
                    )
                await run_in_threadpool(fh.write, chunk)
        finally:
            await run_in_threadpool(fh.close)
    except Exception:
        await run_in_threadpool(_silently_remove, tmp_path)
        raise

    if written == 0:
        await run_in_threadpool(_silently_remove, tmp_path)
        raise ValueError("empty upload")

    filename = f"{secrets.token_urlsafe(16)}{extension}"
    await run_in_threadpool(os.replace, tmp_path, os.path.join(directory, filename))

    asset = NoteAsset(
        filename=filename,
        original_name=(original_name or "")[:255] or None,
        content_type=content_type or "application/octet-stream",
        size_bytes=written,
        note_id=note_id,
    )
    session.add(asset)
    session.flush()
    return asset


# Uploads get the same 30-day grace a note does. Deleting the bytes the moment
# a link leaves a body would make an undo impossible, and "I removed the wrong
# attachment" is exactly as recoverable a mistake as "I deleted the wrong note".
TRASH_DIRNAME = ".trash"
# The default. The live value is kv_setting["archive_days"], editable in
# Settings, and it governs everything archived: notes, removed attachments,
# and deleted files on the NAS.
TRASH_DAYS = 90


def retention_days(session: Session) -> int:
    row = session.get(KVSetting, "archive_days")
    try:
        days = int(row.value) if row is not None else TRASH_DAYS
    except (TypeError, ValueError):
        days = TRASH_DAYS
    # A zero would purge on the way in, which is a delete button wearing an
    # archive's clothes; a decade is not an archive either.
    return max(1, min(days, 3650))


def trash_dir() -> str:
    path = os.path.join(media_dir(), TRASH_DIRNAME)
    os.makedirs(path, exist_ok=True)
    return path


def trash_asset(session: Session, filename: str) -> bool:
    """Move an upload to the media trash. Returns whether it was there to move.

    The ROW survives, marked with trashed_at. The archive needs to show what
    was deleted, and the original filename only exists on the row -- the name
    on disk is random by design.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}\.[a-zA-Z0-9]{1,12}", filename or ""):
        return False
    source = asset_path(filename)
    row = session.scalar(select(NoteAsset).where(NoteAsset.filename == filename))
    if row is not None:
        row.trashed_at = utcnow()
    if source is None:
        return False
    try:
        os.replace(source, os.path.join(trash_dir(), filename))
    except OSError:
        return False
    return True


def trashed_assets(session: Session) -> list[NoteAsset]:
    """Removed attachments still inside their grace period, newest first."""
    return list(session.scalars(
        select(NoteAsset)
        .where(NoteAsset.trashed_at.is_not(None))
        .order_by(NoteAsset.trashed_at.desc())
    ).all())


def delete_asset_now(session: Session, filename: str) -> bool:
    """Purge one trashed upload immediately -- the archive's own delete."""
    row = session.scalar(select(NoteAsset).where(NoteAsset.filename == filename))
    if row is None or row.trashed_at is None:
        return False
    path = os.path.join(trash_dir(), filename)
    try:
        os.remove(path)
    except OSError:
        pass
    session.delete(row)
    return True


def empty_asset_trash(session: Session) -> int:
    """Everything, now. The "delete archive" button."""
    return sum(1 for row in trashed_assets(session)
               if delete_asset_now(session, row.filename))


def purge_trashed_assets(session: Session, days: int | None = None) -> int:
    """Delete trashed uploads past their grace period. Opportunistic, like the
    note archive purge -- this app runs no cron. Never raises.

    Driven by trashed_at on the row rather than by a timestamp in the filename:
    the row is the record now, and it is the thing Settings' retention value
    can be compared against without re-parsing names.
    """
    days = retention_days(session) if days is None else days
    cutoff = utcnow() - timedelta(days=days)
    removed = 0
    for row in trashed_assets(session):
        if ensure_utc(row.trashed_at) >= cutoff:
            continue
        if delete_asset_now(session, row.filename):
            removed += 1
    return removed


# Every /media/<name> link in a body, which is how an orphan is spotted.
_MEDIA_LINK = re.compile(r"/media/([A-Za-z0-9_-]{8,64}\.[a-zA-Z0-9]{1,12})")


def assets_in(body: str) -> set[str]:
    return set(_MEDIA_LINK.findall(body or ""))


def referenced_assets(session: Session) -> set[str]:
    """Every upload some stored body still points at.

    Two tables, because two of them hold agent- or user-written markdown that
    can carry a /media link: a note and an AI post. (A third, the retired briefing items, became posts and are read here too.) Missing one would make the orphan sweep bin a file that is genuinely
    in use, so this errs toward reading more bodies rather than fewer -- they
    are small and this runs once per notes page load.
    """
    from app.models import Post

    found: set[str] = set()
    for column in (Note.body, Post.body):
        for (body,) in session.execute(select(column)):
            found |= assets_in(body)
    return found


# An upload is written to the volume the moment it is dropped, before the note
# that will link to it exists -- that is what makes the preview appear. So a
# file with nothing pointing at it is not yet evidence of anything; it is only
# an orphan once it has had a generous chance to be saved.
ORPHAN_GRACE_HOURS = 24


def trash_orphaned_uploads(session: Session, *, hours: int = ORPHAN_GRACE_HOURS) -> int:
    """Bin uploads that no body ever came to link to.

    Drop a file on the composer, then close the tab without saving, and the
    bytes stay on the volume forever. trash_orphaned_assets never sees these:
    it compares one body against its own previous version, and this file was
    never in any body to begin with.

    They go to the trash rather than straight out, so a false positive here
    shows up in the archive as a recoverable file instead of a silent deletion.
    """
    cutoff = utcnow() - timedelta(hours=hours)
    referenced = referenced_assets(session)
    stale = session.scalars(
        select(NoteAsset).where(
            NoteAsset.trashed_at.is_(None), NoteAsset.created_at < cutoff
        )
    ).all()
    return sum(
        1 for row in stale
        if row.filename not in referenced and trash_asset(session, row.filename)
    )


def trash_orphaned_assets(session: Session, *, before: str, after: str) -> int:
    """Bin the uploads a body used to link to and no longer does.

    Called on every note edit. Without it, removing an attachment leaves the
    file on the volume forever with nothing pointing at it -- which is the bug
    the "give the option to remove a file from a note" request is really about:
    the option is worth nothing if the bytes stay.
    """
    gone = assets_in(before) - assets_in(after)
    return sum(1 for name in gone if trash_asset(session, name))


def trashed_asset_path(filename: str) -> str | None:
    """Resolve a filename inside the media trash.

    Separate from asset_path rather than a fallback inside it: everywhere that
    resolves a LIVE upload must keep answering None for a trashed one, or
    "is this still attached" silently becomes "does this still exist". Only the
    media route consults both, and only so the archive can hand the file back --
    an archive you cannot retrieve from is a slower delete.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}\.[a-zA-Z0-9]{1,12}", filename or ""):
        return None
    base = trash_dir()
    path = os.path.realpath(os.path.join(base, filename))
    if not path.startswith(os.path.realpath(base) + os.sep):
        return None
    return path if os.path.isfile(path) else None


def asset_path(filename: str) -> str | None:
    """Resolve a stored filename to a path, refusing anything that isn't one.

    The name comes out of a URL, so it is checked against the shape this module
    generates rather than merely sanitised -- no separators, no dots, no
    traversal, and the resolved path has to still be inside the media directory.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}\.[a-zA-Z0-9]{1,12}", filename or ""):
        return None
    base = media_dir()
    path = os.path.realpath(os.path.join(base, filename))
    if not path.startswith(os.path.realpath(base) + os.sep):
        return None
    return path if os.path.isfile(path) else None
