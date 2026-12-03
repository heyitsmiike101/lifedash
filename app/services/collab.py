"""Live co-editing for the Notes wall: two devices with the same note open,
both typing, neither one silently losing a paragraph.

Why no websockets: this app runs one uvicorn worker with sync routes served
out of a threadpool -- see nas.py's ContextVar for what a module-level socket
registry gets wrong in that shape of app. A poll every ~1.2s is the whole
transport instead. Slower than a socket, true -- and also nothing to hold
open, nothing to reconnect, and no second process to run it. The client
(built separately) sends its body whenever it is dirty and this module
answers with whatever changed since; joining, pushing, pulling and proving
you are still there are one round trip, not four.

Why line-level diff3 and not a CRDT: a CRDT earns its keep when strangers can
edit for hours without ever comparing notes, and running one needs a client
library and a build step -- this app has neither, on purpose (see the note on
markdown.py about hand-rolling rather than depending). What this app actually
has is two people on two devices, each one watching the OTHER one's cursor
move across the page as they type. That is a much easier problem: two people
GUIDED BY VISIBLE CURSORS rarely contest one line, so a merge only has to be
good enough for the common, disjoint case and can afford to be crude about the
rare one. When two edits really do land on the same line, the incoming write
wins that line -- never the whole document -- and the loser can see it happen,
because they were watching the cursor that just typed over them.

Why in-memory and not a table: a collab session is presence, not data. It is
who has this note open, where their cursor sits, and the merge history needed
to resolve the next push -- none of which means anything once every device has
closed the note. The NOTE is the data, and every merge this module computes is
committed to it in the same request that computed it (see the comment on
handle_sync's step 2 for the one exception, which turns out not to be one). So
a restart costs nothing: the registry below is empty again, and the next poll
from every open tab just rejoins.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy.orm import Session

from app.models import Note
from app.services import notes as notes_svc
from app.util import ensure_utc

# Eight-ish would still read as a strip of colour; six is plenty for a note
# that in practice has one or two other people looking at it at once, and
# matching notes.py's NOTE_COLORS count kept the two menus from needing to be
# reconciled with each other.
PALETTE = ["#4f9dff", "#35c46a", "#e0b23c", "#e05c5c", "#b07fe8", "#4fc3c8"]
CURSOR_TTL_S = 8       # a cursor unseen this long is a closed tab, not a person
SESSION_IDLE_S = 120   # a session with no cursors this long is garbage
MAX_BASES = 64         # merge bases kept per note; older pushes get lost_base

# Long-poll tuning. A `wait=True` sync that finds nothing new does not answer
# right away -- it PARKS on the session's condition variable until something
# changes or the clock below runs out. That is the entire difference between
# "a remote edit shows up on the next ~1.2s tick" and "a remote edit shows up
# the moment this process notices it".
WAIT_TIMEOUT_S = 20
# How many syncs may be parked in the wait loop for one note at once. Bounded
# because Starlette's sync routes run in an AnyIO threadpool whose default
# size is 40 threads, shared by every request this process serves -- NAS
# browsing included, see nas.py. Eight parked waiters on the hottest note in
# the building is a fifth of that pool and still leaves four-fifths of it
# free for everything else; a ninth caller is refused the wait (see
# handle_sync) and its client falls back to interval polling instead of
# taking a ninth thread.
MAX_WAITERS_PER_NOTE = 8
# How often a parked waiter wakes ON ITS OWN, with nothing having notified it,
# to poll the DATABASE -- not another device's sync -- for a write that
# bypassed this module entirely (an agent's PATCH to /api/v1/notes/{id}).
# That path has no idea a session or a Condition exists, so nothing ever
# calls notify_all() for it; this recheck is what still gets it in front of
# every open editor within about two seconds instead of whenever a human
# next happens to type.
WAIT_DB_RECHECK_S = 2.0


# ------------------------------------------------------------------ merge3


def merge3(base: str, mine: str, theirs: str) -> str:
    """Line-level three-way merge of `base` -> `mine` and `base` -> `theirs`.

    Classic diff3 walk, done with difflib instead of an actual diff3 binary:
    diff `base` against each side with SequenceMatcher, throw away the parts
    both sides left alone, and for every place either side touched, decide
    what survives. Lines only -- a merge that looked inside a line would need
    a cursor-accurate model of what a person meant by a half-typed word, which
    is a much harder problem than this one needs to be.

    The policy for a region where both sides changed the same base lines,
    stated exactly, because it is the one paragraph in this module worth
    getting right:

    * only mine changed -> take mine's lines.
    * only theirs changed -> take theirs' lines.
    * both changed IDENTICALLY -> take it once. (No code branch for this one:
      "mine wins" below already produces the same text, because mine and
      theirs agree.)
    * both changed differently:
      - if BOTH sides only INSERTED at the same base gap -- neither one
        consumed a base line -- keep BOTH insertions, theirs' first and then
        mine's. This is "two people appending list items at the same spot",
        and losing either one would be exactly the paragraph-loss this
        feature exists to prevent. git would conflict here; there is no human
        to show conflict markers to mid-keystroke, so both survive instead.
      - otherwise -- an overlapping CHANGE to base lines -- mine wins the
        region: the incoming keystroke is the most recent human intent, the
        loser can see it happen because cursors are visible, and what is lost
        is one contested run of lines, never the document.

    `mine` is not "the client" in any fixed sense -- it is whichever side the
    caller wants to win a contested region. handle_sync calls this twice, with
    the two sides swapped: once with the pushing device as `mine` (its
    keystroke is the most recent thing that happened), and once, folding an
    external write, with that write as `mine` (see the comment there for why
    the caller can even get away with treating an external write that simply).

    Trailing newline is not tracked separately -- both inputs are split with
    splitlines() and the result is rejoined with "\\n", so a body with no
    trailing newline goes in and comes out with none, which is the shape every
    body in this app already has.
    """
    base_lines = base.splitlines()
    mine_lines = mine.splitlines()
    theirs_lines = theirs.splitlines()

    def hunks(target: list[str], side: str) -> list[tuple[int, int, str, list[str]]]:
        # autojunk=False: SequenceMatcher's "popular line is probably junk"
        # heuristic is tuned for source code with long unique lines, not
        # short repeated markdown lines ("", "- ", "---"), where it would
        # misjudge exactly the lines a note is made of.
        matcher = SequenceMatcher(None, base_lines, target, autojunk=False)
        return [
            (i1, i2, side, target[j1:j2])
            for tag, i1, i2, j1, j2 in matcher.get_opcodes()
            if tag != "equal"
        ]

    all_hunks = sorted(
        hunks(mine_lines, "mine") + hunks(theirs_lines, "theirs"),
        key=lambda h: (h[0], h[1]),
    )
    if not all_hunks:
        return "\n".join(base_lines)

    # Group into regions by TRUE overlap of base lines -- strictly less-than,
    # not touching. Two hunks that merely abut ([2,3) and [3,4): two people
    # editing NEIGHBOURING lines, adjacent table rows say) share no base line
    # and are two independent edits that both deserve to survive; the first
    # build of this grouped them with <=, declared the pair contested, and
    # quietly dropped the second person's row. The one zero-width exception:
    # an insert at gap p joins a region that is itself a bare insert at the
    # same gap, which is exactly the insert-vs-insert case the policy above
    # keeps both of.
    regions: list[dict] = []
    for h in all_hunks:
        h_start, h_end = h[0], h[1]
        if regions:
            r = regions[-1]
            same_gap_insert = (
                h_start == h_end == r["end"] and r["start"] == r["end"]
            )
            if h_start < r["end"] or same_gap_insert:
                r["end"] = max(r["end"], h_end)
                r["hunks"].append(h)
                continue
        regions.append({"start": h_start, "end": h_end, "hunks": [h]})

    def side_take(region: dict, side: str) -> list[str]:
        """One side's own version of the whole region [start, end): its hunk
        replacements where it touched the base, the base's own lines where it
        did not. The first build emitted only the hunk replacements -- so when
        the OTHER side's hunk was what stretched the region, the winner's
        untouched base lines inside it vanished with the loser's edit."""
        out: list[str] = []
        pos = region["start"]
        for h_start, h_end, h_side, repl in region["hunks"]:
            if h_side != side:
                continue
            out.extend(base_lines[pos:h_start])
            out.extend(repl)
            pos = h_end
        out.extend(base_lines[pos:region["end"]])
        return out

    out: list[str] = []
    pos = 0
    for region in regions:
        out.extend(base_lines[pos:region["start"]])
        sides = {h[2] for h in region["hunks"]}
        if sides == {"mine", "theirs"}:
            if region["start"] == region["end"]:
                # Insert-vs-insert at the same gap: keep both, theirs first.
                out.extend(side_take(region, "theirs"))
                out.extend(side_take(region, "mine"))
            else:
                # A genuinely contested run of base lines: mine wins the
                # region -- as MINE wrote it, untouched lines included.
                # (Identical edits land here too and read the same either way.)
                out.extend(side_take(region, "mine"))
        elif "mine" in sides:
            out.extend(side_take(region, "mine"))
        else:
            out.extend(side_take(region, "theirs"))
        pos = region["end"]

    out.extend(base_lines[pos:])
    return "\n".join(out)


