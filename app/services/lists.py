"""Lists: many named shopping/todo lists, each a flat set of rows a person
(or an agent) checks off.

Two kinds share one set of tables (see models.py): SHOPPING boards group
their unchecked items by category (dairy/frozen/produce/... -- see
`app/services/list_categories.py`), never have sections, and never nest.
TODO boards have headed sub-lists (`ListSection`) and ONE level of nested
child items, never a category.

**Positioning.** Same gap-integer scheme as notes_svc.reorder_note /
projects_svc's own bucket-and-item positions (`REORDER_GAP` apart, halved on
collision) for the UNCHECKED band, but a checked item under `completed_action
== "move_bottom"` is parked in a second, much higher band
(`_CHECKED_BAND` and up) rather than simply appended to the same band with a
bigger number -- that is what makes "goes to the end of the unchecked part"
true for `add_item()` without it having to know where every currently-checked
item happens to sit: a fresh unchecked item's position is always computed
from the unchecked band alone, and a checked-and-parked item is always
numerically past every unchecked one, so a plain `ORDER BY position` sorts
unchecked-then-checked for free (`board_view()` below never needs a second
sort key). `strike_in_place` never touches position at all -- a checked item
in that mode stays exactly where its own category/section would rather
its own has it, sorted alongside its unchecked siblings.

**Scope**, for both "where is the bottom" and "who are my siblings" (see
`toggle_check()`/`move_item()`): a todo top-level item's siblings are the
other items in the same section (section=None counts as one scope); a todo
child's siblings are its own parent's other children; a shopping item's
siblings are the whole board (shopping has no sections).
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    ListBoard,
    ListCategoryOverride,
    ListItem,
    ListSection,
    ListVocabTerm,
    utcnow,
)
from app.services import list_categories
from app.services import notes as notes_svc

KINDS = ("shopping", "todo")
COMPLETED_ACTIONS = ("move_bottom", "strike_in_place", "remove")

REORDER_GAP = notes_svc.REORDER_GAP

# The floor of the "checked, parked at the bottom" band -- comfortably above
# anything an unchecked board could ever reach through ordinary REORDER_GAP
# growth (it would take millions of checks/unchecks in one scope to get
# there), so `ORDER BY position` alone separates the two bands without a
# second sort key anywhere board_view() or the UI reads position back.
_CHECKED_BAND = 1_000_000_000

_UNSET = object()


def _name_norm(name: str) -> str:
    """Stripped, lowercased, internal whitespace collapsed to one space --
    the shape every vocab/override lookup keys on, so "  Milk  " and "milk"
    and "milk\t" are all the same entry."""
    return " ".join((name or "").strip().lower().split())


# ------------------------------------------------------------------- boards


def list_boards(
    session: Session, *, kind: str | None = None, archived: bool = False, trashed: bool = False,
) -> list[ListBoard]:
    """`trashed=True` answers the Trash view alone, ignoring `archived`
    entirely -- same "one state wins, the other flag is moot" shape
    `notes_svc.list_notes` follows for `archived`/`shelved`. Every other call
    (the default `trashed=False`) excludes trashed boards regardless of
    `archived`, so the live grid, the Archived view, search, the palette, the
    homepage card and `GET /api/v1/lists` all stop surfacing a board the
    moment it's trashed without each having to remember to ask."""
    stmt = select(ListBoard)
    if trashed:
        stmt = stmt.where(ListBoard.trashed_at.is_not(None))
    else:
        stmt = stmt.where(ListBoard.trashed_at.is_(None))
        stmt = stmt.where(ListBoard.archived_at.is_not(None) if archived else ListBoard.archived_at.is_(None))
    if kind is not None:
        stmt = stmt.where(ListBoard.kind == kind)
    return list(session.scalars(stmt.order_by(ListBoard.position, ListBoard.id)).all())


def count_trashed(session: Session) -> int:
    return session.scalar(
        select(func.count()).select_from(ListBoard).where(ListBoard.trashed_at.is_not(None))
    ) or 0


