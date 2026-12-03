"""Builds the `MCPServer` and returns the ASGI app `app/main.py` mounts at
`/mcp`.

SDK note (verified hands-on against the exact pinned version, `mcp==2.2.0`,
before any of this was wired up -- see the slice report): what shipped as
`mcp.server.fastmcp.FastMCP` in the 1.x line is `mcp.server.mcpserver.MCPServer`
in 2.x, same `@mcp.tool()`/`@mcp.resource()`/`@mcp.prompt()` decorators and
the same `streamable_http_app()` -> Starlette app -> `.session_manager`
shape the brief expected, but several things changed underneath: the
client's stream tuple is `(read_stream, write_stream)`, not the 1.x
three-tuple; every result model's fields are snake_case (`server_info`, not
`serverInfo`); the DNS-rebinding guard now defaults ON with an EMPTY host
allow-list (421s every real request until told otherwise); and, most
consequential for this module's own shape --

**`StreamableHTTPSessionManager.run() can only be entered once per
instance** ("Create a new instance if you need to run again", enforced with
a `RuntimeError`, not merely documented). This app's own test suite already
relies on re-entering the SAME `app` object's lifespan more than once --
sometimes CONCURRENTLY -- to simulate "another device" or "another browser"
(`tests/test_phase22_device_view.py::test_another_client_is_unaffected`,
`tests/test_phase106_menu_global.py`, both `with TestClient(app) as
other_device:` while the shared `client` fixture's own TestClient is still
open). A session manager built ONCE at import time and cached on a
module-level `mcp_app` breaks that outright: the second `TestClient(app)`
re-runs this module's `lifespan`, which tries `.run()` again on the same
already-run instance and crashes every test that does this (found by the
Docker suite, not by this slice's own new test file, which never happens to
open a second client).

The fix: build a FRESH `StreamableHTTPSessionManager` (via a fresh
`mcp.streamable_http_app()` call -- the SDK builds one new instance per
call, see its source) on every `mcp_lifespan()` ENTRY, not once at import.
The permanently-mounted ASGI app (`mcp_app`, built once, mounted once in
`app/main.py::create_app()`) is a thin dispatcher that forwards to whichever
fresh instance the CURRENTLY-ACTIVE lifespan built for itself.

That "currently active" lookup is keyed by OS THREAD, via `threading.local`
-- NOT a `contextvars.ContextVar`, which was the first thing tried here and
measurably failed: `starlette.testclient.TestClient` runs one instance's
whole lifespan AND every subsequent request through one persistent
background thread's `anyio.from_thread.BlockingPortal`, but each individual
`portal.call(...)` (one per `client.get()`/`.post()`) schedules a fresh,
independent task on that thread's event loop rather than a child of the
task that ran the lifespan's own `async with` block -- so a value set via
`ContextVar.set()` during `mcp_lifespan()`'s entry was invisible by the time
a request handler ran, even on the SAME thread, because contextvars
propagate through TASK ancestry, not by thread. A `threading.local` doesn't
care about task ancestry, only which OS thread is currently running -- and
that thread identity IS stable for one TestClient's entire lifetime (one
background thread hosts its lifespan and every request alike), which is
exactly the granularity this app's own tests need: two SEPARATE
`TestClient(app)` instances wrapping the same `app` object (one already
open via the shared `client` fixture, a second opened inside a single test
to simulate "another device" -- see
`tests/test_phase22_device_view.py::test_another_client_is_unaffected`,
`tests/test_phase106_menu_global.py`) are two separate threads, so each
gets its own slot and never sees the other's session manager.

A `threading.Lock` (not an `anyio.Lock`, which only excludes within ONE
event loop) guards the two-step "build a fresh `streamable_http_app()`,
then read back the session manager instance it just bound onto the shared
`mcp` object" sequence against a genuine cross-thread race: `mcp`'s
low-level server keeps exactly one `_session_manager` slot, overwritten by
every `streamable_http_app()` call, so two threads building fresh instances
at the literal same moment could otherwise read back EACH OTHER's.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import AsyncIterator

from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request as StarletteRequest
from starlette.types import Receive, Scope, Send

from app.mcp import auth as mcp_auth
from app.version import APP_VERSION

mcp = MCPServer(
    "life-dash",
    version=APP_VERSION,
    instructions=(
        "Life Dash is a LAN-only dashboard the owner reads -- notes, a social "
        "feed of posts, Kanban projects, bookmarks, weather and home "
        "location. It does not search, scrape or score anything itself; "
        "you post things to it, it displays them. Start by reading the "
        "lifedash://manifest resource, or GET /api/v1/manifest over REST -- "
        "both describe the same auth shape and scopes table. Send your "
        "API key as `Authorization: Bearer ldk_...`; a fresh install with "
        "no key at all is open for both reads and writes."
    ),
)


class _BearerMiddleware:
    """Pure ASGI, not `BaseHTTPMiddleware`: the session manager's own
    responses are streamed (Streamable HTTP's SSE mode), and
    `BaseHTTPMiddleware` buffers a response before it can inspect it, which
    is exactly the kind of thing that would turn a live stream into "wait
    for the whole thing, then send it" -- see `app/main.py`'s own reason for
    excluding `/mcp` from `GZipMiddleware` for the same underlying worry.

    Copies `Authorization` into `app.mcp.auth`'s ContextVar for the
    lifetime of this one ASGI call, and resets it in `finally` -- a
    Streamable HTTP session spans many separate HTTP requests (one per
    `tools/call`, another per `tools/list`, ...; see the SDK's own session
    id header), and each of those is its own ASGI call through this
    middleware, so there is no "session-wide" bearer to cache: every
    request re-reads its own header, same as a REST call would.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = StarletteRequest(scope)
        header = request.headers.get("authorization", "")
        bearer = header[7:] if header.lower().startswith("bearer ") else None
        token = mcp_auth.set_bearer(bearer)
        try:
            await self.app(scope, receive, send)
        finally:
            mcp_auth.reset_bearer(token)


def _register_all() -> None:
    from app.mcp import (
        prompts,
        resources,
        tools_bookmarks,
        tools_links,
        tools_lists,
        tools_misc,
        tools_notes,
        tools_posts,
        tools_projects,
    )

    tools_posts.register(mcp)
    tools_notes.register(mcp)
    tools_projects.register(mcp)
    tools_bookmarks.register(mcp)
    tools_links.register(mcp)
    tools_lists.register(mcp)
    tools_misc.register(mcp)
    resources.register(mcp)
    prompts.register(mcp)


_register_all()

# Guards the "build a fresh streamable_http_app(), then read back the
# session manager it just bound onto `mcp`" sequence below -- see this
# module's own docstring for why a plain anyio.Lock wouldn't do (two
# TestClients on the same `app` object are two different OS threads).
_build_lock = threading.Lock()

# Which fresh Starlette app is "live" for the lifespan currently active on
# THIS OS thread -- see this module's docstring for why `threading.local`
# rather than a `contextvars.ContextVar`. Set on `mcp_lifespan()` entry,
# cleared on exit; `mcp_app` below reads it on every request. Unset outside
# of any active lifespan (a request would only reach here if something
# bypassed `app/main.py`'s own lifespan wiring entirely).
_active = threading.local()


def _build_fresh() -> tuple[Starlette, StreamableHTTPSessionManager]:
    """One fresh (ASGI app, session manager) pair, safe to `.run()` exactly
    once. See this module's docstring for why "fresh every lifespan entry"
    instead of "once at import"."""
    with _build_lock:
        # The SDK's own DNS-rebinding guard defaults to an allow-list that
        # rejects every real Host/Origin -- see this module's docstring.
        # This app has no browser-origin boundary to defend in the first
        # place (LAN-only, no login, no CSRF protection on the REST API
        # either; see CLAUDE.md), so it's off rather than an allow-list of
        # every hostname this LAN install might ever be reached as.
        starlette_app = mcp.streamable_http_app(
            streamable_http_path="/",
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        session_manager = mcp.session_manager
    starlette_app.add_middleware(_BearerMiddleware)
    return starlette_app, session_manager


async def mcp_app(scope: Scope, receive: Receive, send: Send) -> None:
    """The permanently-mounted ASGI app (`app.mount("/mcp", mcp_app)` in
    `app/main.py::create_app()`, called exactly once). Forwards to whichever
    fresh app `mcp_lifespan()` built for the lifespan currently active on
    this request's own OS thread -- see this module's docstring."""
    target = getattr(_active, "app", None)
    if target is None:  # pragma: no cover - only if mcp_lifespan() was never entered
        raise RuntimeError("MCP requested before app/main.py's lifespan entered mcp_lifespan()")
    await target(scope, receive, send)


@contextlib.asynccontextmanager
async def mcp_lifespan() -> AsyncIterator[None]:
    """Starts and stops one Streamable HTTP session manager's background
    task group, for the life of the PARENT app's own lifespan -- a mounted
    Starlette sub-app's own `lifespan=` never fires (only the outermost
    app's lifespan runs), so `app/main.py`'s own `lifespan` enters this
    alongside everything else it starts up.

    Builds a FRESH session manager on every entry (see this module's
    docstring for why) and points `mcp_app`'s dispatch at it for the
    duration, keyed to whichever OS thread this particular lifespan is
    running on.
    """
    starlette_app, session_manager = _build_fresh()
    previous = getattr(_active, "app", None)
    _active.app = starlette_app
    try:
        async with session_manager.run():
            yield
    finally:
        _active.app = previous