# --------------------------------------------------------------- sessions


@dataclass
class _Session:
    version: int
    body: str
    bases: "OrderedDict[int, str]"
    db_updated_at: datetime | None
    # Note.id has no `sqlite_autoincrement` guard (see models.py), so SQLite
    # is free to hand a freed rowid to the very next INSERT once a note is
    # hard-deleted. created_at never changes for a live note, so it is what
    # tells a session apart from a DIFFERENT note that only looks like the
    # one it was opened for because it inherited the same id. See the check
    # in handle_sync.
    note_created_at: datetime | None
    cursors: dict[str, dict[str, Any]] = field(default_factory=dict)
    # When `cursors` last became empty, or None while it isn't. Distinct from
    # CURSOR_TTL_S: a cursor can expire and be re-added a hundred times a
    # session without the SESSION itself ever being garbage.
    empty_since: float | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)
    # A Condition built OVER `lock` (not a lock of its own) -- so code that
    # already holds `sess.lock`, which is everywhere in this module, can wait
    # or notify on the SAME lock instance without a second acquisition.
    # `cond.wait()` RELEASES `lock` for the duration of the wait and
    # reacquires it before returning; that release is the whole trick behind
    # the long-poll in handle_sync -- a parked waiter is not spinning and not
    # blocking any other thread's sync for this note while it sleeps.
    cond: threading.Condition = field(init=False)
    # How many syncs are parked in handle_sync's wait loop for THIS note right
    # now. See MAX_WAITERS_PER_NOTE's own comment for the cap this is checked
    # against.
    waiters: int = 0

    def __post_init__(self) -> None:
        self.cond = threading.Condition(self.lock)


