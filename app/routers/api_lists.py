"""Lists API (slice 17E): many named shopping/todo lists over `/api/v1/lists`.

Same shape as `app/routers/agent.py`'s own resource routers -- every route
declares its scope with `require_scope("lists", ...)`, every write calls the
matching `app/services/lists.py` function (never touches the ORM directly
except the handful of one-line field sets `agent.py`'s own bucket route
already sets this precedent for -- see `update_bucket_api`'s `is_done`), and
a `ValueError` out of the service layer is a 422.

Mounted separately from `agent.router` (see `app/main.py`) rather than
folded into it -- the brief that shipped this slice asked for a standalone
module so slice 17F's UI work (a different file entirely) never has to touch
this one, or vice versa.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import require_scope
from app.db import get_session
from app.models import ListBoard, ListItem, ListSection
from app.routers.agent import _parse_since
from app.schemas import (
    ListBoardIn,
    ListBoardOut,
    ListBoardUpdate,
    ListItemIn,
    ListItemMoveIn,
    ListItemUpdate,
    ListSectionIn,
    ListSectionUpdate,
)
from app.services import lists as lists_svc
from app.util import ensure_utc

router = APIRouter(prefix="/api/v1", tags=["Lists"])


# ------------------------------------------------------------------- shaping


def _board_dict(session: Session, board: ListBoard) -> ListBoardOut:
    open_count, total_count = lists_svc.counts(session, board)
    return ListBoardOut(
        id=board.id, name=board.name, kind=board.kind,
        completed_action=board.completed_action, color=board.color,
        position=board.position, archived_at=board.archived_at,
        trashed_at=board.trashed_at,
        created_at=board.created_at, updated_at=board.updated_at,
        open_count=open_count, total_count=total_count,
    )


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


def _get_board_or_404(session: Session, board_id: int) -> ListBoard:
    board = session.get(ListBoard, board_id)
    if board is None:
        raise HTTPException(404, "list not found")
    return board


def _get_live_board_or_404(session: Session, board_id: int) -> ListBoard:
    """Write routes refuse a board in Trash (409); restore/delete still work."""
    board = _get_board_or_404(session, board_id)
    if board.trashed_at is not None:
        raise HTTPException(409, "list is in Trash")
    return board


def _get_section_or_404(session: Session, section_id: int, *, write: bool = False) -> ListSection:
    section = session.get(ListSection, section_id)
    if section is None:
        raise HTTPException(404, "list section not found")
    if write:
        _get_live_board_or_404(session, section.board_id)
    return section


def _get_item_or_404(session: Session, item_id: int, *, write: bool = False) -> ListItem:
    item = session.get(ListItem, item_id)
    if item is None:
        raise HTTPException(404, "list item not found")
    if write:
        _get_live_board_or_404(session, item.board_id)
    return item


# --------------------------------------------------------------------- boards


@router.get("/lists", dependencies=[Depends(require_scope("lists", "r"))])
def list_lists_api(
    kind: str | None = None, archived: bool = False, trashed: bool = False,
    since: str | None = None, session: Session = Depends(get_session),
) -> list[ListBoardOut]:
    """`?since=` (ISO 8601) filters to boards updated at or after that time,
    the same incremental-polling shape notes/posts already offer.
    `?trashed=true` answers the Trash view alone, ignoring `archived` --
    same precedence `lists_svc.list_boards` documents."""
    since_dt = _parse_since(since)
    boards = lists_svc.list_boards(session, kind=kind, archived=archived, trashed=trashed)
    if since_dt is not None:
        boards = [b for b in boards if b.updated_at.replace(tzinfo=None) >= since_dt]
    return [_board_dict(session, b) for b in boards]


@router.post("/lists", status_code=201, dependencies=[Depends(require_scope("lists", "w"))])
def create_list_api(body: ListBoardIn, session: Session = Depends(get_session)) -> ListBoardOut:
    try:
        board = lists_svc.create_board(session, name=body.name, kind=body.kind)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    session.refresh(board)
    return _board_dict(session, board)


# `/lists/vocab` is registered BEFORE `/lists/{board_id}` -- Starlette tries
# routes in registration order, and a literal segment ("vocab") never wins
# over a same-shaped `{board_id}` path param just because it's more specific;
# it has to come first in the file to be tried first on the wire.
@router.get("/lists/vocab", dependencies=[Depends(require_scope("lists", "r"))])
def list_vocab_api(
    kind: str, q: str = "", limit: int = 8, session: Session = Depends(get_session),
) -> list[str]:
    if kind not in lists_svc.KINDS:
        raise HTTPException(422, f"kind must be one of {lists_svc.KINDS}")
    return lists_svc.suggest(session, kind, q, limit=min(limit, 25))


@router.get("/lists/{board_id}", dependencies=[Depends(require_scope("lists", "r"))])
def get_list_api(board_id: int, session: Session = Depends(get_session)) -> dict[str, Any]:
    board = _get_board_or_404(session, board_id)
    sections = lists_svc.list_sections(session, board)
    items = session.scalars(
        select(ListItem).where(ListItem.board_id == board.id).order_by(ListItem.position)
    ).all()
    return {
        **_board_dict(session, board).model_dump(),
        "sections": [_section_dict(s) for s in sections],
        "items": [_item_dict(i) for i in items],
    }


@router.patch("/lists/{board_id}", dependencies=[Depends(require_scope("lists", "w"))])
def update_list_api(
    board_id: int, body: ListBoardUpdate, session: Session = Depends(get_session),
) -> ListBoardOut:
    board = _get_board_or_404(session, board_id)
    fields = body.model_dump(exclude_unset=True)
    if board.trashed_at is not None and any(
        k in fields for k in ("name", "kind", "completed_action", "color")
    ):
        raise HTTPException(409, "list is in Trash")
    if "name" in fields and fields["name"] is not None:
        lists_svc.rename_board(session, board, fields["name"])
    settings_kwargs: dict[str, Any] = {}
    if "kind" in fields:
        settings_kwargs["kind"] = fields["kind"]
    if "completed_action" in fields:
        settings_kwargs["completed_action"] = fields["completed_action"]
    if "color" in fields:
        settings_kwargs["color"] = fields["color"]
    if settings_kwargs:
        try:
            lists_svc.update_settings(session, board, **settings_kwargs)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if "archived" in fields:
        if fields["archived"]:
            lists_svc.archive_board(session, board)
        else:
            lists_svc.restore_board(session, board)
    if "trashed" in fields:
        if fields["trashed"]:
            lists_svc.trash_board(session, board)
        else:
            lists_svc.restore_from_trash(session, board)
    session.commit()
    session.refresh(board)
    return _board_dict(session, board)


@router.delete("/lists/{board_id}", status_code=204, dependencies=[Depends(require_scope("lists", "w"))])
def delete_list_api(board_id: int, session: Session = Depends(get_session)) -> None:
    """A real, hard delete -- same precedent `DELETE /api/v1/notes/{id}`
    sets (notes_svc.delete_note): trash a board first with `PATCH
    /api/v1/lists/{id} {"trashed": true}` for something reversible."""
    board = _get_board_or_404(session, board_id)
    lists_svc.delete_board(session, board)
    session.commit()


# ------------------------------------------------------------------- sections


@router.get("/lists/{board_id}/sections", dependencies=[Depends(require_scope("lists", "r"))])
def list_sections_api(board_id: int, session: Session = Depends(get_session)) -> list[dict[str, Any]]:
    board = _get_board_or_404(session, board_id)
    return [_section_dict(s) for s in lists_svc.list_sections(session, board)]


@router.post(
    "/lists/{board_id}/sections", status_code=201, dependencies=[Depends(require_scope("lists", "w"))],
)
def create_section_api(
    board_id: int, body: ListSectionIn, session: Session = Depends(get_session),
) -> dict[str, Any]:
    board = _get_live_board_or_404(session, board_id)
    try:
        section = lists_svc.create_section(session, board, name=body.name)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return _section_dict(section)


@router.patch("/list-sections/{section_id}", dependencies=[Depends(require_scope("lists", "w"))])
def update_section_api(
    section_id: int, body: ListSectionUpdate, session: Session = Depends(get_session),
) -> dict[str, Any]:
    section = _get_section_or_404(session, section_id, write=True)
    if body.name is not None:
        lists_svc.rename_section(session, section, body.name)
    if body.position is not None:
        # A single section's own position, set directly -- same precedent
        # agent.py::update_bucket_api sets `bucket.is_done` with, rather than
        # a dedicated one-row service call for a field this plain.
        section.position = body.position
        lists_svc._touch_board(session, section.board_id)
        session.flush()
    session.commit()
    return _section_dict(section)


@router.delete(
    "/list-sections/{section_id}", status_code=204, dependencies=[Depends(require_scope("lists", "w"))],
)
def delete_section_api(
    section_id: int, move_to: int | None = None, session: Session = Depends(get_session),
) -> None:
    section = _get_section_or_404(session, section_id, write=True)
    try:
        lists_svc.delete_section(session, section, move_items_to=move_to)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()


# ---------------------------------------------------------------------- items


@router.get("/lists/{board_id}/items", dependencies=[Depends(require_scope("lists", "r"))])
def list_items_api(
    board_id: int, checked: bool | None = None, session: Session = Depends(get_session),
) -> list[dict[str, Any]]:
    board = _get_board_or_404(session, board_id)
    stmt = select(ListItem).where(ListItem.board_id == board.id).order_by(ListItem.position)
    if checked is not None:
        stmt = stmt.where(ListItem.checked == checked)
    return [_item_dict(i) for i in session.scalars(stmt).all()]


@router.post(
    "/lists/{board_id}/items", status_code=201, dependencies=[Depends(require_scope("lists", "w"))],
)
def create_item_api(
    board_id: int, body: ListItemIn, session: Session = Depends(get_session),
) -> dict[str, Any]:
    board = _get_live_board_or_404(session, board_id)
    try:
        item = lists_svc.add_item(
            session, board, name=body.name, section_id=body.section_id, parent_id=body.parent_id,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    session.refresh(item)
    return _item_dict(item)


@router.get("/list-items/{item_id}", dependencies=[Depends(require_scope("lists", "r"))])
def get_item_api(item_id: int, session: Session = Depends(get_session)) -> dict[str, Any]:
    item = _get_item_or_404(session, item_id)
    return _item_dict(item)


@router.patch("/list-items/{item_id}", dependencies=[Depends(require_scope("lists", "w"))])
def update_item_api(item_id: int, body: ListItemUpdate, session: Session = Depends(get_session)):
    item = _get_item_or_404(session, item_id, write=True)
    fields = body.model_dump(exclude_unset=True)
    try:
        if "name" in fields and fields["name"] is not None:
            lists_svc.rename_item(session, item, fields["name"])
        if "category" in fields and fields["category"] is not None:
            lists_svc.set_category(session, item, fields["category"])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    if "checked" in fields:
        result = lists_svc.toggle_check(session, item, bool(fields["checked"]))
        session.commit()
        if result is None:
            return Response(status_code=204)
        session.refresh(result)
        return _item_dict(result)

    session.commit()
    session.refresh(item)
    return _item_dict(item)


@router.delete(
    "/list-items/{item_id}", status_code=204, dependencies=[Depends(require_scope("lists", "w"))],
)
def delete_item_api(item_id: int, session: Session = Depends(get_session)) -> None:
    item = _get_item_or_404(session, item_id, write=True)
    lists_svc.delete_item(session, item)
    session.commit()


@router.post("/list-items/{item_id}/move", dependencies=[Depends(require_scope("lists", "w"))])
def move_item_api(
    item_id: int, body: ListItemMoveIn, session: Session = Depends(get_session),
) -> dict[str, Any]:
    item = _get_item_or_404(session, item_id, write=True)
    kwargs: dict[str, Any] = {}
    if "section_id" in body.model_fields_set:
        kwargs["section_id"] = body.section_id
    if "parent_id" in body.model_fields_set:
        kwargs["parent_id"] = body.parent_id
    try:
        item = lists_svc.move_item(session, item, position=body.position, **kwargs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    session.refresh(item)
    return _item_dict(item)
