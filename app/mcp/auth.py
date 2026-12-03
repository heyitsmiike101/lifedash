"""Auth for the `/mcp` sub-app: one ContextVar carrying the current request's
bearer token, and one helper every tool calls before touching a session.

There is no FastAPI `Depends`/`Request` machinery inside an MCP tool
function -- the SDK calls a plain Python function with its declared
arguments, nothing more. So the bearer has to arrive some other way: a thin
Starlette middleware on the `/mcp` sub-app (installed in `server.py`) reads
`Authorization` off every incoming request and stashes it in `_bearer`
before the session manager's own dispatch runs, and resets it afterwards.
Every tool then asks `check_access()` the exact same question a REST route's
`require_scope()` dependency asks -- both call
`app/services/api_keys.py::resolve_access()`, so a REST key and an MCP key
are never judged by two different rulebooks.

Author/actor of a write is always `key.actor` -- an MCP tool argument never
gets to assert a different one, same rule `app/routers/agent.py::create_post_api`
enforces over REST.
"""

from __future__ import annotations

import json
from contextvars import ContextVar

from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy.orm import Session

from app.services import api_keys

# None outside of a request (e.g. a resource read driven by something that
# isn't a client request at all); set for the duration of one incoming
# request by the middleware in server.py, reset in its `finally`.
_bearer: ContextVar[str | None] = ContextVar("_bearer", default=None)


def set_bearer(token: str | None):
    """Returns the `contextvars.Token` for `reset_bearer()` -- mirrors
    `ContextVar.set()`'s own return so the middleware doesn't need a second
    import to undo this."""
    return _bearer.set(token)


def reset_bearer(token) -> None:
    _bearer.reset(token)


def current_bearer() -> str | None:
    return _bearer.get()


class ToolAuthError(ToolError):
    """Raised by `check_access()` when the current bearer (or lack of one)
    doesn't clear `resource`/`access`. `ToolError`'s own contract (see its
    docstring) turns this into an `isError=True` tool result whose `content`
    is this exception's message -- built here as the same
    `{"detail": ..., "code": ...}` JSON body a REST 401/403 answers with, off
    the same codes table in `app/errors.py`, so a client branching on `code`
    doesn't need a second rulebook for the MCP transport.

    Verified hands-on: `mcp==2.2.0`'s own `Tool.run()`
    (`mcp/server/mcpserver/tools/base.py`) unconditionally re-wraps any
    `ToolError` it catches as `ToolError(f"Error executing tool {name}: {exc}")`
    -- there is no SDK-level way to hand back a `CallToolResult(isError=True)`
    with EXACTLY this message and nothing else. The JSON body still arrives
    intact after that prefix (`text.split(": ", 1)[1]` recovers it, since the
    prefix's own single ": " always precedes the JSON's opening brace) --
    `tests/test_phase147_mcp.py` parses it that way rather than requiring an
    exact string match.
    """

    def __init__(self, status_code: int, detail: str) -> None:
        code = {401: "api_key_required", 403: "scope_missing"}[status_code]
        self.status_code = status_code
        self.code = code
        self.detail = detail
        super().__init__(json.dumps({"detail": detail, "code": code}))


def check_access(session: Session, *, resource: str, access: str):
    """The one call every read (and, in 11B, write) tool makes before
    touching a service function. Returns the resolved key (or `None` on an
    open install) on success; raises `ToolAuthError` otherwise -- same
    401/403 split `app/auth.py::require_scope` raises as HTTPExceptions for
    the identical REST question."""
    key, enforced = api_keys.resolve_access(
        session, current_bearer(), resource=resource, access=access
    )
    if not enforced:
        return key
    if key is None:
        raise ToolAuthError(401, "api key required")
    if not api_keys.allows(key, resource, access):
        raise ToolAuthError(403, f"key lacks {resource}:{access}")
    return key


def readable_resources(session: Session) -> frozenset[str]:
    """Every resource the current bearer may READ, for a tool that fans one
    call out over several resources (search). An open install (reads not
    enforced) answers all of them, exactly like a REST route; an enforced one
    needs a key holding at least one read scope, else the same 401/403 a
    single-resource check raises."""
    key, enforced = api_keys.resolve_access(
        session, current_bearer(), resource="notes", access="r"
    )
    if not enforced:
        return frozenset(api_keys.RESOURCES)
    if key is None:
        raise ToolAuthError(401, "api key required")
    allowed = frozenset(r for r in api_keys.RESOURCES if api_keys.allows(key, r, "r"))
    if not allowed:
        raise ToolAuthError(403, "key lacks any read scope")
    return allowed
