"""Projects: Kanban boards over the Notes table.

A project item IS a Note (kind="item", see models.py) plus one ProjectItem
row -- every note feature (editor, tags, attachments, history, collab,
templates, reminders, colour, pin) applies to an item for free, because this
module writes the note through notes_svc.create_note()/update_note() exactly
as the UI's own note editor does. What lives here is only the part a Note has
no notion of: which board an item is on, which column, where it sits, its
dates, priority, estimate and who it's assigned to.

The Notes wall hides items (notes_svc.list_notes()'s own default kind="note")
and Projects shows them -- this module is that "shows them" half: board(),
table(), gantt_rows() and calendar() all query Note directly rather than
through list_notes(), because they need every item on a board regardless of
which notebook feature it happens to also be using.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.util import local_today
from app.models import Actor, Bucket, ItemDependency, Note, Project, ProjectItem, utcnow
from app.services import links as links_svc
from app.services import notes as notes_svc
from app.services.notify import notify
from app.util import ensure_utc

PRIORITIES = ("none", "low", "med", "high", "urgent")

# Seeded on every new project (create_project below). "Done" is the one
# column moving an item into stamps done_at -- see update_item()/move_item().
DEFAULT_BUCKETS = ("Backlog", "Doing", "Done")

# Same spacing convention as notes_svc.REORDER_GAP, reused rather than
# reimplemented: gap-based integers, wide enough that ordinary drags never
# run out of room between two neighbours, renumbered back to even spacing
# for the rare case that does.
REORDER_GAP = notes_svc.REORDER_GAP

# How close a due date has to be to count as "soon" rather than "none" --
# due_soon()'s own default window, and the same threshold board()/table()
# use per item for their own `due_status`.
DUE_SOON_DAYS = 3


def _next_position(session: Session, model: type, column: Any, **filters: Any) -> int:
    """The next gap-integer position after every row matching `filters` --
    a plain SQL MAX(), never a Python max() over an ORM relationship
    collection. The session this module's callers share (one API request,
    or one test) does not have autoflush/expire-on-commit on (see db.py), so
    a relationship like `bucket.items` loaded once stays CACHED across a
    later flush -- two create_item() calls into the same bucket in one
    session would both read the same stale "top" and collide on one
    position without this. Querying fresh every time is what move_item()'s
    own sibling/count logic relies on too."""
    stmt = select(func.max(column))
    for attr, value in filters.items():
        stmt = stmt.where(getattr(model, attr) == value)
    top = session.scalar(stmt)
    return (top or 0) + REORDER_GAP


def _all_buckets(session: Session, project_id: int) -> list[Bucket]:
    """Same "always fresh" rule as _all_items() below, for `project.buckets`."""
    return list(session.scalars(
        select(Bucket).where(Bucket.project_id == project_id).order_by(Bucket.position)
    ).all())


def _all_items(session: Session, project_id: int) -> list[ProjectItem]:
    """Every item row on `project_id`, queried fresh -- see
    _next_position()'s own docstring for why this module never reads
    `project.items`/`bucket.items` after an earlier mutation in the same
    session might have cached them stale. Every multi-item reader below
    (project_progress, board, table, gantt_rows, calendar, delete_project)
    goes through this one query instead.

    Eager-loads `note`, `bucket` and `assignee` (selectinload: one extra
    query PER RELATIONSHIP, not per row) -- every caller above touches all
    three per item (item_to_dict reads note/assignee, board()/the WIP check
    reads bucket), which without this was a lazy SELECT per item per
    relationship: a 40-item board cost well over a hundred queries just to
    render, on top of whatever the caller itself ran.
    """
    return list(session.scalars(
        select(ProjectItem)
        .options(
            selectinload(ProjectItem.note), selectinload(ProjectItem.bucket),
            selectinload(ProjectItem.assignee),
        )
        .where(ProjectItem.project_id == project_id)
    ).all())


def items_for_project(session: Session, project_id: int) -> list[ProjectItem]:
    """Public wrapper around _all_items() -- for a caller outside this module
    (routers/ui.py's _projects_context) that wants to fetch a project's items
    ONCE and hand the same list into table()/board()/calendar()/gantt_rows()
    itself, rather than let each of those run its own query for the same
    open project in the same request. See _all_items()'s own docstring for
    what's eager-loaded and why it's always a fresh query, never a cached
    relationship."""
    return _all_items(session, project_id)


def _visible(items: list[ProjectItem], hidden_tags: set[str] | None) -> list[ProjectItem]:
    """Every list-shaped reader in this module (board/table/gantt/calendar/
    due_soon/overdue) takes the same `hidden_tags` and drops items whose note
    carries one of them -- one helper so "hidden" means exactly one thing
    everywhere it's checked, same convention as ui.py's own per-device hidden
    tag filtering on the Notes wall."""
    if not hidden_tags:
        return items
    return [i for i in items if not (hidden_tags & set((i.note.tags if i.note else None) or []))]


# The filter bar's own five keys (slice 9A) -- "assignee" is an actor handle,
# "priority" one of PRIORITIES, "tag" a bare tag (no "#"), "due" one of
# DUE_FILTER_VALUES below, "q" a case-insensitive title substring. Threaded
# through board()/table() as one small dict rather than five separate kwargs
# so a pulse refresh (ui.py's own /body route) can carry "whatever the bar
# currently shows" as a single value, and so ui.py's own cookie (board_filters,
# see device.py) has one shape to store per project.
# "today" (slice 9F) is the Today card's own deep link -- exactly the items
# due_soon() would call due right now rather than the wider "soon" window
# "week" already covers, so a homepage row that says "3 due today" lands on
# a board showing only those three, not the whole week's worth.
DUE_FILTER_VALUES = ("today", "overdue", "week", "none")


def _item_matches_filters(item: ProjectItem, filters: dict[str, str] | None) -> bool:
    if not filters:
        return True
    if filters.get("assignee"):
        if item.assignee is None or item.assignee.handle != filters["assignee"]:
            return False
    if filters.get("priority"):
        if item.priority != filters["priority"]:
            return False
    if filters.get("tag"):
        if filters["tag"] not in ((item.note.tags if item.note else None) or []):
            return False
    due = filters.get("due")
    if due:
        status = _due_status(item)
        if due == "today" and item.due_date != local_today():
            return False
        if due == "overdue" and status != "overdue":
            return False
        if due == "week":
            # "This week" -- due within DUE_SOON_DAYS-or-sooner from today,
            # not yet done. Deliberately the same window _due_status already
            # calls "soon" rather than a second, competing definition of
            # "week" -- one clock, one meaning, everywhere a due filter reads it.
            if status not in ("overdue", "soon"):
                return False
        if due == "none" and item.due_date is not None:
            return False
    q = filters.get("q")
    if q:
        title = (item.note.title if item.note else None) or ""
        if q.lower() not in title.lower():
            return False
    return True


def _filtered(items: list[ProjectItem], filters: dict[str, str] | None) -> list[ProjectItem]:
    if not filters:
        return items
    return [i for i in items if _item_matches_filters(i, filters)]


# ------------------------------------------------------------------ projects


def create_project(
    session: Session, *, name: str, description: str = "",
    color: str | None = None, icon: str | None = None,
) -> Project:
    """Seeds the three default buckets (Backlog/Doing/Done, Done marked
    is_done) so a brand-new board is never an empty shell with nowhere to put
    a card."""
    project = Project(
        name=(name or "").strip() or "Untitled project",
        description=description or "",
        color=notes_svc.clean_color(color),
        icon=(icon or "").strip() or None,
    )
    session.add(project)
    session.flush()
    for i, bucket_name in enumerate(DEFAULT_BUCKETS):
        session.add(Bucket(
            project_id=project.id, name=bucket_name, position=(i + 1) * REORDER_GAP,
            is_done=(bucket_name == "Done"),
        ))
    session.flush()
    return project


COL_WIDTHS = ("narrow", "normal", "wide", "xwide")


def update_project(session: Session, project: Project, **fields: Any) -> Project:
    if "name" in fields and fields["name"] is not None:
        project.name = (fields["name"] or "").strip() or project.name
    if "description" in fields and fields["description"] is not None:
        project.description = fields["description"]
    if "color" in fields:
        project.color = notes_svc.clean_color(fields["color"])
    if "icon" in fields:
        project.icon = (fields["icon"] or "").strip() or None
    if fields.get("col_width") is not None:
        if fields["col_width"] not in COL_WIDTHS:
            raise ValueError(f"col_width must be one of {', '.join(COL_WIDTHS)}")
        project.col_width = fields["col_width"]
    project.updated_at = utcnow()
    session.flush()
    # Only the description can carry a #47/"/notes?note=" mention -- name,
    # colour and icon are never markdown, see reindex()'s own docstring for
    # why running it on an unchanged description still costs almost nothing.
    links_svc.reindex(session, "project", project.id, project.description or "")
    return project


def archive_project(session: Session, project: Project) -> Project:
    project.archived_at = utcnow()
    session.flush()
    return project


def restore_project(session: Session, project: Project) -> Project:
    project.archived_at = None
    session.flush()
    return project


def delete_project(session: Session, project: Project, *, hard: bool = False) -> None:
    """`hard=True` deletes every item's own note too -- ProjectItem/Bucket
    both cascade off `project` at the DB level (see models.py's
    ondelete="CASCADE"), but a Note has no FK back to Project, so deleting
    the project alone leaves an orphaned note behind on the Notes wall...
    except the wall never shows it (kind="item"), so "orphaned" here means
    invisible and undeletable rather than lost. `hard=True` is the loud,
    explicit way to actually remove those notes too."""
    if hard:
        for item in _all_items(session, project.id):
            notes_svc.delete_note(session, item.note_id)
    session.delete(project)
    session.flush()


def list_projects(
    session: Session, *, archived: bool | None = False,
    q: str | None = None, limit: int | None = None,
) -> list[Project]:
    """`q` filters name/description in SQL (added 12E) -- callers used to load
    every non-archived project and filter in Python (fine for a page that
    already wants the whole list, wasteful for a picker that types one
    keystroke at a time and only ever wants a handful of hits). `limit` is
    likewise opt-in: every pre-existing caller wants the whole board list and
    passes neither, so both default to "no filtering, no cap" and behave
    exactly as before.
    """
    stmt = select(Project)
    if archived is not None:
        stmt = stmt.where(Project.archived_at.is_not(None) if archived else Project.archived_at.is_(None))
    if q and q.strip():
        needle = f"%{q.strip().lower()}%"
        stmt = stmt.where(or_(
            func.lower(func.coalesce(Project.name, "")).like(needle),
            func.lower(func.coalesce(Project.description, "")).like(needle),
        ))
    stmt = stmt.order_by(Project.position, Project.id)
    if limit:
        stmt = stmt.limit(limit)
    return list(session.scalars(stmt).all())


def project_progress(session: Session, project: Project) -> tuple[int, int]:
    """(done, total) live (non-archived) items on this board -- "done" means
    the item's own bucket is marked is_done, mirroring update_item()'s own
    done_at rule rather than re-deriving it from the checklist inside the
    note (a card can be "Done" with no checklist in it at all)."""
    done = 0
    total = 0
    for item in _all_items(session, project.id):
        if item.note is None or item.note.archived:
            continue
        total += 1
        if item.bucket is not None and item.bucket.is_done:
            done += 1
    return done, total


def project_counts(session: Session, project: Project) -> dict[str, Any]:
    """The grid card's own at-a-glance line -- "3 items · 1 overdue ·
    updated 2h ago" -- off the same live-items query project_progress()
    already runs, rather than a second board()/table() call per card.
    `updated_at` falls back to the project's own row (never dated, never
    touched) when it has no live items at all."""
    items = [i for i in _all_items(session, project.id) if i.note is not None and not i.note.archived]
    total = len(items)
    overdue_n = sum(1 for i in items if _due_status(i) == "overdue")
    soon_n = sum(1 for i in items if _due_status(i) == "soon")
    updated_at = ensure_utc(project.updated_at)
    for i in items:
        if i.note is not None and ensure_utc(i.note.updated_at) > updated_at:
            updated_at = ensure_utc(i.note.updated_at)
    return {"total": total, "overdue": overdue_n, "soon": soon_n, "updated_at": updated_at}


def grid_summaries(session: Session, projects: list[Project]) -> dict[int, dict[str, Any]]:
    """{project.id: {"progress": (done, total), "counts": {...}}} for every
    project on the grid, off ONE combined items query instead of
    project_progress()+project_counts() each running their own _all_items()
    PER PROJECT CARD -- that was 8 queries (2 calls x [1 select + 3
    selectinload]) for every row on the grid, the single largest contributor
    to slice 18D's projects-views statement count (found by auditor d/g's
    measure.py tables: `/projects` at 63 statements, five seeded projects x
    8 = 40 of them just this). Same per-item math as project_progress/
    project_counts above (kept as their own public functions for the single-
    project callers in mcp/resources.py, mcp/tools_projects.py and
    routers/agent.py, which never had an N+1 to fix), just run once across
    every project's items at once and grouped back out by project_id."""
    project_ids = [p.id for p in projects]
    if not project_ids:
        return {}
    items = list(session.scalars(
        select(ProjectItem)
        .options(
            selectinload(ProjectItem.note), selectinload(ProjectItem.bucket),
            selectinload(ProjectItem.assignee),
        )
        .where(ProjectItem.project_id.in_(project_ids))
    ).all())
    by_project: dict[int, list[ProjectItem]] = {}
    for item in items:
        by_project.setdefault(item.project_id, []).append(item)

    out: dict[int, dict[str, Any]] = {}
    for project in projects:
        live = [
            i for i in by_project.get(project.id, [])
            if i.note is not None and not i.note.archived
        ]
        done = sum(1 for i in live if i.bucket is not None and i.bucket.is_done)
        total = len(live)
        overdue_n = sum(1 for i in live if _due_status(i) == "overdue")
        soon_n = sum(1 for i in live if _due_status(i) == "soon")
        updated_at = ensure_utc(project.updated_at)
        for i in live:
            if i.note is not None and ensure_utc(i.note.updated_at) > updated_at:
                updated_at = ensure_utc(i.note.updated_at)
        out[project.id] = {
            "progress": (done, total),
            "counts": {
                "total": total, "overdue": overdue_n, "soon": soon_n,
                "updated_at": updated_at,
            },
        }
    return out


