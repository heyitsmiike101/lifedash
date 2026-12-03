"""Lists read + write tools -- each calls the same `app/services/lists.py`
function the matching handler in `app/routers/api_lists.py` calls, same
"tools call services, not routes" line every other `tools_*.py` module here
holds (see `tools_projects.py`'s own docstring).

A `ValueError` out of a lists_svc call is a 422 (a bad kind/completed_action,
one-level-nesting refused, a section on a shopping board, a section from
another board) -- there is no 409 case here the way `add_dependency` has one
for projects.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.db import session_scope
from app.mcp.auth import check_access
from app.mcp.exceptions import NotFoundError, ValidationToolError
from app.models import ListBoard, ListItem, ListSection
from app.services import lists as lists_svc
from app.util import ensure_utc


def _all_items(session, board: ListBoard) -> list[ListItem]:
    return list(session.scalars(
        select(ListItem).where(ListItem.board_id == board.id).order_by(ListItem.position)
    ).all())


def _board_dict(session, board: ListBoard) -> dict[str, Any]:
    open_count, total_count = lists_svc.counts(session, board)
    return {
        "id": board.id, "name": board.name, "kind": board.kind,
        "completed_action": board.completed_action, "color": board.color,
        "position": board.position, "archived_at": ensure_utc(board.archived_at).isoformat() if board.archived_at else None,
        "trashed_at": ensure_utc(board.trashed_at).isoformat() if board.trashed_at else None,
        "created_at": ensure_utc(board.created_at).isoformat(),
        "updated_at": ensure_utc(board.updated_at).isoformat(),
        "open_count": open_count, "total_count": total_count,
    }


def _section_dict(section: ListSection) -> dict[str, Any]:
    return {
        "id": section.id, "board_id": section.board_id,
        "name": section.name, "position": section.position,
    }


def _item_dict(item: ListItem) -> dict[str, Any]:
    return {
        "id": item.id, "board_id": item.board_id, "section_id": item.section_id,
        "parent_id": item.parent_id, "name": item.name, "checked": item.checked,
        "position": item.position, "category": item.category,
        "created_at": ensure_utc(item.created_at).isoformat(),
        "updated_at": ensure_utc(item.updated_at).isoformat(),
    }


def register(mcp) -> None:
    @mcp.tool()
    def lifedash_lists_list(
        kind: str | None = None, archived: bool = False, trashed: bool = False,
    ) -> list[dict]:
        """Every list -- active by default, `archived=True` for the archived
        ones instead, `trashed=True` for Trash (wins over `archived` if both
        are passed). `kind` filters to "shopping" or "todo"."""
        with session_scope() as session:
            check_access(session, resource="lists", access="r")
            return [
                _board_dict(session, b)
                for b in lists_svc.list_boards(session, kind=kind, archived=archived, trashed=trashed)
            ]

    @mcp.tool()
    def lifedash_lists_get(list_id: int) -> dict:
        """One board plus its sections and its flat item list (each item
        carrying section_id/parent_id/category/checked/position) -- enough
        to reconstruct the whole board in one call."""
        with session_scope() as session:
            check_access(session, resource="lists", access="r")
            board = session.get(ListBoard, list_id)
            if board is None:
                raise NotFoundError("list not found")
            sections = lists_svc.list_sections(session, board)
            items = _all_items(session, board)
            return {
                **_board_dict(session, board),
                "sections": [_section_dict(s) for s in sections],
                "items": [_item_dict(i) for i in items],
            }

    @mcp.tool()
    def lifedash_list_items_list(list_id: int, checked: bool | None = None) -> list[dict]:
        """A board's items, flat, in position order. `checked` filters to
        only-checked or only-unchecked when passed."""
        with session_scope() as session:
            check_access(session, resource="lists", access="r")
            board = session.get(ListBoard, list_id)
            if board is None:
                raise NotFoundError("list not found")
            items = _all_items(session, board)
            if checked is not None:
                items = [i for i in items if i.checked == checked]
            return [_item_dict(i) for i in items]

    @mcp.tool()
    def lifedash_list_sections_list(list_id: int) -> list[dict]:
        """A todo board's headed sections, in position order."""
        with session_scope() as session:
            check_access(session, resource="lists", access="r")
            board = session.get(ListBoard, list_id)
            if board is None:
                raise NotFoundError("list not found")
            return [_section_dict(s) for s in lists_svc.list_sections(session, board)]

    @mcp.tool()
    def lifedash_list_items_get(item_id: int) -> dict:
        """One list item."""
        with session_scope() as session:
            check_access(session, resource="lists", access="r")
            item = session.get(ListItem, item_id)
            if item is None:
                raise NotFoundError("list item not found")
            return _item_dict(item)

    @mcp.tool()
    def lifedash_lists_vocab(kind: str, q: str = "", limit: int = 8) -> list[str]:
        """Autocomplete names previously added to this KIND's add box
        (shopping and todo never suggest each other), ranked by how often
        and how recently each was typed."""
        with session_scope() as session:
            check_access(session, resource="lists", access="r")
            if kind not in lists_svc.KINDS:
                raise ValidationToolError(f"kind must be one of {lists_svc.KINDS}")
            return lists_svc.suggest(session, kind, q, limit=min(limit, 25))

    # ------------------------------------------------------------- write tools

    @mcp.tool()
    def lifedash_lists_create(name: str, kind: str = "todo") -> dict:
        """Creates a list -- "shopping" or "todo" (default)."""
        with session_scope() as session:
            check_access(session, resource="lists", access="w")
            try:
                board = lists_svc.create_board(session, name=name, kind=kind)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            session.refresh(board)
            return _board_dict(session, board)

    @mcp.tool()
    def lifedash_lists_update(
        list_id: int,
        name: str | None = None,
        kind: str | None = None,
        completed_action: str | None = None,
        color: str | None = None,
        archived: bool | None = None,
        trashed: bool | None = None,
    ) -> dict:
        """Edits a board's own fields -- only the ones you pass change.
        `completed_action` is one of move_bottom, strike_in_place, remove.
        `color=""` clears the ring colour; omit it to leave colour alone.
        `trashed` is Trash (added later than `archived`, see
        ListBoard.trashed_at's own docstring in models.py) -- a board is
        never both, trashing one already archived clears `archived` too."""
        with session_scope() as session:
            check_access(session, resource="lists", access="w")
            board = session.get(ListBoard, list_id)
            if board is None:
                raise NotFoundError("list not found")
            if name is not None:
                lists_svc.rename_board(session, board, name)
            settings_kwargs: dict[str, Any] = {}
            if kind is not None:
                settings_kwargs["kind"] = kind
            if completed_action is not None:
                settings_kwargs["completed_action"] = completed_action
            if color is not None:
                settings_kwargs["color"] = color or None
            try:
                if settings_kwargs:
                    lists_svc.update_settings(session, board, **settings_kwargs)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            if archived is not None:
                if archived:
                    lists_svc.archive_board(session, board)
                else:
                    lists_svc.restore_board(session, board)
            if trashed is not None:
                if trashed:
                    lists_svc.trash_board(session, board)
                else:
                    lists_svc.restore_from_trash(session, board)
            session.commit()
            session.refresh(board)
            return _board_dict(session, board)

    @mcp.tool()
    def lifedash_lists_delete(list_id: int) -> dict:
        """Deletes a list permanently -- trash it instead
        (`lifedash_lists_update` with `trashed=true`) for something
        reversible."""
        with session_scope() as session:
            check_access(session, resource="lists", access="w")
            board = session.get(ListBoard, list_id)
            if board is None:
                raise NotFoundError("list not found")
            lists_svc.delete_board(session, board)
            session.commit()
            return {"deleted": True}

    @mcp.tool()
    def lifedash_list_sections_create(list_id: int, name: str) -> dict:
        """Adds a section to a TODO board (refused on a shopping board)."""
        with session_scope() as session:
            check_access(session, resource="lists", access="w")
            board = session.get(ListBoard, list_id)
            if board is None:
                raise NotFoundError("list not found")
            try:
                section = lists_svc.create_section(session, board, name=name)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            return _section_dict(section)

    @mcp.tool()
    def lifedash_list_sections_update(
        section_id: int, name: str | None = None, position: int | None = None,
    ) -> dict:
        """Renames and/or repositions a section."""
        with session_scope() as session:
            check_access(session, resource="lists", access="w")
            section = session.get(ListSection, section_id)
            if section is None:
                raise NotFoundError("list section not found")
            if name is not None:
                lists_svc.rename_section(session, section, name)
            if position is not None:
                section.position = position
                session.flush()
            session.commit()
            return _section_dict(section)

    @mcp.tool()
    def lifedash_list_sections_delete(section_id: int, move_to: int | None = None) -> dict:
        """Deletes a section. Every item on it becomes sectionless unless
        `move_to` names another section on the same board."""
        with session_scope() as session:
            check_access(session, resource="lists", access="w")
            section = session.get(ListSection, section_id)
            if section is None:
                raise NotFoundError("list section not found")
            try:
                lists_svc.delete_section(session, section, move_items_to=move_to)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            return {"deleted": True}

    @mcp.tool()
    def lifedash_list_items_create(
        list_id: int, name: str, section_id: int | None = None, parent_id: int | None = None,
    ) -> dict:
        """Adds an item. On a shopping board its category is inferred
        automatically (override, then keyword table, then General)."""
        with session_scope() as session:
            check_access(session, resource="lists", access="w")
            board = session.get(ListBoard, list_id)
            if board is None:
                raise NotFoundError("list not found")
            try:
                item = lists_svc.add_item(
                    session, board, name=name, section_id=section_id, parent_id=parent_id,
                )
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            session.refresh(item)
            return _item_dict(item)

    @mcp.tool()
    def lifedash_list_items_update(
        item_id: int, name: str | None = None, category: str | None = None, checked: bool | None = None,
    ) -> dict:
        """Renames, recategorises (writes a standing override for that
        name), and/or checks/unchecks an item. Checking one applies its
        board's own `completed_action` -- a `remove` board returns
        `{"deleted": true}` instead of the item."""
        with session_scope() as session:
            check_access(session, resource="lists", access="w")
            item = session.get(ListItem, item_id)
            if item is None:
                raise NotFoundError("list item not found")
            try:
                if name is not None:
                    lists_svc.rename_item(session, item, name)
                if category is not None:
                    lists_svc.set_category(session, item, category)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            if checked is not None:
                result = lists_svc.toggle_check(session, item, checked)
                session.commit()
                if result is None:
                    return {"deleted": True}
                session.refresh(result)
                return _item_dict(result)
            session.commit()
            session.refresh(item)
            return _item_dict(item)

    @mcp.tool()
    def lifedash_list_items_delete(item_id: int) -> dict:
        """Deletes an item permanently."""
        with session_scope() as session:
            check_access(session, resource="lists", access="w")
            item = session.get(ListItem, item_id)
            if item is None:
                raise NotFoundError("list item not found")
            lists_svc.delete_item(session, item)
            session.commit()
            return {"deleted": True}

    @mcp.tool()
    def lifedash_list_items_move(
        item_id: int, position: int, section_id: int | None = None, parent_id: int | None = None,
    ) -> dict:
        """Moves an item to a specific position, optionally onto another
        section or parent (one level of nesting only)."""
        with session_scope() as session:
            check_access(session, resource="lists", access="w")
            item = session.get(ListItem, item_id)
            if item is None:
                raise NotFoundError("list item not found")
            kwargs: dict[str, Any] = {}
            if section_id is not None:
                kwargs["section_id"] = section_id
            if parent_id is not None:
                kwargs["parent_id"] = parent_id
            try:
                item = lists_svc.move_item(session, item, position=position, **kwargs)
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            session.refresh(item)
            return _item_dict(item)
