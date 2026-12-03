"""FastAPI application factory."""

from __future__ import annotations

import logging
import os
import re
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import FileResponse, Response

from app.config import settings
from app.db import engine, session_scope
from app.errors import http_exception_handler, validation_exception_handler
from app.migrations import run_migrations
from app.version import APP_VERSION

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("lifedash")


@asynccontextmanager
async def lifespan(app: FastAPI):
    version = run_migrations(engine)
    log.info("schema at version %s", version)

    from app.bootstrap import seed

    with session_scope() as session:
        counts = seed(session)
    log.info("seeded: %s", counts)

    # Test/dev only, and loud about it: the Files page talks to a real SMB
    # share and there is no way to drive that from outside the process, which
    # is exactly why a checkbox and a drag could both ship broken behind it
    # with the rest of the suite green -- see app/services/nas_memory.py's own
    # docstring. The import is lazy and inside this branch on purpose: a
    # production boot with the env var unset never touches that module.
    if os.environ.get("LIFEDASH_FAKE_NAS") == "1":
        log.warning(
            "LIFEDASH_FAKE_NAS=1 -- wiring an in-memory fake NAS instead of a "
            "real SMB share. This must NEVER be set outside a test or dev boot."
        )
        from app.services.nas_memory import install_fake_nas

        with session_scope() as fake_nas_session:
            install_fake_nas(fake_nas_session)

    from app.services.notes import start_reminder_loop

    reminder_stop = start_reminder_loop()

    # The MCP session manager (app/mcp/server.py) owns a background task
    # group of its own that has to be running for the life of the app, the
    # same way `start_reminder_loop`'s own background thread does -- a
    # mounted Starlette sub-app's OWN `lifespan=` never fires (only the
    # outermost app's lifespan runs), so it has to be entered from here.
    from app.mcp.server import mcp_lifespan

    async with mcp_lifespan():
        yield

    reminder_stop.set()
    engine.dispose()


# BRIEF_10I item 3: app.css was creeping toward test_phase139's gzip ceiling,
# and there is no build step allowed to shrink it (CLAUDE.md: no bundler, no
# minifier) -- the house style is comment-heavy on purpose (HOUSE_RULES.md:
# "Comments explain WHY... keep them") and that prose is exactly what makes
# the file big. Stripping comments out of the SOURCE would mean either losing
# that prose for the next person reading the repo, or maintaining two copies
# (documented + shipped) that drift. Stripping them at SERVE time instead
# keeps the on-disk file exactly as a person reads it and only changes what
# goes over the wire, which is the thing the test actually measures anyway
# (see test_phase139_performance.py's updated comment).
#
# `_CSS_COMMENT_RE` removes `/* ... */` blocks, including multi-line ones
# (DOTALL) -- CSS has no other comment syntax and no string literals a `/*`
# could hide inside, so this is safe unconditionally.
#
# `_JS_LINE_COMMENT_RE` only removes a FULL LINE whose first non-space
# characters are `//` -- never a trailing `// comment` after code, because
# that heuristic can't tell a real comment from a `//` inside a string or
# regex literal without a real JS parser (which this repo doesn't have, on
# purpose -- no bundler). A whole-line comment starting the line is safe: no
# JS statement legally starts a line with `//` and then continues code after
# a newline the regex doesn't see anyway.
#
# `notes.js` is excluded outright. It's already treated as effectively
# binary by house convention (HOUSE_RULES.md: "notes.js is treated as binary
# by grep: use `grep -a`") because of characters the editor round-trips
# through it, and it's the file most load-bearing for correctness on every
# keystroke in the app. Not worth risking a comment-strip heuristic on it for
# the resulting savings; it ships unstripped, said here in the report too.
_CSS_COMMENT_RE = re.compile(rb"/\*.*?\*/", re.DOTALL)
_JS_LINE_COMMENT_RE = re.compile(rb"^[ \t]*//[^\n]*\n?", re.MULTILINE)
_NO_STRIP_BASENAMES = {"notes.js"}

# Memoised per (path, mtime) rather than per path alone: a mtime change means
# the file was edited (or, in prod, a fresh deploy laid down a new build), so
# the old stripped bytes must not survive it. No eviction beyond that single
# slot per path -- this process's static tree doesn't grow at runtime.
_stripped_cache: dict[str, tuple[float, bytes]] = {}
_stripped_cache_lock = threading.Lock()