# -------------------------------------------------------------------- buckets


def add_bucket(
    session: Session, project: Project, name: str, *,
    wip_limit: int | None = None, is_done: bool = False,
) -> Bucket:
    bucket = Bucket(
        project_id=project.id, name=(name or "").strip() or "Untitled",
        position=_next_position(session, Bucket, Bucket.position, project_id=project.id),
        wip_limit=wip_limit, is_done=is_done,
    )
    session.add(bucket)
    session.flush()
    return bucket


def rename_bucket(session: Session, bucket: Bucket, name: str) -> Bucket:
    bucket.name = (name or "").strip() or bucket.name
    session.flush()
    return bucket


def set_wip_limit(session: Session, bucket: Bucket, limit: int | None) -> Bucket:
    bucket.wip_limit = limit
    session.flush()
    return bucket


def reorder_bucket(session: Session, bucket: Bucket, before_bucket: Bucket | None) -> bool:
    """Same gap-integer scheme as notes_svc.reorder_note, scoped to one
    project's own buckets."""
    # A fresh query, not `bucket.project.buckets` -- see _next_position()'s
    # own docstring for why an ORM relationship can't be trusted after an
    # earlier mutation in the same session.
    siblings = list(session.scalars(
        select(Bucket)
        .where(Bucket.project_id == bucket.project_id, Bucket.id != bucket.id)
        .order_by(Bucket.position)
    ).all())
    if before_bucket is not None and before_bucket.id not in {s.id for s in siblings}:
        before_bucket = None

    index = len(siblings) if before_bucket is None else next(
        (i for i, s in enumerate(siblings) if s.id == before_bucket.id), len(siblings)
    )
    left = siblings[index - 1].position if index > 0 else 0
    right = siblings[index].position if index < len(siblings) else None
    if right is None:
        new_position = left + REORDER_GAP
    elif right - left <= 1:
        for i, sib in enumerate(siblings):
            sib.position = (i + 1) * REORDER_GAP
        session.flush()
        left = siblings[index - 1].position if index > 0 else 0
        right = siblings[index].position
        new_position = (left + right) // 2
    else:
        new_position = (left + right) // 2
    bucket.position = new_position
    session.flush()
    return True


