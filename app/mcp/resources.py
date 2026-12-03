"""MCP resources: `lifedash://...` URIs a client can read directly, instead
of a tool call, for the handful of things worth addressing that way.

`manifest` and `llms-txt` mirror the two REST URLs an agent is told to read
first (`/api/v1/manifest`, `/llms.txt`) -- open, no key needed, same as
those. Everything else is gated exactly like its matching read tool (see
`tools_*.py`): a resource read is still a read, and `check_access()` doesn't
care which MCP primitive asked.

A resource template parameter arrives as a STRING (see the SDK's own URI
template matching) -- every `{id}` here is parsed with `int()` before it
touches a session lookup, and a bad one is a `ValueError` the SDK turns into
a resource error the same shape a `ToolError` gets turned into for a tool.
"""

from __future__ import annotations

from app.db import session_scope
from app.mcp.auth import check_access
from app.mcp.exceptions import NotFoundError
from app.models import Post, Project
from app.schemas import NoteOut
from app.services import posts as posts_svc
from app.services import projects as projects_svc


def register(mcp) -> None:
    @mcp.resource("lifedash://manifest")
    def manifest_resource() -> dict:
        """Same content as `GET /api/v1/manifest` -- base URL hint, auth
        shape, scopes table, doc links. Open, like that route.

        `base_url_hint` and `mcp.url` come back EMPTY/relative here, by
        design, not as a bug to chase: there is no real inbound HTTP request
        behind an MCP resource read for `manifest()` to read `request.base_url`
        from (see the fake `Request` below), so this resource can't hand back
        a real host the way `GET /api/v1/manifest` can. A pure-MCP client
        already knows the URL it connected to, so it should use that rather
        than pasting this resource's empty hint into anything that needs a
        full URL (an `mcp-remote` command line, a `curl` fallback, etc).
        """
        from app.routers.agent import manifest as manifest_route
        from starlette.requests import Request

        with session_scope() as session:
            # manifest() reads request.base_url for its own "base_url_hint"
            # field -- there is no real inbound HTTP request behind an MCP
            # resource read, so a bare, empty-scope Request stands in; the
            # hint is best-effort documentation, not something anything
            # here depends on for a decision.
            fake_request = Request({"type": "http", "headers": [], "path": "/", "query_string": b""})
            return manifest_route(fake_request, session)

    @mcp.resource("lifedash://llms-txt")
    def llms_txt_resource() -> str:
        """The full text of `/llms.txt` -- the agent-facing reference doc,
        as a resource so a client can pull it into context directly instead
        of an out-of-band HTTP fetch."""
        from app.services.docs_content import LLMS_TXT

        return LLMS_TXT

    @mcp.resource("lifedash://notes/{note_id}")
    def note_resource(note_id: str) -> dict:
        """One note -- same shape `lifedash_notes_get` returns."""
        from app.models import Note

        with session_scope() as session:
            check_access(session, resource="notes", access="r")
            note = session.get(Note, int(note_id))
            if note is None:
                raise NotFoundError("note not found")
            return NoteOut.model_validate(note).model_dump(mode="json")

    @mcp.resource("lifedash://posts/{post_id}")
    def post_resource(post_id: str) -> dict:
        """One post -- same shape `lifedash_posts_get` returns."""
        with session_scope() as session:
            check_access(session, resource="posts", access="r")
            post = session.get(Post, int(post_id))
            if post is None:
                raise NotFoundError("post not found")
            return posts_svc.to_dict(post)

    @mcp.resource("lifedash://posts/{post_id}/thread")
    def post_thread_resource(post_id: str) -> list[dict]:
        """A whole thread, oldest first -- same shape `lifedash_posts_thread`
        returns."""
        with session_scope() as session:
            check_access(session, resource="posts", access="r")
            root = session.get(Post, int(post_id))
            if root is None:
                raise NotFoundError("post not found")
            return [posts_svc.to_dict(p) for p in posts_svc.thread(session, root)]

    @mcp.resource("lifedash://projects/{project_id}")
    def project_resource(project_id: str) -> dict:
        """One board's summary -- same shape `lifedash_projects_get` returns."""
        with session_scope() as session:
            check_access(session, resource="projects", access="r")
            project = session.get(Project, int(project_id))
            if project is None:
                raise NotFoundError("project not found")
            done, total = projects_svc.project_progress(session, project)
            return {
                "id": project.id, "name": project.name, "description": project.description,
                "color": project.color, "icon": project.icon, "position": project.position,
                "archived": project.archived_at is not None,
                "done_count": done, "total_count": total,
            }

    @mcp.resource("lifedash://projects/{project_id}/board")
    def project_board_resource(project_id: str) -> list[dict]:
        """The Kanban board -- same shape `lifedash_projects_board` returns."""
        with session_scope() as session:
            check_access(session, resource="projects", access="r")
            project = session.get(Project, int(project_id))
            if project is None:
                raise NotFoundError("project not found")
            return projects_svc.board(session, project)