_sessions: dict[int, _Session] = {}
# Guards the dict itself, never a session's contents -- that's each
# _Session's own RLock. Lock ordering only ever runs one direction in this
# module: a caller already holding a session's lock may go on to take
# _registry_lock (handle_sync's cleanup at the end, _maybe_forget/
# _forget_now). Nothing here ever holds _registry_lock and then reaches for
# a session's lock -- _get_session and presence() both release it before
# touching any individual session -- so that single direction can never
# deadlock against itself.
_registry_lock = threading.Lock()


def _store_base(sess: _Session, version: int, body: str) -> None:
    sess.bases[version] = body
    while len(sess.bases) > MAX_BASES:
        sess.bases.popitem(last=False)  # OrderedDict: oldest version first in


def _color_for(device_id: str) -> str:
    # hashlib, not hash() -- hash() is salted per process, so the same device
    # would get a different colour every restart. Determinism buys nothing in
    # production (nobody compares colours across a restart) but it is what
    # makes this testable without mocking randomness.
    digest = hashlib.sha256(device_id.encode("utf-8")).digest()
    return PALETTE[digest[0] % len(PALETTE)]


def _clamp_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _cursor_print(sess: _Session, exclude_device: str) -> tuple[tuple[Any, ...], ...]:
    """A content fingerprint of every OTHER live cursor in `sess`, for a
    parked waiter to compare before and after it sleeps.

    Deliberately WITHOUT `seen`: `seen` moves every time a device proves it
    is still there, which in the push/pull design is on roughly every
    keystroke and every caret move -- folding it in would wake every OTHER
    device's parked wait on every heartbeat from every device in the room,
    which is exactly the interval-polling cost this whole feature exists to
    stop paying. A waiter only cares whether something a human would actually
    NOTICE changed: who is here, what they are called, what colour they are,
    and where their cursor sits.
    """
    return tuple(sorted(
        (did, c["name"], c["color"], c["block"], c["offset"])
        for did, c in sess.cursors.items()
        if did != exclude_device
    ))


