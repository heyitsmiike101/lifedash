"""Bookmarks read + write tools -- each calls the same `services/bookmarks.py`
function the matching handler in `app/routers/agent.py` calls
(`list_bookmarks_api` for reads; `create_bookmark_api`/`update_bookmark_api`/
`delete_bookmark_api`/`import_bookmarks_api` for writes).

`lifedash_bookmarks_import` only ever takes the JSON-list shape
`import_bookmarks_api` also accepts (a multipart Netscape export makes no
sense as an MCP tool argument) -- same row-building rules: a bad/unsafe URL
is dropped rather than failing the whole batch, category/name are truncated
to the same MAX_NAME/MAX_VALUE the REST route enforces.
"""

from __future__ import annotations

from typing import Any

from app.db import session_scope
from app.mcp.auth import check_access
from app.mcp.exceptions import NotFoundError, ValidationToolError
from app.services import bookmarks as bookmarks_svc


def register(mcp) -> None:
    @mcp.tool()
    def lifedash_bookmarks_list(recent: int | None = None) -> list[dict]:
        """Every bookmark, grouped by category -- the owner's own wall of links.
        `recent` (days) limits to tiles added in that window instead of the
        whole wall."""
        with session_scope() as session:
            check_access(session, resource="bookmarks", access="r")
            return bookmarks_svc.list_grouped(session, recent_days=recent)

    @mcp.tool()
    def lifedash_bookmarks_categories() -> list[dict]:
        """Just the category names (id + name), without the tiles."""
        with session_scope() as session:
            check_access(session, resource="bookmarks", access="r")
            return [{"id": c["id"], "name": c["name"]} for c in bookmarks_svc.list_grouped(session)]

    @mcp.tool()
    def lifedash_bookmarks_create(
        category: str,
        name: str,
        url: str | None = None,
        info: str | None = None,
        starred: bool = False,
    ) -> dict[str, Any]:
        """Adds one tile. Exactly one of `url` (a link tile) or `info` (a
        value tile that copies on click) must be set. `category` is created
        if it doesn't exist yet -- typed slightly differently from an
        existing one still lands in it, same "adopt by name" rule the UI's
        own bulk save uses."""
        with session_scope() as session:
            check_access(session, resource="bookmarks", access="w")
            try:
                mark = bookmarks_svc.create(
                    session, category=category, name=name, url=url, info=info, starred=starred,
                )
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            session.refresh(mark)
            return bookmarks_svc.to_dict(mark, mark.category.name)

    @mcp.tool()
    def lifedash_bookmarks_update(
        bookmark_id: int,
        category: str | None = None,
        name: str | None = None,
        url: str | None = None,
        info: str | None = None,
        starred: bool | None = None,
    ) -> dict[str, Any]:
        """Edits a tile. Only the fields you pass change."""
        with session_scope() as session:
            check_access(session, resource="bookmarks", access="w")
            mark = bookmarks_svc.get(session, bookmark_id)
            if mark is None:
                raise NotFoundError("bookmark not found")
            try:
                bookmarks_svc.update(
                    session, mark, category=category, name=name, url=url, info=info, starred=starred,
                )
            except ValueError as exc:
                raise ValidationToolError(str(exc)) from exc
            session.commit()
            session.refresh(mark)
            return bookmarks_svc.to_dict(mark, mark.category.name)

    @mcp.tool()
    def lifedash_bookmarks_delete(bookmark_id: int) -> dict[str, Any]:
        """Deletes a tile permanently."""
        with session_scope() as session:
            check_access(session, resource="bookmarks", access="w")
            mark = bookmarks_svc.get(session, bookmark_id)
            if mark is None:
                raise NotFoundError("bookmark not found")
            bookmarks_svc.delete(session, mark)
            session.commit()
            return {"deleted": True}

    @mcp.tool()
    def lifedash_bookmarks_import(
        rows: list[dict[str, Any]], skip_duplicates: bool = True,
    ) -> dict[str, int]:
        """Files a batch of links in one call -- `rows` is a JSON list of
        `{category, name, url}` objects (a short list of links you found, or
        your own copy of a bookmarks export already turned into JSON).
        `skip_duplicates=true` (default) skips a row whose URL is already on
        the wall. Icons are never fetched here -- the hourly tick handles
        that for every bookmark with a URL."""
        with session_scope() as session:
            check_access(session, resource="bookmarks", access="w")
            import_rows = []
            for item in rows:
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "").strip()
                if not url or not url.lower().startswith(bookmarks_svc.SAFE_SCHEMES):
                    continue
                import_rows.append(bookmarks_svc.ImportRow(
                    category=str(item.get("category") or "Imported")[: bookmarks_svc.MAX_NAME],
                    name=str(item.get("name") or url)[: bookmarks_svc.MAX_NAME],
                    url=url[: bookmarks_svc.MAX_VALUE],
                    added_at=None,
                ))
            result = bookmarks_svc.import_rows(session, import_rows, skip_duplicates=skip_duplicates)
            session.commit()
            return result