def create_board(session: Session, *, name: str, kind: str = "todo") -> ListBoard:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    board = ListBoard(
        name=(name or "").strip() or "Untitled list", kind=kind,
        position=_next_board_position(session),
    )
    session.add(board)
    session.flush()
    return board


def _next_board_position(session: Session) -> int:
    top = session.scalar(select(ListBoard.position).order_by(ListBoard.position.desc()).limit(1))
    return (top or 0) + REORDER_GAP


def get_board(session: Session, board_id: int) -> ListBoard | None:
    return session.get(ListBoard, board_id)


def rename_board(session: Session, board: ListBoard, name: str) -> ListBoard:
    board.name = (name or "").strip() or board.name
    board.updated_at = utcnow()
    session.flush()
    return board


def update_settings(
    session: Session, board: ListBoard, *,
    kind: str | None = None, completed_action: str | None = None, color: Any = _UNSET,
) -> ListBoard:
    """Only the settings popover's own three fields -- see models.py's own
    ListBoard docstring for why nothing else lives here. `color` defaults to
    a sentinel (not None) so "clear the colour" (an explicit `color=None`)
    and "didn't mention colour" (the default) are different calls."""
    if kind is not None:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        switched_to_shopping = kind == "shopping" and board.kind != "shopping"
        board.kind = kind
        if switched_to_shopping:
            # Items added on a todo board carry no category; without this they
            # would all land in "General" on the shopping view.
            for item in session.scalars(select(ListItem).where(ListItem.board_id == board.id)).all():
                if not item.category:
                    item.category = infer_category(session, item.name)
    if completed_action is not None:
        if completed_action not in COMPLETED_ACTIONS:
            raise ValueError(f"completed_action must be one of {COMPLETED_ACTIONS}")
        board.completed_action = completed_action
    if color is not _UNSET:
        board.color = notes_svc.clean_color(color)
    board.updated_at = utcnow()
    session.flush()
    return board


def archive_board(session: Session, board: ListBoard) -> ListBoard:
    board.archived_at = utcnow()
    board.trashed_at = None  # never archived AND trashed (same rule trash_board enforces)
    # rename_board/update_settings both bump this; archiving/restoring hadn't
    # (audit finding c-P3), the one inconsistency an agent keying "did this
    # board change" off updated_at instead of archived_at would trip over.
    board.updated_at = utcnow()
    session.flush()
    return board


def restore_board(session: Session, board: ListBoard) -> ListBoard:
    board.archived_at = None
    board.updated_at = utcnow()
    session.flush()
    return board


def trash_board(session: Session, board: ListBoard) -> ListBoard:
    """The UI's own "Delete" (list_settings_popover.html) -- soft, same shape
    as notes_svc.archive_note: the board leaves every view immediately and is
    gone for good after Settings -> Trash's own retention (see
    purge_expired_trashed_boards below), but for that window it's an Undo
    toast away from back. Clears `archived_at` on the way in, the same "a row
    is in exactly one of the states at a time" rule archive_note() enforces
    for Note.shelved -- a board already in the Archive that gets trashed
    isn't archived-and-trashed, it's just trashed."""
    board.trashed_at = utcnow()
    board.archived_at = None
    board.updated_at = utcnow()
    session.flush()
    return board


def restore_from_trash(session: Session, board: ListBoard) -> ListBoard:
    board.trashed_at = None
    board.updated_at = utcnow()
    session.flush()
    return board


def delete_board(session: Session, board: ListBoard) -> None:
    """Sections and items cascade off `board` at the DB level (see models.py's
    ondelete="CASCADE" + db.py's `PRAGMA foreign_keys=ON`). The real, hard
    delete: only reachable from the Trash view's own "Delete forever" and
    from purge_expired_trashed_boards below -- see trash_board() for what the
    settings popover's "Delete" button actually does now, the same split
    notes_svc.delete_note's own docstring draws against archive_note()."""
    session.delete(board)
    session.flush()