def _get_session(db: Session, note_id: int) -> _Session | None:
    with _registry_lock:
        sess = _sessions.get(note_id)
    if sess is not None:
        return sess
    note = db.get(Note, note_id)
    if note is None:
        return None
    created = _Session(
        version=1,
        body=note.body or "",
        bases=OrderedDict({1: note.body or ""}),
        db_updated_at=note.updated_at,
        note_created_at=note.created_at,
    )
    with _registry_lock:
        # setdefault, not a plain assignment: two joins racing on the same new
        # note must settle on the SAME session object, or one device's cursor
        # would live in a session the other device never sees.
        sess = _sessions.setdefault(note_id, created)
    return sess


def _fold_external_write(sess: _Session, note: Note) -> None:
    """Adopt a body that changed underneath this session -- an agent's PATCH,
    or a save through the old (non-collab) editor endpoint, neither of which
    knows this module exists.

    The honest three-way merge would need to know what the external writer's
    OWN base was, and there is no way to ask -- it isn't a collab session, it
    doesn't have a base_version. So it is approximated as our previous
    canonical: `merge3(base=our last stored base, mine=the external body,
    theirs=our in-memory canonical)`. That approximation turns out to cost
    nothing: `bases[version]` and `sess.body` are kept equal to each other at
    every version bump (here and in handle_sync), so at the moment this runs
    `theirs` is always identical to `base` -- meaning theirs contributes no
    hunks, and the merge always reduces to "only mine (the external write)
    changed", i.e. a clean adoption. The general merge3 call is kept anyway,
    rather than a bare assignment, because it is the one honest description of
    what is happening -- an external write is just another editor -- and it
    costs nothing to leave the door open for that invariant to stop holding
    someday.

    Not committed back to the database: the content this produces is, by the
    same invariant, exactly what `note.body` already holds -- it was read from
    there a moment ago. Writing it back would be a no-op write of what the
    external author already wrote.
    """
    current = ensure_utc(note.updated_at)
    recorded = ensure_utc(sess.db_updated_at) if sess.db_updated_at else current
    if current == recorded:
        return
    base = sess.bases.get(sess.version, sess.body)
    merged = merge3(base, note.body or "", sess.body)
    sess.version += 1
    sess.body = merged
    _store_base(sess, sess.version, merged)
    sess.db_updated_at = current
    # A version bump is exactly the news a parked wait exists to deliver --
    # see handle_sync's wait loop, which also calls this function directly
    # from inside its own DB-recheck slice, so this fires for both the
    # ordinary "someone else's sync noticed the write" path and the
    # long-poll's own "nobody synced, so I went and looked" path.
    sess.cond.notify_all()