def delete_bucket(session: Session, bucket: Bucket, move_to: Bucket) -> None:
    """Never orphan items: every item on `bucket` moves to `move_to` first,
    landing at the bottom of it, before the (now-empty) bucket is dropped."""
    if move_to.id == bucket.id:
        raise ValueError("move_to must be a different bucket")
    bottom = session.scalar(
        select(func.max(ProjectItem.position)).where(ProjectItem.bucket_id == move_to.id)
    ) or 0
    to_move = list(session.scalars(
        select(ProjectItem)
        .where(ProjectItem.bucket_id == bucket.id)
        .order_by(ProjectItem.position)
    ).all())
    for i, item in enumerate(to_move):
        item.bucket_id = move_to.id
        item.position = bottom + (i + 1) * REORDER_GAP
        _apply_done_state(item, move_to)
    session.flush()
    session.delete(bucket)
    session.flush()


# ----------------------------------------------------------------------- items


def _apply_done_state(item: ProjectItem, bucket: Bucket) -> None:
    """Moving INTO an is_done bucket stamps done_at; moving OUT clears it.
    Shared by update_item() and move_item() so the rule can't drift between
    the two write paths a card's bucket can change through."""
    if bucket.is_done and item.done_at is None:
        item.done_at = utcnow()
    elif not bucket.is_done and item.done_at is not None:
        item.done_at = None