def purge_expired_trashed_boards(session: Session, *, days: int | None = None) -> int:
    """Hard-delete anything trashed more than `days` ago -- the Lists half of
    the same "opportunistic, on the way into the page, plus the hourly
    housekeeping backstop" sweep notes_svc.purge_expired_archives runs for
    Trash. `days=None` reads Settings -> Trash's own live retention
    (notes_svc.retention_days) rather than a second, disconnected constant --
    "how many days a deleted note or file is kept" is meant to be the one
    knob that governs everything this app calls Trash, lists included."""
    if days is None:
        days = notes_svc.retention_days(session)
    cutoff = utcnow() - timedelta(days=days)
    expired = session.scalars(
        select(ListBoard).where(ListBoard.trashed_at.is_not(None), ListBoard.trashed_at < cutoff)
    ).all()
    for board in expired:
        session.delete(board)
    if expired:
        session.flush()
    return len(expired)


def reorder_boards(session: Session, ordered_ids: list[int]) -> None:
    """Renumbers every id in `ordered_ids`, in that order, to fresh
    REORDER_GAP spacing -- a whole-list reorder (drag the tile grid), not a
    single-item insertion, so there is no "before/after" to compute: the
    caller already knows the order it wants."""
    boards = {b.id: b for b in session.scalars(
        select(ListBoard).where(ListBoard.id.in_(ordered_ids))
    ).all()}
    for i, board_id in enumerate(ordered_ids):
        board = boards.get(board_id)
        if board is not None:
            board.position = (i + 1) * REORDER_GAP
    session.flush()


# ----------------------------------------------------------------- sections


def list_sections(session: Session, board: ListBoard) -> list[ListSection]:
    return list(session.scalars(
        select(ListSection).where(ListSection.board_id == board.id).order_by(ListSection.position)
    ).all())


def create_section(session: Session, board: ListBoard, *, name: str) -> ListSection:
    if board.kind != "todo":
        raise ValueError("only a todo board has sections")
    top = session.scalar(
        select(ListSection.position).where(ListSection.board_id == board.id)
        .order_by(ListSection.position.desc()).limit(1)
    )
    section = ListSection(
        board_id=board.id, name=(name or "").strip() or "Untitled section",
        position=(top or 0) + REORDER_GAP,
    )
    session.add(section)
    _touch_board(session, board.id)
    session.flush()
    return section


def _touch_board(session: Session, board_id: int) -> None:
    """Sections carry no updated_at of their own; the board's is what the
    Lists pulse fingerprint and `?since=` polling see."""
    board = session.get(ListBoard, board_id)
    if board is not None:
        board.updated_at = utcnow()


def rename_section(session: Session, section: ListSection, name: str) -> ListSection:
    section.name = (name or "").strip() or section.name
    _touch_board(session, section.board_id)
    session.flush()
    return section


def reorder_sections(session: Session, board: ListBoard, ordered_ids: list[int]) -> None:
    sections = {s.id: s for s in session.scalars(
        select(ListSection).where(ListSection.board_id == board.id, ListSection.id.in_(ordered_ids))
    ).all()}
    for i, section_id in enumerate(ordered_ids):
        section = sections.get(section_id)
        if section is not None:
            section.position = (i + 1) * REORDER_GAP
    session.flush()


def delete_section(session: Session, section: ListSection, *, move_items_to: int | None = None) -> None:
    """`move_items_to=None` means every item on this section becomes
    sectionless (still on the same board, just no heading) -- never orphaned
    onto a DIFFERENT board's section, which is why a bad id here is refused
    rather than silently ignored."""
    target: ListSection | None = None
    if move_items_to is not None:
        target = session.get(ListSection, move_items_to)
        if target is None or target.board_id != section.board_id:
            raise ValueError("move_items_to must be a section on the same board")
    items = list(session.scalars(select(ListItem).where(ListItem.section_id == section.id)).all())
    for item in items:
        item.section_id = target.id if target is not None else None
        item.updated_at = utcnow()
    _touch_board(session, section.board_id)
    session.flush()
    session.delete(section)
    session.flush()