def _expire_cursors(sess: _Session) -> None:
    now = time.monotonic()
    stale = [did for did, c in sess.cursors.items() if now - c["seen"] > CURSOR_TTL_S]
    for did in stale:
        sess.cursors.pop(did, None)
    if stale:
        # A cursor vanishing is exactly the kind of change a parked wait
        # exists to report promptly -- someone's collaborator closed a tab
        # without a graceful closing sync (or one just never arrived) and the
        # room got smaller. Only fires when something was actually removed:
        # this runs on every sync, waiter or not, and most of those find
        # nothing stale.
        sess.cond.notify_all()
    if sess.cursors:
        sess.empty_since = None
    elif sess.empty_since is None:
        sess.empty_since = now


def _maybe_forget(note_id: int, sess: _Session) -> None:
    """Drop a session nobody has open any more. Called with sess.lock still
    held -- see the note on lock ordering below _registry_lock's declaration
    in this module: only this direction (session held, then registry) ever
    happens, so there is nothing to deadlock against."""
    if sess.cursors or sess.empty_since is None:
        return
    if time.monotonic() - sess.empty_since < SESSION_IDLE_S:
        return
    with _registry_lock:
        if _sessions.get(note_id) is sess:
            del _sessions[note_id]


def _forget_now(note_id: int, sess: _Session) -> None:
    """The note itself is gone -- drop the session unconditionally, cursors
    or not. A cursor pointing at a deleted note is not presence worth keeping
    around for two minutes."""
    with _registry_lock:
        if _sessions.get(note_id) is sess:
            del _sessions[note_id]


def _lww_fields(title: str | None, tags: list[str] | None) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if title is not None:
        fields["title"] = title
    if tags is not None:
        fields["tags"] = tags
    return fields


