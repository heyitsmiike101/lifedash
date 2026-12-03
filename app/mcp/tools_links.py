"""Links read tool -- calls the same `services/links.py::linked` function
`agent.py::get_links_api` calls.

Scope is checked against the LINKED THING's own resource, not a "links"
resource of its own -- there isn't one (see `api_keys.RESOURCES`). Same
`kind -> resource` map `agent.py` keeps for its own `/api/v1/links` routes,
duplicated rather than imported (a private module-level dict of a router
file is route wiring, not a service function -- the "tools call services,
not routes" rule this whole package follows).

Write tools (`lifedash_links_add|remove`) mirror `create_link_api`/
`delete_link_api` -- scope is checked against the SOURCE end's own resource,
exactly like those REST routes (linking FROM a note is a notes write, same
as editing that note would be, whichever kind the far end happens to be).
"""

from __future__ import annotations

from typing import Any

from app.db import session_scope
from app.mcp.auth import check_access
from app.mcp.exceptions import ValidationToolError
from app.services import links as links_svc

_LINK_RESOURCE = {"note": "notes", "item": "notes", "post": "posts", "project": "projects"}


def _check_kind(kind: str) -> None:
    if kind not in links_svc.KINDS:
        raise ValidationToolError(f"unknown kind '{kind}'; must be one of {links_svc.KINDS}")


def register(mcp) -> None:
    @mcp.tool()
    def lifedash_links_list(kind: str, id: int) -> dict:
        """Everything linked to or from one thing, either direction, grouped
        `{"notes": [...], "items": [...], "posts": [...], "projects": [...]}`.
        `kind` is one of "note", "item", "post", "project". Each row carries
        `implicit` (mentioned by `#id`/URL vs linked on purpose) and
        `direction` ("out" if this thing is the link's source, "in" if it's
        the target)."""
        _check_kind(kind)
        with session_scope() as session:
            check_access(session, resource=_LINK_RESOURCE[kind], access="r")
            return links_svc.linked(session, kind, id)

    @mcp.tool()
    def lifedash_links_add(src_kind: str, src_id: int, dst_kind: str, dst_id: int) -> dict[str, Any]:
        """Links two things on purpose (an EXPLICIT link, as opposed to one
        auto-detected from a `#id`/URL mention in a body). `src_kind`/
        `dst_kind` are each one of "note", "item", "post", "project" -- scope
        is checked against `src`'s own resource, the same rule the REST
        route follows."""
        _check_kind(src_kind)
        _check_kind(dst_kind)
        with session_scope() as session:
            key = check_access(session, resource=_LINK_RESOURCE[src_kind], access="w")
            actor = getattr(key, "actor", None) if key is not None else None
            row = links_svc.link(session, (src_kind, src_id), (dst_kind, dst_id), actor=actor, implicit=False)
            if row is None:
                raise ValidationToolError("src or dst does not exist, or src equals dst")
            session.commit()
            return {
                "id": row.id,
                "src": {"kind": row.src_kind, "id": row.src_id},
                "dst": {"kind": row.dst_kind, "id": row.dst_id},
                "implicit": row.implicit,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }

    @mcp.tool()
    def lifedash_links_remove(src_kind: str, src_id: int, dst_kind: str, dst_id: int) -> dict[str, Any]:
        """Removes an EXPLICIT link. An implicit one (from a body mention)
        can't be removed this way -- edit the mention out of the body
        instead; the next save reindexes it away."""
        _check_kind(src_kind)
        _check_kind(dst_kind)
        with session_scope() as session:
            check_access(session, resource=_LINK_RESOURCE[src_kind], access="w")
            removed = links_svc.unlink(session, (src_kind, src_id), (dst_kind, dst_id))
            session.commit()
            return {"removed": removed}