# --------------------------------------------------------------------- vocab


def _bump_vocab(session: Session, kind: str, name: str) -> None:
    name = (name or "").strip()
    if not name:
        return
    name_norm = _name_norm(name)
    row = session.scalar(
        select(ListVocabTerm).where(ListVocabTerm.kind == kind, ListVocabTerm.name_norm == name_norm)
    )
    if row is None:
        # autoflush is off (see db.py) -- a term added earlier in this same
        # transaction is still only in session.new, same reason
        # api_keys.py::_set_kv checks it before deciding to INSERT.
        row = next(
            (o for o in session.new if isinstance(o, ListVocabTerm) and o.kind == kind and o.name_norm == name_norm),
            None,
        )
    if row is None:
        session.add(ListVocabTerm(kind=kind, name=name, name_norm=name_norm, use_count=1, last_used_at=utcnow()))
    else:
        row.use_count += 1
        row.last_used_at = utcnow()
        row.name = name
    session.flush()


def suggest(session: Session, kind: str, prefix: str, limit: int = 8) -> list[str]:
    prefix_norm = _name_norm(prefix)
    stmt = select(ListVocabTerm).where(ListVocabTerm.kind == kind)
    if prefix_norm:
        escaped = prefix_norm.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(ListVocabTerm.name_norm.like(f"{escaped}%", escape="\\"))
    stmt = stmt.order_by(ListVocabTerm.use_count.desc(), ListVocabTerm.last_used_at.desc())
    if limit:
        stmt = stmt.limit(limit)
    return [row.name for row in session.scalars(stmt).all()]


# ---------------------------------------------------------------- categories


def infer_category(session: Session, name: str) -> str:
    """Override first (the owner's own last word on this exact name), then the
    built-in keyword table, else General -- see
    `app/services/list_categories.py`'s own docstring for the matching
    rule."""
    name_norm = _name_norm(name)
    override = session.scalar(
        select(ListCategoryOverride).where(ListCategoryOverride.name_norm == name_norm)
    )
    if override is not None:
        return override.category
    return list_categories.categorize_by_keywords(name_norm) or list_categories.DEFAULT_CATEGORY


def set_category(session: Session, item: ListItem, category: str) -> ListItem:
    """Renaming an item's category is also teaching the system: every FUTURE
    item with this same name (on any board) infers straight to `category`
    from now on, via the override row this writes/updates."""
    category = (category or "").strip() or list_categories.DEFAULT_CATEGORY
    item.category = category
    item.updated_at = utcnow()

    name_norm = _name_norm(item.name)
    override = session.scalar(
        select(ListCategoryOverride).where(ListCategoryOverride.name_norm == name_norm)
    )
    if override is None:
        override = next(
            (o for o in session.new if isinstance(o, ListCategoryOverride) and o.name_norm == name_norm),
            None,
        )
    if override is None:
        session.add(ListCategoryOverride(name_norm=name_norm, category=category, updated_at=utcnow()))
    else:
        override.category = category
        override.updated_at = utcnow()
    session.flush()
    return item


# ------------------------------------------------------------------- items


def _scope_filters(session: Session, item: ListItem) -> dict[str, Any]:
    """Same "where are this item's siblings" question `toggle_check()` and
    `move_item()` both ask -- see this module's own docstring for the three
    scope shapes."""
    if item.parent_id is not None:
        return {"board_id": item.board_id, "parent_id": item.parent_id}
    board = session.get(ListBoard, item.board_id)
    if board is not None and board.kind == "shopping":
        return {"board_id": item.board_id, "parent_id": None}
    return {"board_id": item.board_id, "section_id": item.section_id, "parent_id": None}