def _strip_comments(full_path: str, mtime: float) -> bytes | None:
    """Return served-time bytes for `full_path` with comments stripped, or
    None if this file isn't a stripping candidate (wrong extension, in
    vendor/, or explicitly excluded)."""
    basename = os.path.basename(full_path)
    if basename in _NO_STRIP_BASENAMES:
        return None
    ext = os.path.splitext(full_path)[1]
    if ext not in (".css", ".js"):
        return None
    # Third-party code we didn't write and don't want to reformat by proxy --
    # vendor/ is the one subtree under app/static that isn't ours to rewrite,
    # on the wire or otherwise.
    parts = os.path.normpath(full_path).split(os.sep)
    if "vendor" in parts:
        return None

    with _stripped_cache_lock:
        cached = _stripped_cache.get(full_path)
    if cached is not None and cached[0] == mtime:
        return cached[1]

    with open(full_path, "rb") as fh:
        raw = fh.read()
    stripped = _CSS_COMMENT_RE.sub(b"", raw) if ext == ".css" else _JS_LINE_COMMENT_RE.sub(b"", raw)

    with _stripped_cache_lock:
        _stripped_cache[full_path] = (mtime, stripped)
    return stripped


class _VersionedStatic(StaticFiles):
    """Static files, cached hard, because their URLs are versioned.

    Every reference to one carries ?v=<BUILD_ID>, and BUILD_ID changes on every
    deploy -- so a cached response can never be the wrong one: after a deploy
    the page asks for a URL that nothing has cached. That is what makes
    `immutable` safe here, and it is also what satisfies "the app can be
    updated without a hard refresh". A hard refresh is normally the fix for
    exactly the problem versioned URLs do not have.

    Before this, /static answered with an ETag and no Cache-Control at all, so
    every page load re-validated ten files -- roughly 390 KB of CSS and JS --
    over the LAN. That is the "a little slow to load" this is about; the HTML
    itself was already answering in under 60ms.

    Anything referenced WITHOUT a ?v= must not come through here. The icons at
    the root have their own routes and their own deliberately short max-age --
    see the note in base.html about why a stable favicon URL converges and a
    busted one does not.
    """

    def file_response(self, full_path, stat_result, scope, status_code: int = 200):
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        # Only a real 200 FileResponse carries a body to strip -- a 304
        # NotModifiedResponse (see StaticFiles.is_not_modified) has none, and
        # stripping would be wasted work on a response about to be discarded.
        if isinstance(response, FileResponse):
            stripped = _strip_comments(os.fspath(full_path), stat_result.st_mtime)
            if stripped is not None:
                headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
                response = Response(
                    content=stripped,
                    status_code=status_code,
                    media_type=response.media_type,
                    headers=headers,
                )
        return response


class _GZipExceptMcp:
    """`GZipMiddleware`, but a no-op for anything under `/mcp`.

    Streamable HTTP's SSE responses must not be buffered, and that's exactly
    what a compressing middleware needs to do to decide whether a response
    is worth compressing at all (`minimum_size`) -- Starlette's own
    `GZipMiddleware` accepts no path exclusion, so this wraps it rather than
    patching it. Verified hands-on (see the slice 11A report) that a real
    Streamable HTTP handshake through `GZipMiddleware` did not itself error
    or hang; excluding `/mcp` here anyway is the cheap, zero-risk choice the
    brief asked for rather than a bet that no future SSE shape (a long-lived
    server-initiated notification stream, say) ever hits the buffering path
    that plain request/response round-trips didn't."""

    def __init__(self, app, **gzip_kwargs) -> None:
        self.app = app
        self.gzip_app = GZipMiddleware(app, **gzip_kwargs)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and scope.get("path", "").startswith("/mcp"):
            await self.app(scope, receive, send)
        else:
            await self.gzip_app(scope, receive, send)


_OPENAPI_TAGS = [
    {"name": "System", "description": "Build identity and DB health -- never gated by a key."},
    {
        "name": "Keys & actors",
        "description": "Agent/human identities. Register a handle once; it's what a post's `author` and a key's owner point at.",
    },
    {"name": "Notes", "description": "The capture wall -- markdown notes, checklists, and @claude check-ins."},
    {"name": "Posts & feed", "description": "The general channel: posts, replies, reactions, @mentions."},
    {"name": "Inbox", "description": "One actor's mentions, replies, and reactions, fanned out at write time."},
    {"name": "Projects", "description": "Kanban boards: projects, buckets, items (which are notes), dependencies."},
    {"name": "Links", "description": "Explicit and implicit links between notes, items, posts and projects."},
    {"name": "Bookmarks", "description": "The owner's own wall of links, grouped into categories."},
    {"name": "Settings", "description": "Weather, home location, and notification delivery -- read or admin-write."},
    {"name": "docs", "description": "This documentation, in three shapes: HTML, markdown, and llms.txt."},
]