def handle_sync(
    db: Session, note_id: int, *, device_id: str, name: str, base_version: int,
    body: str | None, caret: dict[str, Any] | None, closing: bool,
    title: str | None = None, tags: list[str] | None = None, wait: bool = False,
) -> dict[str, Any]:
    """One round trip that is simultaneously a join, a push, a pull and a
    heartbeat -- see the router docstring for why this is one endpoint and not
    four. Everything happens under the note's own session lock, merge and
    database write included, so two syncs for the same note landing on two
    threadpool threads at once are fully serialized against each other; syncs
    for two DIFFERENT notes never wait on one another.

    `wait=True` is the long-poll: when this call's answer would otherwise be
    "nothing new" it PARKS on the session's condition variable instead of
    returning right away -- see the wait loop at the bottom of this function
    for the whole story, including why a pusher (a call that actually sent a
    body) never takes this branch at all.

    Returns a dict shaped for direct JSON serialization; see the comment
    above the body-return rule below for exactly when `body` is populated.
    """
    sess = _get_session(db, note_id)
    if sess is None:
        return {"gone": True}

    with sess.lock:
        note = db.get(Note, note_id)
        if note is None:
            _forget_now(note_id, sess)
            return {"gone": True}

        if sess.note_created_at is not None and ensure_utc(note.created_at) != ensure_utc(
            sess.note_created_at
        ):
            # Same id, different note -- a hard delete freed this rowid and a
            # brand-new note got it. There is no history here worth folding:
            # the old note's edits say nothing about this one, so this rejoins
            # exactly as a fresh session would rather than merging two
            # documents that have never had anything to do with each other.
            sess.version = 1
            sess.body = note.body or ""
            sess.bases = OrderedDict({1: sess.body})
            sess.db_updated_at = note.updated_at
            sess.note_created_at = note.created_at
            sess.cursors.clear()
            # Everything about this session just changed out from under
            # anyone parked in the wait loop below -- version reset, every
            # cursor gone. That is real news, not a heartbeat.
            sess.cond.notify_all()
        else:
            _fold_external_write(sess, note)

        if closing:
            had_cursor = sess.cursors.pop(device_id, None) is not None
            if had_cursor:
                # A device leaving is exactly what the OTHER devices' parked
                # pulls are watching for -- see collab.js's leaveSession,
                # which is what sends this. Waking them now is what makes a
                # graceful close clear a cursor instantly instead of leaving
                # everyone else waiting out CURSOR_TTL_S for it to expire.
                sess.cond.notify_all()

        lost_base = False
        rebased = False

        # No cursor on the way OUT: a closing sync may still carry one final
        # dirty body (the flush a tab does as it goes), and re-registering
        # the cursor while applying it would leave an eight-second ghost of a
        # device that already left. This is the ONLY thing `closing` gates --
        # the merge-or-LWW-persist logic below runs unconditionally, closing
        # or not. An earlier version of this function skipped that logic too
        # whenever closing and body were both true (`skip_body`), on the
        # reasoning that a closing sync with nothing dirty has nothing to
        # do -- but "nothing dirty" was judged by BODY alone, and a tag typed
        # and immediately followed by Close carries no body change at all,
        # only title/tags. That version silently dropped the tag: closing a
        # note the instant after tagging it saved nothing, because the one
        # sync that ever mentioned the tag was also the one sync the old
        # gate refused to look at.
        if not closing:
            caret = caret or {}
            new_cursor = {
                "name": (name or "").strip()[:40] or f"device {device_id[:4]}",
                "color": _color_for(device_id),
                "block": _clamp_int(caret.get("block")),
                "offset": _clamp_int(caret.get("offset")),
                "seen": time.monotonic(),
            }
            old_cursor = sess.cursors.get(device_id)
            # Content only, `seen` excluded -- a device proves it is
            # still here on nearly every sync (see collab.js's own
            # push/pull split), and notifying every OTHER device's parked
            # wait for that alone would turn the long-poll straight back
            # into interval polling. Only a change a human would actually
            # SEE (a new name, a moved cursor, a first join) is worth
            # waking anyone else up for.
            content_changed = old_cursor is None or any(
                old_cursor[k] != new_cursor[k]
                for k in ("name", "color", "block", "offset")
            )
            sess.cursors[device_id] = new_cursor
            sess.empty_since = None
            if content_changed:
                sess.cond.notify_all()

        # The device's own display name, for revision attribution (see
        # NoteRevision in models.py) -- trimmed the same way the cursor's own
        # `name` is above, but with no "device {id}" fallback: unlike a
        # cursor label, which always needs SOME text to draw, a revision's
        # device column is nullable and an unnamed device belongs there as
        # NULL, same as the UI edit route's own unnamed-device case.
        actor_device = (name or "").strip()[:40] or None

        if body is not None and body != sess.body:
            base = sess.bases.get(base_version)
            if base is None:
                # The client's base fell out of the ring buffer, or it
                # never had one (a fresh join whose first push races the
                # response). Nothing is applied -- there is no honest base
                # to merge from -- and the client is told so explicitly
                # rather than having its write silently dropped.
                lost_base = True
            else:
                rebased = base != sess.body
                merged = merge3(base, body, sess.body)
                sess.version += 1
                sess.body = merged
                _store_base(sess, sess.version, merged)
                notes_svc.update_note(
                    db, note, body=merged, actor_device=actor_device, actor_source="collab",
                    **_lww_fields(title, tags),
                )
                db.commit()
                sess.db_updated_at = ensure_utc(note.updated_at)
                # The whole point of the wait loop below: a push landing
                # is the news every OTHER device's parked pull exists to
                # deliver as fast as possible.
                sess.cond.notify_all()
        else:
            lww = _lww_fields(title, tags)
            if lww:
                # Body already matches canonical (or none was sent): a
                # title or tag change alone does not move the merge
                # version, which tracks the BODY only. Bumping it here
                # would make a device's own base go stale on every
                # keystroke in the title field, which is not a body edit.
                # Still attributed like the branch above: a title change
                # alone is exactly what update_note's own snapshot rule (see
                # services/notes.py) records.
                notes_svc.update_note(
                    db, note, actor_device=actor_device, actor_source="collab", **lww
                )
                db.commit()
                sess.db_updated_at = ensure_utc(note.updated_at)

        _expire_cursors(sess)

        # The body-return rule: null means "what you already have is
        # canonical". A client that pushed a body gets the canonical back only
        # if a merge made it diverge from what it sent -- so an uncontested
        # push (the overwhelmingly common case) gets a null and does not have
        # to re-apply its own words to itself. A client that only pulled
        # (body is None) gets the canonical only if its base_version is
        # behind the session's current one -- otherwise it already has it.
        if body is not None:
            response_body = sess.body if sess.body != body else None
        else:
            response_body = sess.body if base_version != sess.version else None

        result = {
            "version": sess.version,
            "body": response_body,
            "cursors": [
                {
                    "device_id": did, "name": c["name"], "color": c["color"],
                    "block": c["block"], "offset": c["offset"],
                }
                for did, c in sess.cursors.items() if did != device_id
            ],
            "rebased": rebased,
            "lost_base": lost_base,
            "gone": False,
        }

        _maybe_forget(note_id, sess)

        # The long-poll. Only a call that (a) actually asked to wait, (b) has
        # nothing to report right now, and (c) is not itself a push gets to
        # take this branch -- a pusher's own answer IS the news, so it never
        # waits (see the module docstring's "a pusher never waits"), and
        # `closing` is excluded outright: a device on its way out has nothing
        # to sit around listening for. An over-capacity note (more than
        # MAX_WAITERS_PER_NOTE already parked) falls straight through to
        # `return result` below instead -- the client sees an immediate,
        # unremarkable answer and degrades to its own interval-polling
        # fallback rather than taking a ninth thread here.
        if (
            wait
            and not closing
            and body is None
            and not result["lost_base"]
            and not result["gone"]
            and result["body"] is None
            and sess.waiters < MAX_WAITERS_PER_NOTE
        ):
            # What the response was ABOUT TO say, captured before sleeping --
            # this is the baseline every wake compares itself against.
            known_version = sess.version
            known_print = _cursor_print(sess, device_id)
            deadline = time.monotonic() + WAIT_TIMEOUT_S

            # A read-only pull is about to sit here for up to WAIT_TIMEOUT_S
            # seconds. `note = db.get(...)` above (and any db.commit() a
            # push might have done) may have left `db` mid an implicit
            # transaction -- and in SQLite's WAL mode a transaction's first
            # read fixes a SNAPSHOT that every later read in the SAME
            # transaction keeps seeing, no matter what any other connection
            # commits in the meantime. Rolling back here has nothing to lose
            # (nothing pending was ever written through this call when
            # `wait` is even reachable -- body was None) and is what makes
            # every recheck below an honest fresh look rather than the same
            # answer asked repeatedly.
            db.rollback()

            sess.waiters += 1
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    woken = sess.cond.wait(timeout=min(remaining, WAIT_DB_RECHECK_S))
                    # A waiter is present, not idle. Without this, a wait
                    # anywhere near WAIT_TIMEOUT_S (20s) would outlive
                    # CURSOR_TTL_S (8s) and this device's OWN cursor would
                    # evaporate out from under the very person still sitting
                    # here watching it.
                    if device_id in sess.cursors:
                        sess.cursors[device_id]["seen"] = time.monotonic()
                    # A cursor going stale while we slept is exactly the kind
                    # of change this loop exists to notice -- run the same
                    # expiry every ordinary sync runs, from right here, so a
                    # note with nobody ELSE actively syncing does not sit on
                    # a ghost cursor for the length of the whole wait.
                    _expire_cursors(sess)
                    if (
                        sess.version != known_version
                        or _cursor_print(sess, device_id) != known_print
                    ):
                        break
                    if woken:
                        # A real notify fired, but whatever changed did not
                        # move THIS waiter's own predicate (most commonly:
                        # this same device's own push landed and notified
                        # everyone, including its own parked pull, but a
                        # waiter's fingerprint excludes its own cursor and
                        # its own push may not have touched the body at
                        # all). Loop and keep waiting out what remains of
                        # the deadline.
                        continue
                    # The slice timed out rather than a notify firing: check
                    # the database directly for a write that bypassed this
                    # module (an agent's PATCH). fresh_note's attributes are
                    # read here, before the rollback below expires them.
                    fresh_note = db.get(Note, note_id)
                    gone_now = fresh_note is None
                    if not gone_now and ensure_utc(fresh_note.updated_at) != ensure_utc(
                        sess.db_updated_at
                    ):
                        _fold_external_write(sess, fresh_note)
                    # Close this recheck's own transaction so the NEXT one,
                    # up to WAIT_DB_RECHECK_S later, takes a fresh snapshot
                    # instead of reusing this one -- the same reasoning as
                    # the rollback at wait-entry, repeated every slice.
                    db.rollback()
                    if gone_now:
                        _forget_now(note_id, sess)
                        result["gone"] = True
                        break
                    # The fold above bumps the version, but the notify it
                    # fires cannot wake THIS thread -- we are not in
                    # cond.wait when it happens -- so without this check the
                    # loop would sleep out one more full recheck slice before
                    # noticing its own discovery. Check now and hand the
                    # agent's write over immediately instead.
                    if sess.version != known_version:
                        break
                    if (
                        sess.version != known_version
                        or _cursor_print(sess, device_id) != known_print
                    ):
                        break
            finally:
                sess.waiters -= 1

            if not result["gone"]:
                # Rebuild the response from whatever is true NOW, the same
                # body-return rule as above applied fresh: this call never
                # pushed (that is what got it into this branch at all), so
                # it is always the pull half of the rule -- canonical only if
                # this device's base_version has fallen behind.
                _expire_cursors(sess)
                result = {
                    "version": sess.version,
                    "body": sess.body if base_version != sess.version else None,
                    "cursors": [
                        {
                            "device_id": did, "name": c["name"], "color": c["color"],
                            "block": c["block"], "offset": c["offset"],
                        }
                        for did, c in sess.cursors.items() if did != device_id
                    ],
                    "rebased": False,
                    "lost_base": False,
                    "gone": False,
                }

    return result