def _siblings(session: Session, filters: dict[str, Any], *, exclude_id: int | None = None) -> list[ListItem]:
    stmt = select(ListItem)
    for attr, value in filters.items():
        column = getattr(ListItem, attr)
        stmt = stmt.where(column.is_(None) if value is None else column == value)
    if exclude_id is not None:
        stmt = stmt.where(ListItem.id != exclude_id)
    return list(session.scalars(stmt).all())


def _next_unchecked_position(session: Session, filters: dict[str, Any], *, exclude_id: int | None = None) -> int:
    siblings = [
        s for s in _siblings(session, filters, exclude_id=exclude_id) if s.position < _CHECKED_BAND
    ]
    top = max((s.position for s in siblings), default=0)
    return top + REORDER_GAP


def _bottom_of_checked_band(session: Session, filters: dict[str, Any], *, exclude_id: int) -> int:
    siblings = [
        s for s in _siblings(session, filters, exclude_id=exclude_id) if s.position >= _CHECKED_BAND
    ]
    top = max((s.position for s in siblings), default=_CHECKED_BAND)
    return top + REORDER_GAP


def add_item(
    session: Session, board: ListBoard, *,
    name: str, section_id: int | None = None, parent_id: int | None = None,
    after_id: int | None = None,
) -> ListItem:
    """`after_id` ("Enter on an item makes a new one right below it") lands the
    new item directly after that one: same parent, else same section, same
    shopping category. An explicit `parent_id` wins over the one `after_id`
    implies (Tab on a fresh row = child of the row above it). It only ever
    positions -- via move_item's own collision handling, never a second
    position scheme -- so a bad/foreign/checked `after_id` degrades to the
    plain append-at-the-end add."""
    name = (name or "").strip()
    if not name:
        raise ValueError("name is required")

    after: ListItem | None = None
    if after_id is not None:
        after = session.get(ListItem, after_id)
        if after is not None and after.board_id != board.id:
            after = None
    if after is not None and parent_id is None:
        if after.parent_id is not None:
            parent_id = after.parent_id
        elif board.kind == "todo":
            section_id = after.section_id

    parent: ListItem | None = None
    if parent_id is not None:
        if board.kind == "shopping":
            raise ValueError("a shopping board has no sub-items")
        parent = session.get(ListItem, parent_id)
        if parent is None or parent.board_id != board.id:
            raise ValueError("parent must be an item on this board")
        if parent.parent_id is not None:
            raise ValueError("only one level of nesting is allowed")
        section_id = parent.section_id  # a child always inherits its parent's section

    if section_id is not None:
        if board.kind == "shopping":
            raise ValueError("a shopping board has no sections")
        section = session.get(ListSection, section_id)
        if section is None or section.board_id != board.id:
            raise ValueError("section must be on this board")

    item = ListItem(
        board_id=board.id, section_id=section_id, parent_id=parent.id if parent else None,
        name=name, position=0,
    )
    if board.kind == "shopping":
        # Right below an item of this category means IN this category (set
        # directly: it is placement, not a re-categorisation, so no learned
        # override is written -- see set_category for that).
        item.category = after.category if after is not None and after.category else infer_category(session, name)
    session.add(item)
    session.flush()  # needs an id before it can exclude itself from its own sibling query

    filters = _scope_filters(session, item)
    item.position = _next_unchecked_position(session, filters, exclude_id=item.id)
    session.flush()

    if after is not None and after.parent_id == item.parent_id and after.position < _CHECKED_BAND:
        later = [
            s.position for s in _siblings(session, filters, exclude_id=item.id)
            if _CHECKED_BAND > s.position > after.position
        ]
        if later:
            # Naming the next sibling's own position makes move_item renumber
            # that band and slot this item in right before it.
            move_item(session, item, position=min(later))

    _bump_vocab(session, board.kind, name)
    return item


