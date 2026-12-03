"""The homepage feed: one row per note / post thread / project / list, newest
first by when it was last OPENED.

`touch` is the write side (called from the routes that open an item, upserting
one `recent_open` row per item). `feed` is the read side. The ordering key is
``COALESCE(opened_at, <the item's own updated/created time>)`` -- an item never
opened sorts by when it was last changed, so a fresh install (empty ledger) is
simply "newest first".

Notes exclude Trash (`archived`), the user's Archive (`shelved`), templates and
project items (a Note with kind="item" is a card; opening one counts as opening
its PROJECT, see the caller in routers/ui.py). Posts are top-level only.
Hidden tags (a per-device courtesy, see services/device.py) drop a note or post
carrying one, exactly as the wall and the old homepage cards did.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import String, case, func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    ListBoard, ListItem, Note, Post, Project, RecentOpen, utcnow,
)
from app.services import notes as notes_svc
from app.services import projects as projects_svc
from app.services.markdown import plain_text
from app.util import ensure_utc

log = logging.getLogger("lifedash.recent")

KINDS = ("notes", "posts", "projects", "lists")
FEED_LIMIT = 60
SNIPPET_CHARS = 140


def _mine(actor_id: int | None):
    """The WHERE clause for one actor's rows; NULL needs IS NULL."""
    return RecentOpen.actor_id.is_(None) if actor_id is None else RecentOpen.actor_id == actor_id


def touch(
    session: Session, kind: str, ref_id: int, *, actor_id: int | None = None,
    now: datetime | None = None,
) -> None:
    """Record that `actor_id` just opened `kind`/`ref_id` (callers pass
    actors_svc.current(...).id). Upserts one row per (actor, item) and bumps
    its open_count; does NOT commit (the caller owns the transaction). autoflush is off in this app, so a row
    added earlier in the same unflushed session is looked for in `session.new`
    too, the same trick `_set_kv` uses."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    when = now or utcnow()
    row = session.scalar(
        select(RecentOpen).where(
            RecentOpen.kind == kind, RecentOpen.ref_id == ref_id, _mine(actor_id),
        )
    )
    if row is None:
        row = next(
            (o for o in session.new
             if isinstance(o, RecentOpen) and o.kind == kind and o.ref_id == ref_id
             and o.actor_id == actor_id),
            None,
        )
    if row is None:
        session.add(RecentOpen(
            actor_id=actor_id, kind=kind, ref_id=ref_id, opened_at=when, open_count=1,
        ))
    else:
        row.opened_at = when
        row.open_count = (row.open_count or 0) + 1


def touch_safe(
    session: Session, kind: str, ref_id: int | None, actor_id: int | None = None,
) -> None:
    """`touch` + commit that can never break the page it rides on: any failure
    is logged and rolled back, and the caller carries on. Safe to call right
    after the route's own work is committed."""
    if not ref_id:
        return
    try:
        touch(session, kind, ref_id, actor_id=actor_id)
        session.commit()
    except Exception:  # noqa: BLE001
        session.rollback()
        log.warning("recent: could not record open of %s %s", kind, ref_id, exc_info=True)


def prune(session: Session) -> int:
    """Drop ledger rows whose item no longer exists. Cheap; callers may run it
    opportunistically. Returns how many rows went."""
    gone = 0
    for kind, model in (("notes", Note), ("posts", Post), ("projects", Project), ("lists", ListBoard)):
        ids = select(model.id)
        for row in session.scalars(
            select(RecentOpen).where(RecentOpen.kind == kind, RecentOpen.ref_id.not_in(ids))
        ).all():
            session.delete(row)
            gone += 1
    return gone


def _hide(stmt, column, hidden_tags):  # noqa: ANN001
    """Drop rows whose JSON tag list carries a hidden tag -- the quoted form
    stops "ms" matching the tag "msp" (same match services/posts.py uses)."""
    for raw in hidden_tags or []:
        cleaned = notes_svc.clean_tag(raw)
        if cleaned:
            stmt = stmt.where(~column.cast(String).like(f'%"{cleaned}"%'))
    return stmt


def _excerpt(body: str | None, limit: int = SNIPPET_CHARS) -> str:
    return plain_text(body or "", limit).strip()


def _opens(kind: str, id_col, actor_id: int | None):  # noqa: ANN001
    """The join condition tying an item to THIS actor's open row (if any)."""
    return (RecentOpen.kind == kind) & (RecentOpen.ref_id == id_col) & _mine(actor_id)


def _opened(created_at):  # noqa: ANN001
    """This actor's open time, ignoring a STALE one: SQLite reuses the id of a
    deleted row, so an open recorded for an old item with the same id must not
    count for the new item that inherited it. An open that predates the item's
    own creation cannot be about it."""
    return case((RecentOpen.opened_at >= created_at, RecentOpen.opened_at), else_=None)


def _note_rows(
    session: Session, hidden_tags: list[str], limit: int, actor_id: int | None,
) -> list[dict[str, Any]]:
    key = func.coalesce(_opened(Note.created_at), Note.updated_at)
    stmt = (
        select(Note, _opened(Note.created_at))
        .outerjoin(RecentOpen, _opens("notes", Note.id, actor_id))
        .where(
            Note.kind == "note", Note.archived.is_(False), Note.shelved.is_(False),
            Note.is_template.is_(False),
        )
    )
    stmt = _hide(stmt, Note.tags, hidden_tags).order_by(key.desc(), Note.id.desc()).limit(limit)
    rows = []
    for note, opened_at in session.execute(stmt).all():
        body = _excerpt(note.body)
        title = (note.title or "").strip() or _excerpt(note.body, 60) or "Untitled note"
        rows.append({
            "kind": "notes", "label": "Note", "icon": "note", "id": note.id,
            "title": title,
            # A titled note shows its body under the title; an untitled one
            # already used the body as its title, so it has no second line.
            "snippet": body if (note.title or "").strip() else "",
            "href": f"/notes?note={note.id}",
            "ts": opened_at or note.updated_at, "opened": opened_at is not None,
            "verb": "edited",
        })
    return rows