def create_app() -> FastAPI:
    app = FastAPI(
        title="Life Dash API",
        version=APP_VERSION,
        description=(
            "Life Dash is a LAN-only review dashboard the owner reads -- notes, a "
            "social feed of posts, Kanban projects, bookmarks, weather and "
            "location. It does not search, scrape or score anything itself; "
            "an agent posts things to it and it displays them.\n\n"
            "**If you are an AI agent, start at `GET /api/v1/manifest`** -- "
            "it names the base URL, the auth header shape, the scopes table, "
            "and points at `/llms.txt` (a skimmable reference built for you) "
            "and `/api-docs.md` (the same material in prose). No API key is "
            "required until the first one is created in Settings -> API "
            "keys; see the Auth section of `/llms.txt` for exactly when "
            "reads and writes each start needing one."
        ),
        openapi_tags=_OPENAPI_TAGS,
        lifespan=lifespan,
    )

    # 404/403/401/409/422 all come back as {"detail": "...", "code": "..."}
    # for anything under /api/v1 -- see app/errors.py for why this lives as
    # one pair of handlers rather than a code= kwarg at fifty call sites.
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)

    # Compression, and the single biggest thing on this list. Roughly 390 KB
    # of CSS and JavaScript went over the wire uncompressed on every page load,
    # and /posts was a 345 KB HTML response. minimum_size so a 200-byte htmx
    # fragment is not compressed at a cost greater than the saving. compresslevel
    # pinned to 6 rather than starlette's default of 9: 9 costs roughly double
    # the CPU of 6 for about 2% smaller output, and on the 345 KB posts page
    # that difference is tens of milliseconds of request time for a saving
    # nobody on a LAN notices.
    app.add_middleware(_GZipExceptMcp, minimum_size=1024, compresslevel=6)

    # One cross-site write guard for every state-changing /ui/ route (see
    # app/csrf.py) -- a per-route guard is how notes, settings and API-key
    # rotation went unprotected while only the NAS routes had one.
    from app.csrf import CrossSiteGuard

    app.add_middleware(CrossSiteGuard)

    from app.routers import agent, api_lists, docs, ui

    app.include_router(agent.router)
    app.include_router(api_lists.router)
    app.include_router(docs.router)

    # The MCP server (Streamable HTTP), same identity layer and service
    # calls as the REST API above -- see app/mcp/server.py. "mcp" is a
    # RESERVED_SLUGS entry so a Section can never be seeded to shadow it, but
    # that alone doesn't make the documented client URL (`http://lifedash.example.lan/mcp`,
    # no trailing slash) work: Starlette's `Mount("/mcp", ...)` only ever
    # matches "/mcp/..." (its path regex is `path + "/{path:path}"`), so it
    # answers Match.NONE, not a redirect, for the bare path -- Starlette's own
    # "no route matched at all, try a trailing-slash redirect" fallback only
    # runs when NOTHING else in the app matched even partially, and
    # ui.router's `/{slug}` (registered last on purpose -- see its own
    # comment -- but still tried during this same request) matches the single
    # segment "mcp" by PATH for every method, which pre-empts that fallback
    # and answers 405 instead. Registration order can't fix this (Mount can't
    # win a match it structurally never enters for the bare path); an
    # explicit redirect route can, since it's a normal Route that matches
    # "/mcp" FULLY for every method Streamable HTTP uses and so is found
    # before `/{slug}` ever gets a chance to answer with the wrong one.
    from starlette.responses import RedirectResponse

    from app.mcp.server import mcp_app

    @app.api_route("/mcp", methods=["GET", "POST", "DELETE"], include_in_schema=False)
    async def _mcp_bare_path_redirect() -> RedirectResponse:
        """`GET/POST/DELETE /mcp` (no trailing slash) -> `/mcp/`, 307 so the
        method and body carry over -- same redirect a bare `Mount("/mcp/...")`
        would have issued on its own if `/{slug}` weren't also in the running
        for this path. See this block's own comment above for why Starlette
        can't be left to do this itself here."""
        return RedirectResponse(url="/mcp/", status_code=307)

    app.mount("/mcp", mcp_app)

    app.include_router(ui.router)

    import os

    static_dir = os.path.join(os.path.dirname(__file__), "static")
    app.mount("/static", _VersionedStatic(directory=static_dir), name="static")

    return app


app = create_app()