def has_live_session(note_id: int) -> bool:
    """Whether some device -- any device -- has a live cursor in this note's
    collab session right now.

    Not merely "does a session object exist for this id": a session can
    outlive every cursor in it for up to SESSION_IDLE_S before _maybe_forget
    reaps it (see that function), so an empty-but-not-yet-reaped session must
    read as nobody here, same as no session at all. Expiring stale cursors
    before answering is what keeps that honest -- a tab closed without a
    graceful leaveSession sync should stop counting as "here" within
    CURSOR_TTL_S, not linger for the full SESSION_IDLE_S the session object
    itself gets.

    The one caller today is ui.py's discard-empty route: a note this fresh
    that ANOTHER device is racing to type into is exactly the moment a
    silent delete would eat someone's first keystrokes, so that route asks
    this the same way it would ask about any other write it doesn't own.
    """
    with _registry_lock:
        sess = _sessions.get(note_id)
    if sess is None:
        return False
    with sess.lock:
        _expire_cursors(sess)
        return bool(sess.cursors)


def presence(note_ids: list[int] | None = None) -> dict[int, list[str]]:
    """Names with a live cursor on each note, for the wall's pulse endpoint to
    paint "being edited by <name>" badges from. Expires stale cursors first,
    same TTL as handle_sync, so a closed tab stops being "editing" within
    CURSOR_TTL_S even if it never sent a closing sync.

    Each session's own lock is taken and released one at a time rather than
    holding `_registry_lock` for the whole sweep -- a pulse poll runs on every
    open tab and must never be the thing a live edit's own sync is waiting
    behind.
    """
    with _registry_lock:
        items = list(_sessions.items())

    result: dict[int, list[str]] = {}
    for nid, sess in items:
        if note_ids is not None and nid not in note_ids:
            continue
        with sess.lock:
            _expire_cursors(sess)
            names = [c["name"] for c in sess.cursors.values()]
        if names:
            result[nid] = names
    return result