def _post_rows(
    session: Session, hidden_tags: list[str], limit: int, actor_id: int | None,
) -> list[dict[str, Any]]:
    key = func.coalesce(_opened(Post.created_at), Post.created_at)
    stmt = (
        select(Post, _opened(Post.created_at))
        .outerjoin(RecentOpen, _opens("posts", Post.id, actor_id))
        .options(selectinload(Post.author))
        .where(Post.archived_at.is_(None), Post.root_id.is_(None))
    )
    stmt = _hide(stmt, Post.tags, hidden_tags).order_by(key.desc(), Post.id.desc()).limit(limit)
    rows = []
    for post, opened_at in session.execute(stmt).all():
        who = (
            f"@{post.author.handle}" if post.author is not None
            else (post.source or "unknown source")
        )
        body = _excerpt(post.body)
        title = (post.title or "").strip() or _excerpt(post.body, 80) or "Untitled post"
        parts = [who]
        if (post.title or "").strip() and body:
            parts.append(body)
        if post.reply_count:
            parts.append(f"{post.reply_count} repl{'y' if post.reply_count == 1 else 'ies'}")
        rows.append({
            "kind": "posts", "label": "Post", "icon": "feed", "id": post.id,
            "title": title, "snippet": " · ".join(parts),
            "href": f"/posts?post={post.id}",
            "ts": opened_at or post.created_at, "opened": opened_at is not None,
            "verb": "posted",
        })
    return rows


def _project_rows(session: Session, limit: int, actor_id: int | None) -> list[dict[str, Any]]:
    key = func.coalesce(_opened(Project.created_at), Project.updated_at)
    stmt = (
        select(Project, _opened(Project.created_at))
        .outerjoin(RecentOpen, _opens("projects", Project.id, actor_id))
        .where(Project.archived_at.is_(None))
        .order_by(key.desc(), Project.id.desc()).limit(limit)
    )
    pairs = session.execute(stmt).all()
    summaries = projects_svc.grid_summaries(session, [p for p, _ in pairs])
    rows = []
    for project, opened_at in pairs:
        done, total = summaries.get(project.id, {}).get("progress", (0, 0))
        counts = summaries.get(project.id, {}).get("counts", {})
        meta = f"{total - done} open item{'' if total - done == 1 else 's'}" if total else "No items yet"
        if counts.get("overdue"):
            meta += f" · {counts['overdue']} overdue"
        elif counts.get("soon"):
            meta += f" · {counts['soon']} due soon"
        rows.append({
            "kind": "projects", "label": "Project", "icon": "board", "id": project.id,
            "title": project.name, "snippet": meta,
            "href": f"/projects?project={project.id}",
            "ts": opened_at or project.updated_at, "opened": opened_at is not None,
            "verb": "edited",
        })
    return rows


def _list_rows(session: Session, limit: int, actor_id: int | None) -> list[dict[str, Any]]:
    key = func.coalesce(_opened(ListBoard.created_at), ListBoard.updated_at)
    stmt = (
        select(ListBoard, _opened(ListBoard.created_at))
        .outerjoin(RecentOpen, _opens("lists", ListBoard.id, actor_id))
        .where(ListBoard.archived_at.is_(None), ListBoard.trashed_at.is_(None))
        .order_by(key.desc(), ListBoard.id.desc()).limit(limit)
    )
    pairs = session.execute(stmt).all()
    open_by_board: dict[int, int] = {}
    if pairs:
        open_by_board = dict(session.execute(
            select(ListItem.board_id, func.count())
            .where(ListItem.board_id.in_([b.id for b, _ in pairs]), ListItem.checked.is_(False))
            .group_by(ListItem.board_id)
        ).all())
    rows = []
    for board, opened_at in pairs:
        n = open_by_board.get(board.id, 0)
        rows.append({
            "kind": "lists", "label": "Shopping" if board.kind == "shopping" else "List",
            "icon": "checklist", "id": board.id,
            "title": board.name, "snippet": f"{n} open",
            "href": f"/lists?board={board.id}",
            "ts": opened_at or board.updated_at, "opened": opened_at is not None,
            "verb": "edited",
        })
    return rows


def feed(
    session: Session, *, hidden_tags: list[str] | None = None,
    kinds: set[str] | list[str] | None = None, limit: int = FEED_LIMIT,
    actor_id: int | None = None,
) -> list[dict[str, Any]]:
    """The merged feed, newest first, at most `limit` rows. `kinds` limits it to
    the sections that exist and are visible (a hidden Lists section must not
    leak its boards onto the front page); None means all four. Each kind is
    capped at `limit` in SQL, so the merge never holds more than 4 x limit.
    Only `actor_id`'s own opens count; someone else's never reorder this feed."""
    wanted = set(KINDS if kinds is None else kinds)
    hidden = list(hidden_tags or [])
    rows: list[dict[str, Any]] = []
    if "notes" in wanted:
        rows += _note_rows(session, hidden, limit, actor_id)
    if "posts" in wanted:
        rows += _post_rows(session, hidden, limit, actor_id)
    if "projects" in wanted:
        rows += _project_rows(session, limit, actor_id)
    if "lists" in wanted:
        rows += _list_rows(session, limit, actor_id)
    rows.sort(key=lambda r: (ensure_utc(r["ts"]), r["id"]), reverse=True)
    return rows[:limit]