def create_item(
    session: Session, project: Project, bucket: Bucket, *,
    title: str | None = None, body: str = "", tags: list[str] | None = None,
    source: str = "ui", start_date: date | None = None, due_date: date | None = None,
    priority: str = "none", estimate_hours: float | None = None,
    milestone: bool = False, assignee: Actor | None = None,
) -> ProjectItem:
    if start_date is not None and due_date is not None and start_date > due_date:
        raise ValueError("start_date must not be after due_date")
    note = notes_svc.create_note(
        session, body=body, title=title, tags=tags, source=source, kind="item",
    )
    item = ProjectItem(
        note_id=note.id, project_id=project.id, bucket_id=bucket.id,
        position=_next_position(session, ProjectItem, ProjectItem.position, bucket_id=bucket.id),
        start_date=start_date, due_date=due_date,
        priority=priority if priority in PRIORITIES else "none",
        estimate_hours=estimate_hours, milestone=bool(milestone),
        assignee_actor_id=assignee.id if assignee else None,
    )
    if bucket.is_done:
        item.done_at = utcnow()
    session.add(item)
    session.flush()
    return item


def update_item(
    session: Session, item: ProjectItem, *,
    actor_device: str | None = None, actor_source: str = "ui", **fields: Any,
) -> ProjectItem:
    """Updates both halves of a card in one call: note fields
    (title/body/tags/pinned/color/archived) go through notes_svc.update_note
    -- so history, the `files` tag and collab all behave exactly as they do
    for a plain note -- and project fields land on this row directly.

    Moving the bucket THROUGH here (rather than only via move_item) is
    allowed for a PATCH that only wants to change the column, not the
    position within it -- it lands at the bottom of the new bucket, same as
    a fresh create would.
    """
    note_fields = {
        k: v for k, v in fields.items()
        if k in ("title", "body", "tags", "pinned", "color", "archived")
    }

    # Validate EVERYTHING before the first write. update_note can move an
    # orphaned attachment into the media trash (an os.replace), which a
    # rollback of the DB transaction does not undo -- so a ValueError raised
    # after it left a still-referenced file in the trash.
    start_date = fields.get("start_date", item.start_date)
    due_date = fields.get("due_date", item.due_date)
    if start_date is not None and due_date is not None and start_date > due_date:
        raise ValueError("start_date must not be after due_date")
    new_bucket: Bucket | None = None
    if "bucket_id" in fields and fields["bucket_id"] is not None and fields["bucket_id"] != item.bucket_id:
        new_bucket = session.get(Bucket, fields["bucket_id"])
        if new_bucket is None or new_bucket.project_id != item.project_id:
            raise ValueError("bucket does not belong to this project")

    if note_fields:
        notes_svc.update_note(
            session, item.note, actor_device=actor_device, actor_source=actor_source,
            **note_fields,
        )

    if "start_date" in fields:
        item.start_date = fields["start_date"]
    if "due_date" in fields:
        item.due_date = fields["due_date"]

    if "priority" in fields and fields["priority"] is not None:
        item.priority = fields["priority"] if fields["priority"] in PRIORITIES else "none"
    if "estimate_hours" in fields:
        item.estimate_hours = fields["estimate_hours"]
    if "milestone" in fields and fields["milestone"] is not None:
        item.milestone = bool(fields["milestone"])
    if "assignee" in fields:
        assignee = fields["assignee"]
        item.assignee_actor_id = assignee.id if assignee else None

    if new_bucket is not None:
        item.bucket_id = new_bucket.id
        item.position = _next_position(
            session, ProjectItem, ProjectItem.position, bucket_id=new_bucket.id,
        )
        _apply_done_state(item, new_bucket)

    item.updated_at = utcnow()
    session.flush()
    return item