def rename_item(session: Session, item: ListItem, name: str) -> ListItem:
    """Keeps whatever category the item already has (never re-infers on
    rename -- a rename is not a re-categorisation, see `set_category` for
    that) but still teaches the vocabulary the new name."""
    name = (name or "").strip()
    if not name:
        raise ValueError("name is required")
    board = session.get(ListBoard, item.board_id)
    item.name = name
    item.updated_at = utcnow()
    session.flush()
    if board is not None:
        _bump_vocab(session, board.kind, name)
    return item


def toggle_check(session: Session, item: ListItem, checked: bool) -> ListItem | None:
    board = session.get(ListBoard, item.board_id)
    action = board.completed_action if board is not None else "move_bottom"

    if bool(item.checked) == checked:
        return item  # already in that state: re-parking would clobber position_before_check

    if not checked:
        item.checked = False
        if item.position_before_check is not None:
            target = item.position_before_check
            filters = _scope_filters(session, item)
            for sib in _siblings(session, filters, exclude_id=item.id):
                if sib.position < _CHECKED_BAND and sib.position >= target:
                    sib.position += 1
            item.position = target
            item.position_before_check = None
        item.updated_at = utcnow()
        session.flush()
        return item

    if action == "remove":
        _promote_children(session, item)
        session.delete(item)
        session.flush()
        return None

    if action == "strike_in_place":
        item.checked = True
        item.updated_at = utcnow()
        session.flush()
        return item

    # move_bottom
    filters = _scope_filters(session, item)
    item.position_before_check = item.position
    item.checked = True
    item.position = _bottom_of_checked_band(session, filters, exclude_id=item.id)
    item.updated_at = utcnow()
    session.flush()
    return item


def move_item(
    session: Session, item: ListItem, *,
    position: int, section_id: Any = _UNSET, parent_id: Any = _UNSET,
) -> ListItem:
    board = session.get(ListBoard, item.board_id)

    if parent_id is not _UNSET:
        if parent_id is None:
            item.parent_id = None
        else:
            if board is not None and board.kind == "shopping":
                raise ValueError("a shopping board has no sub-items")
            parent = session.get(ListItem, parent_id)
            if parent is None or parent.board_id != item.board_id:
                raise ValueError("parent must be an item on this board")
            if parent.id == item.id:
                raise ValueError("an item can't be its own parent")
            if parent.parent_id is not None:
                raise ValueError("only one level of nesting is allowed")
            if _siblings(session, {"board_id": item.board_id, "parent_id": item.id}):
                raise ValueError("an item with sub-items can't become a sub-item")
            item.parent_id = parent.id
            item.section_id = parent.section_id  # a child always inherits its parent's section

    if section_id is not _UNSET and (parent_id is _UNSET or parent_id is None):
        if section_id is not None:
            if board is not None and board.kind == "shopping":
                raise ValueError("a shopping board has no sections")
            section = session.get(ListSection, section_id)
            if section is None or section.board_id != item.board_id:
                raise ValueError("section must be on this board")
        item.section_id = section_id

    session.flush()

    # Collision handling: renumber the WHOLE band `position` lands in (never
    # mix checked-band and unchecked-band siblings into one renumbering pass
    # -- that would collapse the very separation toggle_check()'s "move to
    # the bottom" relies on to sort for free, see this module's own
    # docstring).
    filters = _scope_filters(session, item)
    band_floor = _CHECKED_BAND if position >= _CHECKED_BAND else 0
    siblings = [
        s for s in _siblings(session, filters, exclude_id=item.id)
        if (s.position >= _CHECKED_BAND) == (band_floor == _CHECKED_BAND)
    ]
    if any(s.position == position for s in siblings):
        ordered = sorted(siblings, key=lambda s: s.position)
        idx = next((i for i, s in enumerate(ordered) if position <= s.position), len(ordered))
        ordered.insert(idx, item)
        for i, sib in enumerate(ordered):
            sib.position = band_floor + (i + 1) * REORDER_GAP
    else:
        item.position = position

    item.updated_at = utcnow()
    session.flush()
    return item


