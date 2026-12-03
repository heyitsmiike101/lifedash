"""Links: notes, items, posts and projects, connected on purpose or by mention.

Two kinds of link, one table (see models.Link):

* EXPLICIT -- someone (or an agent) said "link these", through the editor's
  "Link to...", the feed's "Attach to project...", or POST /api/v1/links.
* IMPLICIT -- a body mentions "#47", "/notes?note=47", "/posts?post=12",
  "/projects?project=3" or "/projects?item=47" (an absolute URL works too --
  a pasted deep link still names the same thing). reindex() below is the only
  code that ever writes one, and unlink() refuses to remove one, because an
  implicit row's whole reason for existing is "the body still says so" --
  hand-deleting it while the mention stays would just have reindex() put it
  right back the next time that body is saved.

An explicit link and an implicit one between the same pair are the SAME row
(see link()'s "upgrade" rule and models.Link's own UNIQUE constraint) -- a
note that both mentions #47 in its text AND was deliberately linked to it
shows up once in the Linked panel, not twice.

`item` is addressed by its NOTE id -- an item IS a note (services/projects.py's
module docstring) -- and normalise() resolves note vs item from Note.kind at
READ time, not at write time: a link typed while something was a plain note
still reads correctly after it becomes a project card, and back again.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models import Actor, Link, Note, Post, Project

KINDS = ("note", "item", "post", "project")

_FENCE = re.compile(r"^\s*```")

# #47 -- a note's own id, already stamped on every tile. Same shape as
# markdown.py's _NOTE_REF (no word/&/# immediately before, six digits at
# most, a trailing word boundary so "#47a" doesn't match a truncated "#47"),
# run over raw markdown source rather than the html-escaped text that module
# works on -- there is no "&amp;" tail to guard against here.
_HASH_REF = re.compile(r"(?<![\w&#])#(\d{1,6})\b")

# "/notes?note=47", "/posts?post=12", "/projects?project=3",
# "/projects?item=47" -- with or without a scheme+host in front, so a pasted
# absolute deep link (http://lifedash.lan/notes?note=47) is recognised the
# same as a bare relative one, and with or without other query params ahead
# of the one this cares about ("?foo=1&note=47"). Anchored on the PARAM
# itself (`note=(\d+)`) rather than capturing the whole query string and
# parsing it: a prose sentence right after the link ("/notes?note=47 is the
# one") has no "&" to stop at, and the id itself -- `\d+` -- is naturally
# where a trailing comma or period in the sentence stops the match, with no
# need to strip punctuation off a captured value afterward.
_QUERY_REF = [
    (re.compile(p, re.IGNORECASE), kind) for p, kind in (
        (r"(?:https?://[^\s\"'<>]+)?/notes\?(?:[^\s\"'<>]*&)?note=(\d{1,9})", "note"),
        (r"(?:https?://[^\s\"'<>]+)?/posts\?(?:[^\s\"'<>]*&)?post=(\d{1,9})", "post"),
        (r"(?:https?://[^\s\"'<>]+)?/projects\?(?:[^\s\"'<>]*&)?project=(\d{1,9})", "project"),
        (r"(?:https?://[^\s\"'<>]+)?/projects\?(?:[^\s\"'<>]*&)?item=(\d{1,9})", "item"),
    )
]
# "/posts#post-12" -- the thread page's own anchor form, no query string.
_URL_HASH = re.compile(
    r"(?:https?://[^\s\"'<>]+)?/posts#post-(\d{1,9})", re.IGNORECASE,
)


def extract_refs(body: str) -> set[tuple[str, int]]:
    """Every `(kind, id)` a body's markdown SOURCE mentions, deduplicated.

    Fenced code is skipped and inline code is blanked out first, the same
    convention markdown.py::extract_tags and notes.py::extract_mentions
    already use -- a note ref quoted inside a code sample is text about one,
    not a real one. Kinds returned here are whatever the GRAMMAR names
    ("item" for `/projects?item=`, "note" for `#47`); normalise() is what
    resolves note vs item for real, at read time, not here.
    """
    refs: set[tuple[str, int]] = set()
    in_code = False
    for line in (body or "").splitlines():
        if _FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        scannable = re.sub(r"`[^`]+`", " ", line)

        for match in _HASH_REF.finditer(scannable):
            refs.add(("note", int(match.group(1))))

        for pattern, kind in _QUERY_REF:
            for match in pattern.finditer(scannable):
                refs.add((kind, int(match.group(1))))

        for match in _URL_HASH.finditer(scannable):
            refs.add(("post", int(match.group(1))))

    return refs


def _entity_info(
    session: Session, kind: str, id_: int, *, _preloaded: Note | Post | Project | None = None,
) -> dict[str, Any] | None:
    """title/url/archived/tags for one live row, or None if it's gone --
    the shared read behind both title_for() and linked() below, so a link's
    label and a link's "is this archived" flag never come from two different
    ideas of how to describe the same thing.

    `_preloaded` (10B) lets linked() hand this an entity it already fetched
    in its own batched query, rather than this calling session.get() again --
    session.get() does NOT consult the identity map for an object that
    arrived via a plain select() (only for one that arrived via an earlier
    get() on the exact same identity), so without this a "batched fetch"
    upstream doesn't actually save the per-row query here.
    """
    if kind in ("note", "item"):
        note = _preloaded if _preloaded is not None else session.get(Note, id_)
        if note is None:
            return None
        is_item = note.kind == "item"
        if is_item and note.item is not None:
            url = f"/projects?project={note.item.project_id}&item={note.id}"
        else:
            url = f"/notes?note={note.id}"
        fallback = f"item {note.id}" if is_item else f"note {note.id}"
        # A SHELVED note (own Archive, Note.shelved -- separate
        # from `archived` below, which is Trash) used to leave no trace here:
        # the Linked panel would show it same as any live row, with nothing
        # saying why the owner put it away. Marked the exact way GET /ui/search
        # already marks one (ui.py's own _note_label) -- appended to the
        # title text itself, not a second badge with different wording for
        # the same fact.
        title = note.title or fallback
        if note.shelved:
            title = f"{title} (Archived)"
        return {
            "title": title, "url": url,
            "archived": bool(note.archived), "tags": list(note.tags or []),
        }
    if kind == "post":
        post = _preloaded if _preloaded is not None else session.get(Post, id_)
        if post is None:
            return None
        from app.services import markdown as md  # deferred: avoids a cycle at import time
        root_id = post.root_id or post.id
        return {
            "title": post.title or md.plain_text(post.body, 60) or f"post {post.id}",
            "url": f"/posts?post={root_id}",
            "archived": post.archived_at is not None, "tags": list(post.tags or []),
        }
    if kind == "project":
        project = _preloaded if _preloaded is not None else session.get(Project, id_)
        if project is None:
            return None
        return {
            "title": project.name or f"project {project.id}",
            "url": f"/projects?project={project.id}",
            "archived": project.archived_at is not None, "tags": [],
        }
    return None


def normalise(
    session: Session, kind: str, id_: int, *, _preloaded: Note | Post | Project | None = None,
) -> tuple[str, int] | None:
    """`(kind, id)` as it actually exists, or None for a dangling id (or an
    unknown kind). The only real work is note<->item: whatever the caller
    called it, the true kind is Note.kind, read fresh every time -- see the
    module docstring for why that has to be resolved at READ time rather than
    stamped onto the row when a link was made.

    `_preloaded` -- see _entity_info's own comment on why linked()'s batched
    fetch needs this rather than trusting session.get() to notice."""
    if kind in ("note", "item"):
        note = _preloaded if _preloaded is not None else session.get(Note, id_)
        if note is None:
            return None
        return ("item" if note.kind == "item" else "note", note.id)
    if kind == "post":
        post = _preloaded if _preloaded is not None else session.get(Post, id_)
        return ("post", post.id) if post is not None else None
    if kind == "project":
        project = _preloaded if _preloaded is not None else session.get(Project, id_)
        return ("project", project.id) if project is not None else None
    return None


def title_for(session: Session, kind: str, id_: int) -> str | None:
    """One line describing `(kind, id)`, or None if it doesn't exist. Shared
    with GET /ui/search (kind=all) so a search hit and a Linked panel row
    never describe the same note two different ways."""
    info = _entity_info(session, kind, id_)
    return info["title"] if info else None


def link(
    session: Session, src: tuple[str, int], dst: tuple[str, int], *,
    actor: Actor | None = None, implicit: bool = False,
) -> Link | None:
    """Creates (or upgrades) one edge. None for a dangling target on either
    side, or a self-link -- both refused rather than raised, the same
    "impossible input is a no-op, not a 500" convention services/bookmarks.py
    uses for its own invariant.

    Idempotent: asking for a link that already exists (in this exact
    direction) returns the existing row unchanged. Asking for an EXPLICIT
    link that exists only as an IMPLICIT one upgrades it in place -- a
    mention someone then deliberately confirmed becomes one row, not two,
    and it survives the mention being edited out later (see reindex(), which
    only ever touches implicit rows).
    """
    src_n = normalise(session, *src)
    dst_n = normalise(session, *dst)
    if src_n is None or dst_n is None or src_n == dst_n:
        return None

    existing = session.scalar(
        select(Link).where(
            Link.src_kind == src_n[0], Link.src_id == src_n[1],
            Link.dst_kind == dst_n[0], Link.dst_id == dst_n[1],
        )
    )
    if existing is not None:
        if existing.implicit and not implicit:
            existing.implicit = False
            if actor is not None and existing.created_by_actor_id is None:
                existing.created_by_actor_id = actor.id
            session.flush()
        return existing

    row = Link(
        src_kind=src_n[0], src_id=src_n[1], dst_kind=dst_n[0], dst_id=dst_n[1],
        implicit=implicit, created_by_actor_id=actor.id if actor else None,
    )
    session.add(row)
    session.flush()
    return row


def unlink(session: Session, src: tuple[str, int], dst: tuple[str, int]) -> bool:
    """Removes an EXPLICIT link only -- an implicit row is owned by
    reindex() below, and hand-deleting one while its mention is still in the
    body would just have the next save put it right back. Returns whether a
    row was actually removed, so a caller (the API, the UI's unlink button)
    can tell "there was nothing to remove" from "removed"."""
    src_n = normalise(session, *src)
    dst_n = normalise(session, *dst)
    if src_n is None or dst_n is None:
        return False
    row = session.scalar(
        select(Link).where(
            Link.src_kind == src_n[0], Link.src_id == src_n[1],
            Link.dst_kind == dst_n[0], Link.dst_id == dst_n[1],
            Link.implicit.is_(False),
        )
    )
    if row is None:
        return False
    session.delete(row)
    session.flush()
    return True


def reindex(session: Session, src_kind: str, src_id: int, body: str) -> None:
    """Replaces `src`'s implicit rows with exactly what `body` mentions right
    now -- never touches an explicit row either way. Called from every write
    funnel a linkable body passes through: notes_svc.create_note/update_note
    (which covers items, since an item is a note), posts_svc._after_write,
    projects_svc.update_project (its description).

    Cheap on purpose: one read of the current implicit rows, a delete of
    whichever no longer apply, an insert of whichever are new. A dangling or
    self ref is silently dropped (link() already refuses both; here that
    means just never creating the row for it), and a ref that already has an
    EXPLICIT link to the same target is left alone rather than duplicated --
    see models.Link's own UNIQUE constraint, which the explicit row already
    satisfies.
    """
    src_n = normalise(session, src_kind, src_id)
    if src_n is None:
        return
    kind, id_ = src_n

    wanted: set[tuple[str, int]] = set()
    for ref_kind, ref_id in extract_refs(body or ""):
        target = normalise(session, ref_kind, ref_id)
        if target is not None and target != (kind, id_):
            wanted.add(target)

    rows = session.scalars(
        select(Link).where(Link.src_kind == kind, Link.src_id == id_)
    ).all()
    implicit_by_target = {(r.dst_kind, r.dst_id): r for r in rows if r.implicit}
    explicit_targets = {(r.dst_kind, r.dst_id) for r in rows if not r.implicit}

    for target, row in implicit_by_target.items():
        if target not in wanted:
            session.delete(row)

    for target in wanted:
        if target in implicit_by_target or target in explicit_targets:
            continue
        session.add(Link(
            src_kind=kind, src_id=id_, dst_kind=target[0], dst_id=target[1],
            implicit=True,
        ))

    session.flush()


# One markdown inline link, in the exact shape the editor's "Link to..."
# picker writes (insertPickedLink in notes.js): `[Backlog List](/notes?note=54)`.
# The text stops at the first "]" and never crosses a line; the URL stops at
# the first ")" or space -- deliberately narrower than markdown.py's own
# inline pass in only one way (no nested brackets), because a shape this is
# not sure it understands is one it must not rewrite.
_MD_LINK = re.compile(r"\[([^\]\n]*)\]\(([^)\s]*)\)")

# Inline code, so a `[Name](/notes?note=54)` written INSIDE backticks (a note
# explaining how link syntax works, which is a thing that exists on this very
# wall) is left exactly as typed -- the same courtesy extract_refs above
# already extends it by not counting it as a reference at all.
_INLINE_CODE = re.compile(r"`[^`]+`")


def _url_refs(url: str) -> set[tuple[str, int]]:
    """`(kind, id)` a LINK TARGET names. The query/anchor grammars only --
    `_HASH_REF` is deliberately not consulted here, because "#47" inside a
    markdown link's parentheses is a page anchor, not this app's note-ref
    chip, and rewriting somebody's `[Section](#47)` would be a bug wearing
    this feature's clothes."""
    refs: set[tuple[str, int]] = set()
    for pattern, kind in _QUERY_REF:
        for match in pattern.finditer(url):
            refs.add((kind, int(match.group(1))))
    for match in _URL_HASH.finditer(url):
        refs.add(("post", int(match.group(1))))
    return refs


def _retitled_body(
    session: Session, body: str, target: tuple[str, int], old_title: str, new_title: str,
) -> str:
    """`body` with every `[old title](<a url naming target>)` relabelled, and
    nothing else touched at all."""

    def relabel(match: re.Match[str]) -> str:
        text, url = match.group(1), match.group(2)
        if text.strip() != old_title:
            return match.group(0)
        # Normalised, not compared raw: the grammar that spells a target
        # ("item" for /projects?item=, "note" for /notes?note=) is not the
        # kind it actually IS -- Note.kind decides that, at read time, and an
        # item is a note that joined a board. See the module docstring.
        if not any(normalise(session, k, i) == target for k, i in _url_refs(url)):
            return match.group(0)
        return f"[{new_title}]({url})"

    out: list[str] = []
    in_code = False
    for line in body.splitlines(keepends=True):
        if _FENCE.match(line):
            in_code = not in_code
            out.append(line)
            continue
        if in_code:
            out.append(line)
            continue
        # Substitute around the inline-code spans rather than through them:
        # re.sub over the whole line would happily rewrite inside backticks.
        pos = 0
        pieces: list[str] = []
        for span in _INLINE_CODE.finditer(line):
            pieces.append(_MD_LINK.sub(relabel, line[pos:span.start()]))
            pieces.append(span.group(0))
            pos = span.end()
        pieces.append(_MD_LINK.sub(relabel, line[pos:]))
        out.append("".join(pieces))
    return "".join(out)


def retitle_references(
    session: Session, kind: str, id_: int, old_title: str | None, new_title: str | None,
    *, actor_device: str | None = None, actor_source: str = "ui",
) -> list[int]:
    """Renaming a note renames the links other bodies use to point AT it.

    Note #47: "If a list name is changed, the links to the list should change
    their names as well." Two kinds of reference go stale differently, and
    only one of them is actually broken:

    * The Linked panel (linked() above) reads every title live off the row --
      it has never been stale and there is nothing to fix there.
    * A link TYPED INTO A BODY -- `[Backlog List](/notes?note=54)`, which is
      exactly what the editor's "Link to..." picker inserts -- stores the
      title as literal text. That is the one that keeps saying the old name
      forever.

    So this only ever touches a link whose text still reads as the name the
    target had a moment ago. A link the owner retyped into their own words ("see
    [the list I keep forgetting](/notes?note=54)") is prose, not a label, and
    rewriting it would be this app editing their writing behind their back --
    left alone, deliberately, even though it is now the "wrong" name.

    The bodies to look in come from the implicit-link index (reindex() above
    keeps a row for every body that mentions this target), so this is one
    indexed read rather than a scan of every note on the wall -- and a body
    that stopped mentioning the target lost its row on its own last save, so
    there is nothing stale to filter out here.

    Every rewrite goes through notes_svc.update_note, the same funnel a
    keystroke does: a revision is snapshotted, updated_at moves, tags are
    reconciled and reindex() runs. Nothing here writes Note.body directly --
    a body changed underneath the history table is a body nobody can get
    back, and an editor holding that note open needs its `base_updated_at`
    check to fire (it does: the note moved on, so the next autosave from a
    stale editor is refused with the 409 conflict bar rather than silently
    putting the old name back).

    Returns the ids of the notes it actually changed. Only notes and items
    are rewritten: a post body can hold the same markdown, but posts have
    their own write funnel and their own editor, and widening this without a
    reason to is how one fix becomes two behaviours to keep in step.
    """
    old = (old_title or "").strip()
    new = (new_title or "").strip()
    # No old name to recognise, no new name to write, or nothing changed --
    # each is a no-op rather than a rewrite of everything to "".
    if not old or not new or old == new:
        return []

    target = normalise(session, kind, id_)
    if target is None:
        return []

    # Deferred, exactly like _entity_info's markdown import above: notes.py
    # imports this module at the top, so the way back has to be lazy.
    from app.services import notes as notes_svc

    rows = session.scalars(
        select(Link).where(
            Link.dst_kind == target[0], Link.dst_id == target[1],
            Link.src_kind.in_(("note", "item")),
        )
    ).all()

    changed: list[int] = []
    for row in rows:
        note = session.get(Note, row.src_id)
        if note is None or note.id == target[1]:
            continue
        body = note.body or ""
        rewritten = _retitled_body(session, body, target, old, new)
        if rewritten == body:
            continue
        notes_svc.update_note(
            session, note, body=rewritten,
            actor_device=actor_device, actor_source=actor_source,
        )
        changed.append(note.id)
    return changed


def existing_targets(session: Session, kind: str, id_: int) -> set[tuple[str, int]]:
    """`(kind, id)` of everything already linked to/from `(kind, id_)`, either
    direction, explicit or implicit -- one query, shared by unlinked_mentions
    below (which needs it to skip a candidate already linked) and the picker
    route in ui.py (which needs it to stop offering a result you'd just be
    re-linking). Both used to run this exact select inline; factored out
    rather than duplicated a third time when the picker needed it too."""
    self_n = normalise(session, kind, id_)
    if self_n is None:
        return set()
    kind, id_ = self_n
    rows = session.scalars(
        select(Link).where(
            or_(
                and_(Link.src_kind == kind, Link.src_id == id_),
                and_(Link.dst_kind == kind, Link.dst_id == id_),
            )
        )
    ).all()
    return {
        (r.dst_kind, r.dst_id) if (r.src_kind, r.src_id) == (kind, id_) else (r.src_kind, r.src_id)
        for r in rows
    }


_GROUP_KEY = {"note": "notes", "item": "items", "post": "posts", "project": "projects"}


def linked(
    session: Session, kind: str, id_: int, *, hidden_tags: set[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Everything linked to or from `(kind, id)`, in EITHER direction,
    grouped `{"notes": [...], "items": [...], "posts": [...], "projects": [...]}`.

    Each row is `{kind, id, title, url, implicit, direction}` -- "out" if
    this entity is the link's `src`, "in" if it's the `dst`; a link means the
    same thing from either end, so this is purely for a caller that wants to
    say "you linked this" vs "this linked to you".

    A target that no longer exists is dropped rather than shown as a broken
    row (`_entity_info` returns None for it); an archived one is kept, with
    `archived: True`, on the theory that "linked" is a fact about the past
    that archiving something shouldn't erase -- the row it points at just
    reads as gone until it's restored. `hidden_tags` drops a note/item/post
    carrying one of them entirely, the same courtesy every other reader in
    this app extends a device that has chosen not to see it.
    """
    groups: dict[str, list[dict[str, Any]]] = {"notes": [], "items": [], "posts": [], "projects": []}
    self_n = normalise(session, kind, id_)
    if self_n is None:
        return groups
    kind, id_ = self_n
    hidden = set(hidden_tags or [])

    rows = session.scalars(
        select(Link).where(
            or_(
                and_(Link.src_kind == kind, Link.src_id == id_),
                and_(Link.dst_kind == kind, Link.dst_id == id_),
            )
        )
    ).all()

    # Batch-fetch every "other" endpoint, one query PER KIND rather than one
    # per row -- normalise()/_entity_info() take the matching preloaded row
    # via `_preloaded` below instead of calling session.get() themselves
    # (which, unlike a bare identity-map lookup, does NOT notice an object
    # that arrived through a plain select() rather than an earlier get() on
    # that same identity -- see either function's own comment). A Linked
    # panel with a dozen rows used to be a dozen round trips just to
    # describe them.
    note_ids: set[int] = set()
    post_ids: set[int] = set()
    project_ids: set[int] = set()
    for row in rows:
        is_out = row.src_kind == kind and row.src_id == id_
        other_kind, other_id = (row.dst_kind, row.dst_id) if is_out else (row.src_kind, row.src_id)
        if other_kind in ("note", "item"):
            note_ids.add(other_id)
        elif other_kind == "post":
            post_ids.add(other_id)
        elif other_kind == "project":
            project_ids.add(other_id)
    notes_by_id = (
        {n.id: n for n in session.scalars(select(Note).where(Note.id.in_(note_ids))).all()}
        if note_ids else {}
    )
    posts_by_id = (
        {p.id: p for p in session.scalars(select(Post).where(Post.id.in_(post_ids))).all()}
        if post_ids else {}
    )
    projects_by_id = (
        {p.id: p for p in session.scalars(select(Project).where(Project.id.in_(project_ids))).all()}
        if project_ids else {}
    )
    _BY_ID = {"note": notes_by_id, "item": notes_by_id, "post": posts_by_id, "project": projects_by_id}

    seen: set[tuple[str, int]] = set()
    for row in rows:
        is_out = row.src_kind == kind and row.src_id == id_
        other = (row.dst_kind, row.dst_id) if is_out else (row.src_kind, row.src_id)
        preloaded = _BY_ID.get(other[0], {}).get(other[1])
        other_n = normalise(session, *other, _preloaded=preloaded)
        if other_n is None or other_n == (kind, id_) or other_n in seen:
            continue
        info = _entity_info(session, *other_n, _preloaded=preloaded)
        if info is None:
            continue
        if hidden and (hidden & set(info["tags"])):
            continue
        seen.add(other_n)
        groups[_GROUP_KEY[other_n[0]]].append({
            "kind": other_n[0], "id": other_n[1], "title": info["title"],
            "url": info["url"], "implicit": row.implicit,
            "direction": "out" if is_out else "in", "archived": info["archived"],
        })

    return groups


# A title has to be at least this long before it counts as a mention worth
# surfacing -- below it ("Go", "Hi") almost every body in the wall would
# match, which is noise dressed up as a feature.
MENTION_MIN_TITLE = 4

# SQL LIKE narrows the field before the real (whole-word) check runs; an
# unindexed scan of every note/post body is fine at this app's own scale but
# not unbounded, and 20 is already far more than the Linked panel could ever
# usefully show in one group.
MENTION_CANDIDATE_CAP = 20


def unlinked_mentions(
    session: Session, kind: str, id_: int, *, hidden_tags: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Notes, items and posts whose body mentions `(kind, id_)`'s own TITLE --
    the exact text, case-insensitive, whole word -- but carry no link
    (explicit or implicit, either direction) to it yet. Surfaced in the note
    editor's Linked panel as "Mentioned, not linked": the same nudge `#47`
    and a pasted note URL already get for free (reindex() turns either into
    a real implicit link the moment the body is saved) extended to a mention
    by NAME, which nothing auto-links today because a plain word has no
    marker saying "this is a reference" the way `#` or a URL does.

    Only ever answers something for a note or an item -- a post or a project
    has no title this app treats as this note's own name, so there is
    nothing here to search bodies FOR (dst_kind == 'note'/'item' rows in
    Link would still cover them if a caller ever asked from that side; this
    function does not, since the note editor is the only caller).

    A title under MENTION_MIN_TITLE characters is skipped outright, and the
    SQL LIKE pass over notes/items and posts each caps at
    MENTION_CANDIDATE_CAP rows before the Python `\\b...\\b` regex does the
    real whole-word, case-insensitive check LIKE alone can't -- LIKE would
    happily count "Budget" as a match inside "Budgeting", a different word
    entirely. `hidden_tags` drops a candidate carrying one of them, the same
    courtesy `linked()` above already extends a device that chose not to see
    it. Archived notes/items and templates, and archived posts, are excluded
    -- a stale mention pointing at something already put away is not worth
    surfacing here any more than it would be worth linking.
    """
    self_n = normalise(session, kind, id_)
    if self_n is None or self_n[0] not in ("note", "item"):
        return []
    kind, id_ = self_n

    note = session.get(Note, id_)
    if note is None:
        return []
    title = (note.title or "").strip()
    if len(title) < MENTION_MIN_TITLE:
        return []

    hidden = set(hidden_tags or [])
    pattern = re.compile(r"\b" + re.escape(title) + r"\b", re.IGNORECASE)
    like = f"%{title}%"

    existing = existing_targets(session, kind, id_)

    results: list[dict[str, Any]] = []

    note_rows = session.scalars(
        select(Note)
        .where(
            Note.id != id_, Note.archived.is_(False), Note.is_template.is_(False),
            Note.body.ilike(like),
        )
        .order_by(Note.id.desc())
        .limit(MENTION_CANDIDATE_CAP)
    ).all()
    for n in note_rows:
        other_kind = "item" if n.kind == "item" else "note"
        if (other_kind, n.id) in existing:
            continue
        if hidden & set(n.tags or []):
            continue
        if not pattern.search(n.body or ""):
            continue
        info = _entity_info(session, other_kind, n.id, _preloaded=n)
        if info is not None:
            results.append({"kind": other_kind, "id": n.id, "title": info["title"], "url": info["url"]})

    post_rows = session.scalars(
        select(Post)
        .where(Post.archived_at.is_(None), Post.body.ilike(like))
        .order_by(Post.id.desc())
        .limit(MENTION_CANDIDATE_CAP)
    ).all()
    for p in post_rows:
        if ("post", p.id) in existing:
            continue
        if hidden & set(p.tags or []):
            continue
        if not pattern.search(p.body or ""):
            continue
        info = _entity_info(session, "post", p.id, _preloaded=p)
        if info is not None:
            results.append({"kind": "post", "id": p.id, "title": info["title"], "url": info["url"]})

    return results[:MENTION_CANDIDATE_CAP]