def move_item(session: Session, item: ProjectItem, bucket: Bucket, before_item: ProjectItem | None) -> bool:
    """Moves a card to a (possibly new) bucket at a specific position --
    `before_item` names the card this one should now sit directly above,
    None for the bottom of the bucket. Same gap-integer scheme as
    notes_svc.reorder_note, scoped to `bucket`'s own items.

    Returns whether `bucket` is now over its own WIP limit (informational --
    see Bucket.wip_limit's own docstring for why this never refuses a move).
    """
    if bucket.project_id != item.project_id:
        raise ValueError("bucket does not belong to this project")
    if before_item is not None and (before_item.id == item.id or before_item.bucket_id != bucket.id):
        before_item = None

    _apply_done_state(item, bucket)
    item.bucket_id = bucket.id

    # A fresh query, not `bucket.items` -- see _next_position()'s own
    # docstring for why an ORM relationship collection can't be trusted
    # after an earlier mutation in the same session. autoflush is off (see
    # db.py), so this still reads the OLD bucket_id for `item` itself, which
    # is exactly why it's excluded by id rather than relied on to already be
    # missing.
    siblings = list(session.scalars(
        select(ProjectItem)
        .where(ProjectItem.bucket_id == bucket.id, ProjectItem.id != item.id)
        .order_by(ProjectItem.position)
    ).all())

    def _renumber() -> None:
        for i, sib in enumerate(siblings):
            sib.position = (i + 1) * REORDER_GAP
        session.flush()

    if any(sib.position is None for sib in siblings):
        _renumber()

    if before_item is None:
        index = len(siblings)
    else:
        try:
            index = next(i for i, s in enumerate(siblings) if s.id == before_item.id)
        except StopIteration:
            index = len(siblings)

    left = siblings[index - 1].position if index > 0 else 0
    right = siblings[index].position if index < len(siblings) else None
    if right is None:
        new_position = left + REORDER_GAP
    else:
        if right - left <= 1:
            _renumber()
            left = siblings[index - 1].position if index > 0 else 0
            right = siblings[index].position
        new_position = (left + right) // 2

    item.position = new_position
    item.updated_at = utcnow()
    session.flush()

    # A fresh COUNT, for the same reason siblings above is a fresh query --
    # `item` is now actually IN `bucket` at the DB level after the flush.
    current_count = session.scalar(
        select(func.count()).select_from(ProjectItem).where(ProjectItem.bucket_id == bucket.id)
    ) or 0
    over_wip = bucket.wip_limit is not None and current_count > bucket.wip_limit
    return over_wip


BULK_ACTIONS = ("move", "priority", "assign", "tag", "archive", "restore")


def bulk_update(
    session: Session, items: list[ProjectItem], action: str, value: str,
) -> int:
    """The floating action bar's own five verbs (slice 9A), one item at a
    time through update_item() -- reusing that function's own note/project
    split rather than a bespoke bulk SQL UPDATE, so a bulk move through here
    stamps done_at (moving into a Done bucket) and bumps updated_at exactly
    the same way one card dragged by hand would. Returns how many items were
    actually touched, for the bar's own "N moved" toast; a bad `value` for
    "move"/"assign" (a bucket/actor id that doesn't resolve) is skipped
    rather than raising, so one bad row in a multi-select doesn't sink the
    other nine.

    "tag" ADDS a tag to whatever the item already has (never replaces the
    list) -- see notes_svc.clean_tag for why a tag is only ever compared
    lowercase and slug-shaped. "restore" is the inverse of "archive". "archive" reuses the note's own `archived`
    flag through update_item's note_fields split. `archived` is Trash (30-day
    purge), so this is the same as the single-card editor's Delete; the bar
    labels it Delete.
    """
    if action not in BULK_ACTIONS:
        raise ValueError(f"unknown bulk action {action!r}")
    touched = 0
    for item in items:
        try:
            if action == "move":
                bucket = session.get(Bucket, int(value))
                if bucket is None or bucket.project_id != item.project_id:
                    continue
                update_item(session, item, bucket_id=bucket.id)
            elif action == "priority":
                if value not in PRIORITIES:
                    continue
                update_item(session, item, priority=value)
            elif action == "assign":
                actor = session.scalar(select(Actor).where(Actor.handle == value)) if value else None
                if value and actor is None:
                    continue
                update_item(session, item, assignee=actor)
            elif action == "tag":
                cleaned = notes_svc.clean_tag(value)
                if not cleaned:
                    continue
                existing = list((item.note.tags if item.note else None) or [])
                if cleaned not in existing:
                    existing.append(cleaned)
                update_item(session, item, tags=existing)
            elif action == "archive":
                update_item(session, item, archived=True)
            elif action == "restore":
                # Undo of "archive" (the bar's Delete toast): back out of Trash.
                update_item(session, item, archived=False)
        except ValueError:
            continue
        touched += 1
    return touched