def _promote_children(session: Session, item: ListItem) -> None:
    """Before deleting a parent, lift its sub-items to top level (same
    section, in the parent's slot) instead of letting ondelete=CASCADE take
    them with it."""
    children = sorted(
        _siblings(session, {"board_id": item.board_id, "parent_id": item.id}),
        key=lambda c: c.position,
    )
    if not children:
        return
    for child in children:
        child.parent_id = None
        child.section_id = item.section_id
        child.updated_at = utcnow()
    session.flush()
    filters = _scope_filters(session, children[0])
    child_ids = {c.id for c in children}
    for checked in (False, True):
        group = [c for c in children if bool(c.checked) == checked]
        if not group:
            continue
        floor = _CHECKED_BAND if checked else 0
        others = sorted(
            (s for s in _siblings(session, filters)
             if s.id != item.id and s.id not in child_ids and (s.position >= _CHECKED_BAND) == checked),
            key=lambda s: s.position,
        )
        idx = len(others)
        if bool(item.checked) == checked:
            idx = next((i for i, s in enumerate(others) if s.position >= item.position), len(others))
        others[idx:idx] = group
        for i, s in enumerate(others):
            s.position = floor + (i + 1) * REORDER_GAP
    session.flush()


def delete_item(session: Session, item: ListItem) -> None:
    _promote_children(session, item)
    session.delete(item)
    session.flush()


# ----------------------------------------------------------------- read views


def counts(session: Session, board: ListBoard) -> tuple[int, int]:
    items = list(session.scalars(select(ListItem).where(ListItem.board_id == board.id)).all())
    total = len(items)
    open_count = sum(1 for i in items if not i.checked)
    return open_count, total


def _all_items(session: Session, board: ListBoard) -> list[ListItem]:
    return list(session.scalars(select(ListItem).where(ListItem.board_id == board.id)).all())


def _shopping_view(board: ListBoard, items: list[ListItem]) -> dict[str, Any]:
    move_bottom = board.completed_action == "move_bottom"
    groups_map: dict[str, list[ListItem]] = {}
    checked_bottom: list[ListItem] = []
    for item in sorted(items, key=lambda i: i.position):
        if item.checked and move_bottom:
            checked_bottom.append(item)
            continue
        category = item.category or list_categories.DEFAULT_CATEGORY
        groups_map.setdefault(category, []).append(item)

    ordered = [c for c in list_categories.CATEGORIES if c in groups_map]
    extra = sorted(c for c in groups_map if c not in list_categories.CATEGORIES)
    groups = [{"category": c, "items": groups_map[c]} for c in [*ordered, *extra]]
    return {"groups": groups, "checked": sorted(checked_bottom, key=lambda i: i.position)}


def _todo_view(session: Session, board: ListBoard, items: list[ListItem]) -> dict[str, Any]:
    sections = list_sections(session, board)
    top_level = sorted((i for i in items if i.parent_id is None), key=lambda i: i.position)
    children_by_parent: dict[int, list[ListItem]] = {}
    for i in items:
        if i.parent_id is not None:
            children_by_parent.setdefault(i.parent_id, []).append(i)
    for kids in children_by_parent.values():
        kids.sort(key=lambda i: i.position)

    def _rows_for(section_id: int | None) -> list[dict[str, Any]]:
        return [
            {"item": i, "children": children_by_parent.get(i.id, [])}
            for i in top_level if i.section_id == section_id
        ]

    result = [{"section": None, "items": _rows_for(None)}]
    for section in sections:
        result.append({"section": section, "items": _rows_for(section.id)})
    return {"sections": result}


def board_view(session: Session, board: ListBoard) -> dict[str, Any]:
    items = _all_items(session, board)
    if board.kind == "shopping":
        return _shopping_view(board, items)
    return _todo_view(session, board, items)