def delete_item(session: Session, item: ProjectItem) -> None:
    """Hard-deletes the note -- the project_item row cascades off it at the
    DB level (see models.py's ondelete="CASCADE" + db.py's
    `PRAGMA foreign_keys=ON`), so this is the one call notes_svc.delete_note
    already is for a plain note."""
    notes_svc.delete_note(session, item.note_id)


# ----------------------------------------------------------------- read views


def _due_status(item: ProjectItem, *, today: date | None = None) -> str:
    today = today or local_today()
    if item.due_date is None or item.done_at is not None:
        return "none"
    if item.due_date < today:
        return "overdue"
    if item.due_date <= today + timedelta(days=DUE_SOON_DAYS):
        return "soon"
    return "none"


def item_to_dict(item: ProjectItem) -> dict[str, Any]:
    """Note fields + project fields -- the shape both the API's item
    endpoints and board()/table() below embed under "item" or return
    directly. Deliberately flat rather than nested {"note": {...}, "item":
    {...}}: an agent reading a card wants one object, not two to merge."""
    note = item.note
    return {
        "id": item.id,
        "note_id": item.note_id,
        "project_id": item.project_id,
        "bucket_id": item.bucket_id,
        "position": item.position,
        "title": note.title if note else None,
        "body": note.body if note else "",
        "tags": list(note.tags or []) if note else [],
        "pinned": bool(note.pinned) if note else False,
        "color": note.color if note else None,
        "archived": bool(note.archived) if note else False,
        "source": note.source if note else "ui",
        "start_date": item.start_date.isoformat() if item.start_date else None,
        "due_date": item.due_date.isoformat() if item.due_date else None,
        "done_at": ensure_utc(item.done_at).isoformat() if item.done_at else None,
        "priority": item.priority,
        "estimate_hours": item.estimate_hours,
        "milestone": item.milestone,
        "assignee": item.assignee.handle if item.assignee else None,
        "task_progress": notes_svc.task_progress(note.body if note else ""),
        "due_status": _due_status(item),
        "created_at": ensure_utc(item.created_at).isoformat(),
        "updated_at": ensure_utc(item.updated_at).isoformat(),
    }


def board(
    session: Session, project: Project, *, hidden_tags: set[str] | None = None,
    filters: dict[str, str] | None = None, items: list[ProjectItem] | None = None,
) -> list[dict[str, Any]]:
    """Every bucket, in position order, each with its own ordered,
    non-archived items -- what the Kanban view (3B/3C) renders directly.

    `filters` (slice 9A's filter bar, see _item_matches_filters above) is
    applied AFTER hidden tags -- a hidden tag stays invisible no matter what
    the bar shows, same "hidden wins" rule due_soon()/overdue() already keep
    for the digest below.

    `items`: a pre-fetched _all_items() result, so a caller that already has
    one for this project (routers/ui.py's _projects_context, building
    board/list/gantt/calendar off the SAME open project in one request) can
    hand it in rather than pay for a fresh selectinload-laden query per
    view -- see that function's own comment for the combined statement count
    this was fixed alongside."""
    result: list[dict[str, Any]] = []
    all_items = items if items is not None else _all_items(session, project.id)
    for bucket in _all_buckets(session, project.id):
        live = [
            i for i in all_items
            if i.bucket_id == bucket.id and i.note is not None and not i.note.archived
        ]
        visible = _filtered(_visible(sorted(live, key=lambda i: i.position), hidden_tags), filters)
        result.append({
            "bucket": {
                "id": bucket.id, "name": bucket.name, "position": bucket.position,
                "wip_limit": bucket.wip_limit, "is_done": bucket.is_done,
                "over_wip": bucket.wip_limit is not None and len(live) > bucket.wip_limit,
            },
            "items": [item_to_dict(i) for i in visible],
        })
    return result


def table(
    session: Session, project: Project, *, sort: str = "position", direction: str = "asc",
    hidden_tags: set[str] | None = None, filters: dict[str, str] | None = None,
    items: list[ProjectItem] | None = None,
) -> list[dict[str, Any]]:
    """A flat, sortable row-per-item list -- the same rows board() shows,
    without the bucket grouping. Same `filters` contract as board() above.
    `items`: see board()'s own doc for why a caller may hand in a pre-fetched
    _all_items() result instead of letting this query one itself."""
    all_items = items if items is not None else _all_items(session, project.id)
    live = [i for i in all_items if i.note is not None and not i.note.archived]
    visible = _filtered(_visible(live, hidden_tags), filters)
    rows = [item_to_dict(i) for i in visible]

    sort_keys: dict[str, Any] = {
        "position": lambda r: (r["bucket_id"], r["position"]),
        "title": lambda r: (r["title"] or "").lower(),
        "priority": lambda r: PRIORITIES.index(r["priority"]) if r["priority"] in PRIORITIES else 0,
        "due_date": lambda r: r["due_date"] or "9999-99-99",
        "start_date": lambda r: r["start_date"] or "9999-99-99",
        "created_at": lambda r: r["created_at"],
        "updated_at": lambda r: r["updated_at"],
    }
    key = sort_keys.get(sort, sort_keys["position"])
    rows.sort(key=key, reverse=(direction == "desc"))
    return rows


def gantt_rows(
    session: Session, project: Project, *, hidden_tags: set[str] | None = None,
    items: list[ProjectItem] | None = None,
) -> dict[str, Any]:
    """Frappe Gantt shape: {"tasks": [...], "unscheduled": [...]}. An item
    with neither date never gets a bar -- there is nothing to draw -- and is
    listed separately instead. An item with only ONE date gets a one-day bar
    (start=due=that date) rather than being treated as unscheduled: a bare
    due date is still a real deadline worth a marker on the chart.

    `items`: see board()'s own doc for why a caller may hand in a pre-fetched
    _all_items() result instead of letting this query one itself.
    """
    all_items = items if items is not None else _all_items(session, project.id)
    live = [i for i in all_items if i.note is not None and not i.note.archived]
    visible = _visible(live, hidden_tags)

    dep_map: dict[int, list[str]] = {}
    for dep in session.scalars(
        select(ItemDependency).where(
            ItemDependency.to_item_id.in_([i.id for i in visible])
        )
    ).all():
        dep_map.setdefault(dep.to_item_id, []).append(str(dep.from_item_id))

    tasks: list[dict[str, Any]] = []
    unscheduled: list[dict[str, Any]] = []
    for item in visible:
        note = item.note
        start = item.start_date or item.due_date
        end = item.due_date or item.start_date
        if start is None or end is None:
            unscheduled.append(item_to_dict(item))
            continue

        progress_tuple = notes_svc.task_progress(note.body if note else "")
        progress = int(100 * progress_tuple[0] / progress_tuple[1]) if progress_tuple else 0

        status = _due_status(item)
        custom_class = "milestone" if item.milestone else (
            "done" if item.done_at is not None else ("overdue" if status == "overdue" else "")
        )
        tasks.append({
            "id": str(item.id),
            "name": (note.title if note and note.title else f"Item {item.id}"),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "progress": progress,
            "dependencies": ",".join(dep_map.get(item.id, [])),
            "custom_class": custom_class,
            # Not read by Frappe itself -- carried through for the chart's
            # own popup (projects.js), which wants bucket/priority on top of
            # the start/end/progress the library already shows.
            "priority": item.priority,
            "bucket": item.bucket.name if item.bucket else "",
            "_item_id": item.id,
            "_note_id": item.note_id,
            "_bucket": item.bucket_id,
        })
    return {"tasks": tasks, "unscheduled": unscheduled}


def calendar(
    session: Session, project: Project, year: int, month: int, *,
    hidden_tags: set[str] | None = None, items: list[ProjectItem] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """{"YYYY-MM-DD": [item dicts]} for every live item whose due_date falls
    in this month, keyed by ISO date string so a template can look a day up
    directly. A milestone with a due date in the month is included the same
    way -- there is no separate milestone list, a milestone IS an item with
    `milestone=True` (see item_to_dict). A milestone with no due_date but a
    start_date in the month is keyed by THAT date instead of dropped
    entirely -- an ordinary item with only a start_date has no fixed day
    worth marking on a calendar, but a milestone's start_date IS the date it
    marks (see gantt_rows()'s own "one date is still a real deadline" rule).

    `items`: see board()'s own doc for why a caller may hand in a pre-fetched
    _all_items() result instead of letting this query one itself."""
    all_items = items if items is not None else _all_items(session, project.id)
    live = [i for i in all_items if i.note is not None and not i.note.archived]
    visible = _visible(live, hidden_tags)

    out: dict[str, list[dict[str, Any]]] = {}
    for item in visible:
        key_date = item.due_date
        if key_date is None and item.milestone:
            key_date = item.start_date
        if key_date is None or key_date.year != year or key_date.month != month:
            continue
        out.setdefault(key_date.isoformat(), []).append(item_to_dict(item))
    return out


# ------------------------------------------------------------------ home/digest


def due_soon(
    session: Session, *, days: int = 7, hidden_tags: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Every live item, across every non-archived project, due within
    `days` (inclusive) and not yet done."""
    today = local_today()
    horizon = today + timedelta(days=days)
    # join() only adds the WHERE condition on Note.archived -- it does not
    # populate `item.note` itself, so item_to_dict()'s own `note = item.note`
    # would still lazy-load one Note per item without this selectinload (the
    # homepage's own "due this week" card, polled every 60s -- see
    # ui.py::ui_home_projects_card).
    items = session.scalars(
        select(ProjectItem).join(ProjectItem.note).options(selectinload(ProjectItem.note)).where(
            Note.archived.is_(False),
            ProjectItem.due_date.isnot(None),
            ProjectItem.due_date >= today,
            ProjectItem.due_date <= horizon,
            ProjectItem.done_at.is_(None),
        )
    ).all()
    visible = _visible(list(items), hidden_tags)
    return [item_to_dict(i) for i in visible]


def overdue(session: Session, *, hidden_tags: set[str] | None = None) -> list[dict[str, Any]]:
    today = local_today()
    items = session.scalars(
        select(ProjectItem).join(ProjectItem.note).options(selectinload(ProjectItem.note)).where(
            Note.archived.is_(False),
            ProjectItem.due_date.isnot(None),
            ProjectItem.due_date < today,
            ProjectItem.done_at.is_(None),
        )
    ).all()
    visible = _visible(list(items), hidden_tags)
    return [item_to_dict(i) for i in visible]


# The kv flag gating the daily digest -- default False, so a fresh install
# (or one that has never opened Settings for it) sends nothing new. Mirrors
# notify_enabled's own "off until asked for" default in services/notify.py.
DIGEST_KV_FLAG = "projects_digest_enabled"
DIGEST_HOUR_LOCAL = 8


def projects_digest_tick(session: Session, *, now: datetime | None = None) -> bool:
    """Runs alongside notes_svc's own housekeeping_tick, once an hour (see
    that function's docstring for why this rides the same daemon thread
    rather than getting its own). Sends at most one Notification a day: it
    checks for one already sent today (by title prefix, in
    Note-adjacent style to how due_reminders_tick avoids resending) before
    calling notify() again.

    Gated on DIGEST_KV_FLAG (default off) -- see kv_setting -- so an install
    that has never turned this on gets no surprise 8am push.
    """
    from zoneinfo import ZoneInfo

    from app.config import settings
    from app.models import KVSetting, Notification

    enabled_row = session.get(KVSetting, DIGEST_KV_FLAG)
    if not (enabled_row and enabled_row.value):
        return False

    reference = ensure_utc(now) if now is not None else utcnow()
    try:
        local_now = reference.astimezone(ZoneInfo(settings.tz))
    except Exception:  # noqa: BLE001 -- a bad TZ string must degrade, not break the tick
        local_now = reference
    if local_now.hour != DIGEST_HOUR_LOCAL:
        return False

    today_str = local_now.date().isoformat()
    title = f"Projects digest {today_str}"
    already = session.scalar(
        select(Notification).where(Notification.title == title)
    )
    if already is not None:
        return False

    due = due_soon(session, days=DUE_SOON_DAYS)
    late = overdue(session)
    if not due and not late:
        return False

    body = f"{len(late)} overdue, {len(due)} due soon"
    notify(session, title=title, body=body)
    return True


# ------------------------------------------------------------------ dependencies


def dependencies_of(session: Session, item: ProjectItem) -> dict[str, list[ItemDependency]]:
    """{"blocked_by": [...], "blocks": [...]} -- every edge touching `item`
    on either side, so a card's own dependency panel needs one call rather
    than two."""
    blocked_by = list(session.scalars(
        select(ItemDependency).where(ItemDependency.to_item_id == item.id)
    ).all())
    blocks = list(session.scalars(
        select(ItemDependency).where(ItemDependency.from_item_id == item.id)
    ).all())
    return {"blocked_by": blocked_by, "blocks": blocks}


def _has_path(session: Session, start_id: int, target_id: int) -> bool:
    """DFS over existing FS edges: is there already a chain from `start_id`
    to `target_id`? Used by add_dependency() to refuse a new edge that would
    close a cycle -- the new edge itself is not in the table yet when this
    runs, so finding a path back to it here means adding it would create one."""
    seen: set[int] = set()
    stack = [start_id]
    while stack:
        current = stack.pop()
        if current == target_id:
            return True
        if current in seen:
            continue
        seen.add(current)
        next_ids = session.scalars(
            select(ItemDependency.to_item_id).where(ItemDependency.from_item_id == current)
        ).all()
        stack.extend(next_ids)
    return False


def add_dependency(
    session: Session, from_item: ProjectItem, to_item: ProjectItem, type: str = "FS",
) -> ItemDependency:
    if from_item.id == to_item.id:
        raise ValueError("an item can't depend on itself")
    existing = session.scalar(
        select(ItemDependency).where(
            ItemDependency.from_item_id == from_item.id, ItemDependency.to_item_id == to_item.id,
        )
    )
    if existing is not None:
        raise ValueError("that dependency already exists")
    # A cycle exists the moment `to_item` can already reach back to
    # `from_item` -- adding from_item -> to_item on top of that closes the
    # loop.
    if _has_path(session, to_item.id, from_item.id):
        raise ValueError("would create a cycle")
    dep = ItemDependency(from_item_id=from_item.id, to_item_id=to_item.id, type=type or "FS")
    session.add(dep)
    session.flush()
    return dep


def remove_dependency(session: Session, from_item: ProjectItem, to_item: ProjectItem) -> bool:
    dep = session.scalar(
        select(ItemDependency).where(
            ItemDependency.from_item_id == from_item.id, ItemDependency.to_item_id == to_item.id,
        )
    )
    if dep is None:
        return False
    session.delete(dep)
    session.flush()
    return True
