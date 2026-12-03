"""Human-facing UI. Server-rendered Jinja2 + HTMX fragments, no client build step."""

from __future__ import annotations

import io
import json
import logging
import os
import random
import re
import zipfile

from dataclasses import replace
from datetime import date, datetime, timedelta
from html import escape
from typing import Any, Iterator
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import (
    FileResponse,
    PlainTextResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from sqlalchemy import String, func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import HOME_LABEL_PLACEHOLDER, settings
from app.db import get_session
from app.util import content_disposition, ensure_utc, local_today, slugify
from app.models import (
    Actor,
    ApiKey,
    Bucket,
    ItemDependency,
    KVSetting,
    ListBoard,
    ListItem,
    ListSection,
    Note,
    NoteAsset,
    NoteRevision,
    Post,
    Project,
    ProjectItem,
    Section,
    utcnow,
)
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import bookmarks as bookmarks_svc
from app.services import collab as collab_svc
from app.services import device as device_svc
from app.services import files as files_svc
from app.services import link_preview
from app.services import links as links_svc
from app.services import list_categories
from app.services import lists as lists_svc
from app.services import markdown as md_svc
from app.services import nas
from app.services import unzip as unzip_svc
from app.services import location as location_svc
from app.services import notes as notes_svc
from app.services import posts as posts_svc
from app.services import projects as projects_svc
from app.services import recent as recent_svc
from app.services import weather as weather_svc
from app.services.geo import home_coords, home_coords_set
from app.services.overview import (
    mark_all_seen,
    mark_section_seen,
    move_section,
    reorder_sections,
    ordered_sections,
)
from app.templating import templates

router = APIRouter(tags=["ui"])

log = logging.getLogger("lifedash.ui")

# Per-device, written by files.js rather than posted: flipping a view isn't
# worth a round trip, and the SERVER reads it so the first paint is already in
# the right mode. localStorage would paint grid and snap to list a frame later,
# on every single load.
FILES_VIEW_COOKIE = "lifedash_files_view"

# Same pattern, one step further: a sort click DOES need a round trip -- the
# order comes from the service layer, not from CSS -- but the DEFAULT still
# comes from a cookie files.js writes, so a rename, a move, an upload refresh
# or a plain folder click (none of which pass ?sort= at all) all land back on
# whatever was last chosen instead of silently resetting to "Name". Only the
# sort chips themselves ever pass ?sort=&dir= explicitly, to ask for a
# specific change; everything else free-rides on the cookie.
FILES_SORT_COOKIE = "lifedash_files_sort"
FILES_SORT_KEYS = nas.SORT_KEYS
FILES_SORT_DIRS = nas.SORT_DIRS
FILES_SORT_LABELS = {"name": "Name", "mtime": "Modified", "size": "Size"}

# Same split again for the notes wall's own sort toggle ("Date" / "My order" /
# "Updated", notes_body.html): an explicit ?order= (a chip click) wins, else
# the cookie notes.js wrote last, else "date" -- see _resolve_note_order
# below. "Updated" folds its own direction into the value itself
# ("updated"/"updated_asc") rather than a separate ?dir= the way the files
# sort does: it is the one chip here that toggles, and a single value the
# chip's own href can flip keeps _resolve_note_order's "one cookie, one
# string" shape instead of growing a second cookie for one control.
NOTE_ORDER_COOKIE = "lifedash_note_order"
NOTE_ORDER_VALUES = ("date", "custom", "updated", "updated_asc")
# The direction a key opens in on its FIRST click. Name reads top-down asc by
# habit; Modified and Size read far more naturally newest/largest first --
# the same "Newest"/"Largest" framing the old client-only sort dropdown used.
FILES_SORT_DEFAULT_DIR = {"name": "asc", "mtime": "desc", "size": "desc"}

# 1MiB read chunks, and a ceiling chosen for the CONTAINER's disk rather than
# the NAS's: Starlette spools an UploadFile to local disk once it passes ~1MB,
# before this app sees a byte of it.
UPLOAD_CHUNK = 1024 * 1024
MAX_NAS_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024

# Unlike MAX_NAS_UPLOAD_BYTES, this is not protecting a real resource -- the
# zip route streams straight through (see _stream_zip_entries below), so there
# is no temp file on this app's own disk for a big selection to fill any more.
# What is left is a formality: a selection this large is a job for the NAS
# itself, not a browser tab that has to stay open for it, so the number is
# generous rather than tight. Checked against the SUM of the selection's
# stat()ted sizes before a single byte is read, so the refusal is instant
# rather than discovered partway through streaming a response the browser
# already started saving.
MAX_ZIP_SELECTION_BYTES = 1000 * 1024 * 1024 * 1024


# ---------------------------------------------------------------------- shell


def _badges(
    session: Session, hidden_note_tags: list[str] | None = None,
    request: Request | None = None,
) -> dict[str, int]:
    """Every sidebar badge in one map, keyed off section SLUG (nav_list.html
    reads `badges.get(s.slug, 0)`, and "posts" is both this app's section
    slug and Post's own kind).

    Posts is the one section that counts unread things: how many of the CURRENT actor's
    inbox items (mentions, replies, reactions) are still unseen -- whoever
    this device is assigned to (actors_svc.current), the owner when it isn't --
    with the same hidden-tags courtesy the wall itself extends (see
    posts_svc.unseen_count). `request` is what names the device; None (a
    render with no browser behind it) counts the owner's inbox as before.

    Notes deliberately has no badge: a wall you write yourself is never unread,
    and a count next to it would only ever be a count of your own typing.
    """
    # Projects' own badge -- overdue cards across every board, hidden-tags
    # aware like every other reader in services/projects.py. Not gated on
    # `owner is not None`: unlike Posts' unread count, which is an inbox that
    # only exists once the owner does, a due date is nobody's inbox -- it moves
    # for any install, agent-only or not.
    badges: dict[str, int] = {}
    overdue_count = len(projects_svc.overdue(session, hidden_tags=set(hidden_note_tags or [])))
    if overdue_count:
        badges["projects"] = overdue_count

    me = actors_svc.current(session, request)
    if me is None:
        return badges
    badges["posts"] = posts_svc.unseen_count(session, me, hidden_note_tags)
    return badges


def _sidebar_context(session: Session, request: Request | None = None) -> dict[str, Any]:
    # Section.hidden is Menu options' Show checkbox, and it is GLOBAL: it
    # answers "does anyone see this" the same way `enabled` does, not "does
    # this browser see this" -- see app/models.py::Section.hidden for the
    # reversal this was from (a per-device cookie flag) and why. Settings and
    # the overview row can never carry it (enforced in
    # ui_toggle_menu_visibility), so neither ever needs a special case here.
    sections = list(
        session.scalars(
            select(Section)
            .where(Section.enabled.is_(True), Section.hidden.is_(False))
            .order_by(Section.sort_order)
        ).all()
    )

    # Per-device view: this browser's own cookie ALSO decides which sections it
    # shows, on top of the global hide above. This used to be the Show
    # checkbox's only effect; now the checkbox writes Section.hidden instead
    # and nothing in the UI writes this cookie's `hidden_sections` field any
    # more (see settings.html's "This device" panel), but the read side stays
    # exactly as it was -- a cookie set some other way (an older build, a
    # hand-crafted request) still hides on this device, and it still stacks
    # with the global hide rather than replacing it. Filtered here rather than
    # in each template because every page builds its nav from this list -- and
    # the Dashboard composes its panels from it too, so hiding a section hides
    # its panel without a second rule to keep in sync.
    view = _device_view(request)
    hidden = set(view["hidden_sections"])
    if hidden:
        sections = [s for s in sections if s.slug not in hidden]

    # Files earns a row in the rail only once there is somewhere for it to
    # point: a NAS-less install has nothing behind the link but the page's own
    # "no NAS set up yet" empty state, and a menu item to a page that only
    # ever says "go to Settings first" is a dead end wearing a nav icon. This
    # reads the stored config, never dials the NAS -- settings_view() is a
    # KVSetting lookup, the same cost as any other row in this function, and
    # a nav rail is not where a probe of a sleeping box belongs. The /files
    # page itself stays reachable by URL regardless (deep links, Settings'
    # own "go to Files" flow), and Settings keeps its NAS panel unconditionally
    # -- this only hides the SIDEBAR row.
    if not files_svc.settings_view(session)["configured"]:
        sections = [s for s in sections if s.kind != "files"]

    badges = _badges(session, view["hidden_note_tags"], request)

    # Weather auto-promotes to the top of the sidebar once a storm's assessed
    # threat clears the configured level. This calls the weather service on
    # every full-page render, which is fine: it's cache-backed (900s/300s TTL),
    # so almost every call is a DB read, not a live NHC/NWS fetch. The full
    # assessment is exposed too so overview()/section_page() can render the
    # daily-forecast strip and storm banner from THIS call rather than
    # fetching weather a second time per page load.
    pinned_slug = None
    # Safe fallback shape if the fetch fails entirely -- templates read
    # weather_assessment.available/.storms/.daily_forecast unconditionally, so
    # this must never be a bare None or every page (not just Weather) breaks.
    weather_assessment: dict[str, Any] = {
        "available": False, "stale": True, "storms": [],
        "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": []},
        "overall_threat": "none", "promote": False,
        "daily_forecast": {"available": False},
        # Absent fetched_at renders no cache badge at all (weather_cache_
        # badge.html's own guard) rather than a "cached · fetched — ago"
        # that names nothing -- this shape is what a total service failure
        # looks like, and there is no row to report on.
        "cache": {"fetched_at": None, "ttl_s": None, "expired": True},
    }
    try:
        weather_assessment = weather_svc.get_weather_assessment(session)
        session.commit()
        if weather_assessment.get("promote"):
            pinned_slug = "weather"
    except Exception:  # noqa: BLE001 -- sidebar must render even if weather can't
        session.rollback()

    if pinned_slug:
        sections.sort(key=lambda s: (s.slug != pinned_slug, s.sort_order))

    home_label_row = session.get(KVSetting, "home_label")
    home_label = home_label_row.value if home_label_row else ""
    home_label_unset = (not home_label) or home_label == HOME_LABEL_PLACEHOLDER

    return {
        "nav_sections": sections,
        "badges": badges,
        "pinned_slug": pinned_slug,
        "weather_assessment": weather_assessment,
        "home_label": home_label,
        # True for the seeded placeholder AND a genuinely blank value -- both
        # mean "nobody has told this dashboard where home is yet", which the
        # weather hero (and the homepage weather card) show as a hint to go
        # set it rather than printing either string as if it were a place.
        "home_label_unset": home_label_unset,
        # Same fact under the name the weather partials written the same
        # night use; keep both until one of them is renamed.
        "home_label_placeholder": home_label_unset,
        # Slice 10F: home_label_unset alone can't tell "nobody has ever
        # touched Settings -> Location" from "a real, deliberately-chosen
        # location whose label was simply never typed in" -- both leave the
        # label at its seeded placeholder, but the coordinates only stay at
        # THEIR seeded default in the first case (see
        # geo.py::home_coords_set's own docstring for why a KVSetting row
        # existing is not itself proof of that). One flag, computed once
        # here, feeds the one shared macro (partials/location_hint.html)
        # that all three renderers (overview.html's Weather card,
        # weather_hero.html, daily_forecast_strip.html) import, so the
        # wording lives in exactly one place:
        #   "unset"   -- no coordinates ever set -> "Location not set..."
        #   "unnamed" -- coordinates set, label still the placeholder ->
        #                "Unnamed location..."
        #   "named"   -- render home_label itself; the macro has nothing to
        #                say for this state.
        "home_location_state": (
            "named" if not home_label_unset
            else "unnamed" if home_coords_set(session)
            else "unset"
        ),
        "device_view": view,
        "device_view_active": device_svc.is_active(view),
    }


def _int_or(raw: str, default: int) -> int:
    """A query int that tolerates being sent EMPTY. FastAPI answers 422 to
    `?limit=` against an `int` parameter rather than falling back to the
    default, and nothing in a browser ever shows anyone that 422 -- the page
    just stops refreshing (tests/test_phase167_empty_query_flags.py has the
    two releases this cost). Declare the parameter `str` and parse it here."""
    try:
        return int(raw) if raw.strip() else default
    except ValueError:
        return default


def _post_redirect(request: Request, url: str) -> Any:
    """"Reload the page you're on" -- as a 303 normally, as HX-Redirect for htmx.

    Every write control in this app posts over htmx now, because a real <form>
    submission from a page served over plain HTTP makes the browser interrupt
    with "the information you're about to submit is not secure" before it will
    send anything. htmx uses XHR, which draws no such warning; HX-Redirect then
    gives the same full-page reload the 303 always gave, so the pages that
    deliberately reload instead of swapping fragments still do.
    """
    if request.headers.get("HX-Request") == "true":
        return Response(status_code=204, headers={"HX-Redirect": url})
    return RedirectResponse(url=url, status_code=303)


def _render(
    request: Request, session: Session, template: str, ctx: dict,
    sidebar_ctx: dict[str, Any] | None = None,
) -> Any:
    # Callers that already computed _sidebar_context themselves (e.g. the
    # weather page, which needs the same assessment for its own content) pass
    # it in rather than triggering a second weather-service call per request.
    base = sidebar_ctx if sidebar_ctx is not None else _sidebar_context(session, request)
    base = dict(base)
    base.update(ctx)
    # Device name is needed in the base template for the presence meta tag, so
    # extract it from device_view and pass it separately. Presence in JS on
    # every page needs to know which browser has a note open.
    device_view = base.get("device_view", {})
    device_name = device_view.get("name", "")

    # Named on first sight so presence never shows a placeholder. If the device
    # has no name yet, draw one from DEFAULT_NAMES and persist it immediately
    # in the response so every surface -- including collab's meta tag -- agrees
    # on who this device is from the first page load.
    response_needs_cookie = False
    if not device_name and request:
        device_name = random.choice(device_svc.DEFAULT_NAMES)
        response_needs_cookie = True

    base["device_name"] = device_name
    response = templates.TemplateResponse(request, template, base)

    # Persist the random name if we just assigned one. Use the same cookie
    # parameters as the device settings route to avoid forking the cookie.
    if response_needs_cookie and request:
        hidden_sections = device_view.get("hidden_sections", [])
        hidden_note_tags = device_view.get("hidden_note_tags", [])
        payload = device_svc.serialize_view(device_view, name=device_name)
        response.set_cookie(
            device_svc.COOKIE_NAME, payload,
            max_age=device_svc.COOKIE_MAX_AGE, path="/", samesite="lax",
        )

    return response


# -------------------------------------------------------------------- overview


def _home_visible_kinds(session: Session, request: Request) -> set[str]:
    """The section kinds this device can see -- the same enabled / not-hidden /
    not-hidden-on-this-device rule _sidebar_context applies, without its
    weather call, so the feed's 60s poll stays cheap. A hidden Lists section
    must not leak its boards onto the front page."""
    hidden = set(_device_view(request)["hidden_sections"])
    return {
        s.kind for s in session.scalars(
            select(Section).where(Section.enabled.is_(True), Section.hidden.is_(False))
        ).all()
        if s.slug not in hidden
    }


def _touch_recent(session: Session, request: Request, kind: str, ref_id: int | None) -> None:
    """Record that the actor this device acts as just opened an item (the
    homepage feed's ordering). Never raises: see recent_svc.touch_safe."""
    actor = None
    try:
        actor = actors_svc.current(session, request)
    except Exception:  # noqa: BLE001
        log.warning("recent: could not resolve the acting actor", exc_info=True)
    recent_svc.touch_safe(session, kind, ref_id, actor.id if actor is not None else None)


def _home_feed(session: Session, request: Request, kinds: set[str]) -> list[dict[str, Any]]:
    """The homepage feed's rows -- one source of truth for overview() and its
    own poll (/ui/home/feed) so the two can never disagree about which items
    this device may see. Notes and posts honour this device's hidden tags."""
    actor = actors_svc.current(session, request)
    return recent_svc.feed(
        session, hidden_tags=_device_view(request)["hidden_note_tags"], kinds=kinds,
        actor_id=actor.id if actor is not None else None,
    )


@router.get("/")
def overview(request: Request, session: Session = Depends(get_session)):
    """The homepage: a scrollable feed of notes, posts, projects and lists in
    last-opened order on the left (two thirds), weather and starred bookmarks
    on the right (one third); stacked on a phone.

    No block may take the page down. Every one below degrades to its own empty
    state -- the same contract the weather service has always had.
    """
    sidebar_ctx = _sidebar_context(session, request)
    sections = {s.kind: s for s in sidebar_ctx["nav_sections"]}

    ctx: dict[str, Any] = {
        "sections": sections,
        "weather": sidebar_ctx["weather_assessment"],
        "starred_bookmarks": [],
        "recent_bookmarks_count": 0,
        "feed": [],
    }

    if "bookmarks" in sections:
        try:
            ctx["starred_bookmarks"] = bookmarks_svc.starred(session)
            ctx["recent_bookmarks_count"] = bookmarks_svc.count_recent(session)
        except Exception:  # noqa: BLE001
            log.warning("home: bookmarks card unavailable", exc_info=True)

    try:
        ctx["feed"] = _home_feed(session, request, set(sections))
    except Exception:  # noqa: BLE001
        log.warning("home: feed unavailable", exc_info=True)

    return _render(request, session, "overview.html", ctx, sidebar_ctx=sidebar_ctx)


@router.get("/ui/home/feed")
def ui_home_feed(request: Request, session: Session = Depends(get_session)):
    """Polled every 60s from Overview -- the feed's own re-poll, so something
    opened or filed on another device reaches the front page without a reload.
    Same degrade-quietly contract as overview(): a failure answers an empty
    feed rather than 500ing a poll nobody is watching for an error."""
    feed: list[dict[str, Any]] = []
    try:
        feed = _home_feed(session, request, _home_visible_kinds(session, request))
    except Exception:  # noqa: BLE001
        log.warning("home: feed poll unavailable", exc_info=True)
    return templates.TemplateResponse(request, "partials/home_feed.html", {"feed": feed})


@router.post("/ui/recent/touch")
def ui_recent_touch(
    request: Request, kind: str = Form(""), ref_id: str = Form(""),
    session: Session = Depends(get_session),
):
    """Record an open from the browser. Only for opens the server cannot see by
    itself; today every open is recorded server-side (the note modal's own
    route, /notes?note=, /posts?post=, /projects?project=, /lists?board=), so
    this exists for a future client-side open path. Never an error to the
    caller: a bad kind or id is a 204 that records nothing."""
    ref = _int_or(ref_id, 0)
    if kind in recent_svc.KINDS and ref:
        _touch_recent(session, request, kind, ref)
    return Response(status_code=204)


@router.post("/ui/overview/mark-all-seen")
def ui_mark_all_seen(request: Request, session: Session = Depends(get_session)):
    n = mark_all_seen(session)
    session.commit()
    ctx = _sidebar_context(session, request)
    ctx["marked"] = n
    return templates.TemplateResponse(request, "partials/_sidebar_oob.html", ctx)


@router.get("/ui/search")
def ui_global_search(
    request: Request, q: str = "", kind: str = "", format: str = "",
    session: Session = Depends(get_session),
):
    return global_search(request, session, q=q, kind=kind, format=format)


def global_search(
    request: Request | None, session: Session, *, q: str = "", kind: str = "",
    format: str = "", skip_files: bool = False,
):
    """The homepage's one search box, fanned out over the three that already
    existed -- Notes has a search box, Posts has a search box, Bookmarks has a
    filter box, and none of them will tell you "where did I see X" without
    already knowing which page to check. This route is the missing fourth: a
    thin read over the three services' own search functions, each already
    capped and ordered for its own page, grouped by kind for one result list.

    Every hit's text -- a note or post's title/body, a bookmark's name/url/info
    -- is something the owner or an agent wrote, and q itself is typed by whoever is
    at the box. None of it is trusted markup: search_results.html renders it
    all through ordinary Jinja autoescape, same as every other page in this
    app, never `| safe`.

    `kind=notes&format=json` is the SAME notes search, answered as data
    instead of a rendered fragment -- for the editor's "Link to..." picker
    (notes.js), which wants an {id, title} to build its own anchor from
    rather than a server-rendered result row it would have to scrape apart.
    Still gated by this device's hidden-tags rule below: a note this browser
    hides from the wall is a note this picker should not be offering to link
    into some other note either.

    `kind=all&format=json` is the command palette's (palette.js) one request
    per keystroke -- notes, posts and bookmarks together as
    `[{kind, id, title, url}]`, ordered notes-then-posts-then-bookmarks, each
    with a URL the palette can navigate to directly rather than having to know
    each kind's own link shape. An INFO bookmark (no `url`, click-to-copy on
    every other surface this box appears on) is left out here rather than
    given a fake URL: the palette's contract is "Enter goes somewhere", and a
    copy-to-clipboard action is a different verb hiding behind the same key.
    The app's own fixed pages (Home, Notes, Posts, ...) are NOT in this
    response -- they are a short constant list with nothing to search server
    side, so palette.js keeps its own copy and filters it locally, the same
    division notes.js's LINK_PAGES already draws for the "Link to..." picker.

    `kind=link&format=json` (Slice 13A) is `kind=all` minus bookmarks and
    files: notes.js's "Link to..." picker used to ask for `kind=all` itself
    (same request as the palette above), which meant every keystroke there
    paid for the NAS walk a few lines down even though the picker's own
    renderer never had a "file" (or bookmark) group to put a hit in. It now
    asks for this instead -- same note/item/post/project rows, none of the
    NAS cost. See that walk's own comment for why `kind=all` keeps paying
    it and this one doesn't.
    """
    q = (q or "").strip()
    if not q:
        # Clears the results box rather than showing "nothing matches" for an
        # empty query -- an empty box is the box's resting state, not a search
        # that came back empty.
        return JSONResponse([]) if format == "json" else HTMLResponse("")

    # The same per-device courtesy the wall extends: a note tagged with
    # something this browser hides stays hidden HERE too. Search results are a
    # wall-shaped surface on the same screen, and the setting's promise --
    # "out of sight on this device" -- is broken just as thoroughly by a
    # search hit as by a tile. Fetch a few extra so the trim doesn't leave
    # the group short, then cap.
    hidden = set(_device_view(request)["hidden_note_tags"])
    # shelved=None: "always in search" -- a note the owner put away is
    # off the wall but never off this box. See list_notes()'s own docstring.
    notes = notes_svc.list_notes(session, q=q, limit=8 + (8 if hidden else 0), shelved=None)
    if hidden:
        notes = [n for n in notes if not (hidden & set(n.tags or []))]
    notes = notes[:8]

    # A shelved note's title carries the marker right in the label, on every
    # surface this function hands one back to -- the JSON picker included --
    # rather than as a separate field only some of them would remember to
    # read. It is display text, built here, never written back into
    # Note.title itself.
    def _note_label(n: Note) -> str:
        title = n.title or ""
        return f"{title} (Archived)" if n.shelved else title

    if kind == "notes" and format == "json":
        return JSONResponse([{"id": n.id, "title": _note_label(n)} for n in notes])

    # Items are notes too (Note.kind="item", see services/projects.py's
    # module docstring) -- searched the same way, just off to the side of
    # the "notes" default the way the wall itself keeps them.
    items = notes_svc.list_notes(session, q=q, kind="item", limit=8 + (8 if hidden else 0))
    if hidden:
        items = [n for n in items if not (hidden & set(n.tags or []))]
    items = items[:8]

    if kind == "items" and format == "json":
        return JSONResponse([{"id": n.id, "title": n.title or ""} for n in items])

    # Same hidden-tags courtesy as notes above -- a post carrying a tag this
    # device hides is exactly as out of place in a search hit as a note is.
    posts = posts_svc.list_posts(session, q=q, limit=8, hidden_tags=list(hidden))
    bookmarks = bookmarks_svc.search(session, q, limit=8)

    # SQL LIKE on name/description, capped the same way notes/posts already
    # are (12E) -- this used to load EVERY non-archived project and filter in
    # Python, which was fine at "a handful of boards" but was also the thing
    # the picker below copy-pasted, so a slow search there was a slow search
    # here too the moment an install actually accumulated a few dozen.
    projects = projects_svc.list_projects(session, archived=False, q=q, limit=8)

    # Lists: a board hit by its own name, plus an item hit by ITS name --
    # neither has a service search function of its own (LISTS_INTERFACE.md
    # never asked for one), so this is the same plain SQL LIKE the projects
    # query above used before 12E gave it a real one, capped the same way.
    # Archived AND trashed boards are excluded, same courtesy
    # list_projects(archived=False) already extends above. Every row -- board
    # or item -- links to the board itself (`/lists?board=N`): there is no
    # item-level anchor on that page to jump to yet, the same "the board is
    # the destination" rule list_tile.html already follows for a plain board
    # hit.
    list_boards = list(session.scalars(
        select(ListBoard)
        .where(
            ListBoard.archived_at.is_(None), ListBoard.trashed_at.is_(None),
            ListBoard.name.ilike(f"%{q}%"),
        )
        .limit(8)
    ).all())
    list_item_rows = session.execute(
        select(ListItem, ListBoard.name)
        .join(ListBoard, ListItem.board_id == ListBoard.id)
        .where(
            ListBoard.archived_at.is_(None), ListBoard.trashed_at.is_(None),
            ListItem.name.ilike(f"%{q}%"),
        )
        .limit(8)
    ).all()
    list_hits: list[dict[str, Any]] = (
        [{"id": b.id, "board_id": b.id, "title": b.name, "board_name": None} for b in list_boards]
        + [
            {"id": item.id, "board_id": item.board_id, "title": item.name, "board_name": board_name}
            for item, board_name in list_item_rows
        ]
    )

    # Post hits: roots first (list_posts above), then a reply's own thread --
    # a hit inside a thread's own conversation was invisible to this box
    # entirely before this slice, since list_posts only ever looks at roots
    # (see its own roots_only default). `href` carries the reply's own
    # anchor; a root's is the plain thread-less permalink it always had.
    post_hits: list[dict[str, Any]] = [
        {
            "id": p.id, "title": p.title, "source": p.source,
            "snippet": md_svc.plain_text(p.body, 80), "href": f"/posts#post-{p.id}",
        }
        for p in posts
    ]
    remaining = max(0, 8 - len(post_hits))
    if remaining:
        for reply in posts_svc.search_replies(
            session, q=q, limit=remaining, hidden_tags=list(hidden),
        ):
            root = session.get(Post, reply.root_id) if reply.root_id else None
            root_title = (root.title if root and root.title else "Untitled")
            handle = reply.author.handle if reply.author else (reply.source or "someone")
            post_hits.append({
                "id": reply.root_id, "title": f"{root_title} › reply by @{handle}",
                "source": None, "snippet": md_svc.plain_text(reply.body, 80),
                "href": f"/posts?post={reply.root_id}#post-{reply.id}",
            })

    # Files: only when at least one NAS host is CONFIGURED -- reading that
    # config never dials the share (files_svc.apply_config just points the
    # NAS layer at whatever is stored; see its own docstring), so this check
    # costs nothing when Files was never set up. The walk itself does dial,
    # so any failure (share off, wrong password, a slow box past its own
    # budget) is swallowed exactly like a stale Recent listing would be --
    # the palette must never wait longer for Files than it would for Files
    # itself.
    #
    # `kind in ("", "all", "files")` is the allowlist: these are the only
    # kinds that can ever surface a file, so they are the only ones allowed
    # to pay for the walk. `notes`/`items`/`posts`/`bookmarks` all return
    # (or, for posts/bookmarks, will finish building their own response)
    # without ever reaching this line -- see the early returns above and
    # the plain (non-file) rows built below. `kind="link"` is the new one:
    # the editor's "Link to..." picker (notes.js's openLinkToPanel) used to
    # ask for `kind=all`, the exact same request the command palette makes,
    # which meant it paid for this walk on every keystroke even though
    # renderLinkToResults has no "file" group and never rendered a single
    # one of those hits (see its own comment: bookmarks and files are left
    # out of the picker on purpose). It now asks for `kind=link` instead --
    # same note/item/post/project rows, none of the NAS cost. `kind=all`
    # keeps searching Files, because the command palette's JSON contract
    # does still carry `{kind: "file", ...}` rows (Phase 5, kept on purpose
    # -- see this route's own "Do not" in BRIEF_13A) even though nothing
    # renders them yet; that request already tolerates the NAS's own
    # failure/latency swallow below, so it is not this slice's job to make
    # it any faster than "the NAS itself is faster".
    file_hits: list[dict[str, Any]] = []
    files_truncated = False
    # `skip_files`: the MCP search tool (app/mcp/tools_misc.py) never returns
    # NAS hits -- Files has no API scope -- so it must not pay for the walk.
    if not skip_files and kind in ("", "all", "files") and files_svc.apply_config(session):
        try:
            result = nas.find_by_name("", q, limit=8)
            files_truncated = result["truncated"]
            for entry in result["entries"]:
                file_hits.append({
                    "name": entry.name, "path": entry.rel_path, "is_dir": entry.is_dir,
                })
        except nas.NasError:
            pass

    if kind in ("all", "link") and format == "json":
        # `link` is `all` minus bookmarks and files: notes.js's "Link to..."
        # picker (openLinkToPanel/renderLinkToResults) groups only
        # note/item/post/project rows and was never going to render either
        # of those two anyway (see renderLinkToResults's own comment on
        # bookmarks), so it asks for this instead of `all` and never pays
        # for the NAS walk above -- see that block's own comment.
        rows = (
            [
                {"kind": "note", "id": n.id, "title": _note_label(n), "url": f"/notes?note={n.id}"}
                for n in notes
            ]
            + [
                {
                    "kind": "item", "id": n.id, "title": n.title or "",
                    "url": f"/projects?project={n.item.project_id}&item={n.id}" if n.item else f"/notes?note={n.id}",
                }
                for n in items
            ]
            + [
                {"kind": "project", "id": p.id, "title": p.name or "", "url": f"/projects?project={p.id}"}
                for p in projects
            ]
            + [
                {"kind": "post", "id": h["id"], "title": h["title"] or "", "url": h["href"]}
                for h in post_hits
            ]
        )
        if kind == "all":
            rows = rows + (
                [
                    {"kind": "bookmark", "id": b["id"], "title": b["name"], "url": b["url"]}
                    for b in bookmarks if b.get("url")
                ]
                + [
                    {"kind": "file", "title": f["name"], "url": f"/files?path={quote(f['path'])}"}
                    for f in file_hits[:8]
                ]
                + [
                    {"kind": "list", "id": h["id"], "title": h["title"], "url": f"/lists?board={h['board_id']}"}
                    for h in list_hits
                ]
            )
        return JSONResponse(rows)

    return templates.TemplateResponse(
        request, "partials/search_results.html",
        {
            "notes": [
                {
                    "id": n.id, "title": n.title, "snippet": md_svc.plain_text(n.body, 80),
                    "shelved": n.shelved,
                }
                for n in notes
            ],
            "posts": post_hits,
            "bookmarks": bookmarks,
            "files": file_hits,
            "files_truncated": files_truncated,
            "lists": list_hits,
            "q": q,
        },
    )


# ------------------------------------------------------------------- links
#
# The Linked panel (partials/linked_panel.html) and its two write routes.
# Loaded lazily (hx-get, hx-trigger="load") from the note editor's foot, the
# post thread view and the project header -- see BRIEF_4_links.md -- so
# opening any of those pages never waits on a link query it might not need.


def _link_panel_response(
    request: Request, session: Session, kind: str, id_: int,
) -> Any:
    hidden = set(_device_view(request)["hidden_note_tags"])
    groups = links_svc.linked(session, kind, id_, hidden_tags=hidden)
    # Re-normalised: the panel's own id (in its DOM id and every hx-vals a
    # button inside it carries) has to match what normalise() would call
    # this thing, or a note that just became an item would render a panel
    # addressed to a kind its own unlink buttons could never match again.
    norm = links_svc.normalise(session, kind, id_) or (kind, id_)
    # Slice 10D: "Mentioned, not linked" -- a no-op for a post or a project
    # panel (unlinked_mentions only ever answers for a note/item, see its
    # own docstring), so every other caller of this same response function
    # just always gets an empty third group.
    mentions = links_svc.unlinked_mentions(session, norm[0], norm[1], hidden_tags=hidden)
    return templates.TemplateResponse(
        request, "partials/linked_panel.html",
        {"link_kind": norm[0], "link_id": norm[1], "groups": groups, "mentions": mentions},
    )


@router.get("/ui/links/picker")
def ui_links_picker(
    request: Request, q: str = "", src_kind: str = "", src_id: str = "",
    session: Session = Depends(get_session),
):
    """Search hits for the Linked panel's own "+ Link to..." box -- the same
    per-kind search /ui/search?kind=all already runs, rendered as a row of
    buttons that each POST straight to /ui/links rather than as JSON, since
    this is the picker's own fragment and not the editor's (which has no DOM
    to swap a fragment into -- see notes.js's openLinkToPanel for that one).

    12E: projects are now filtered in SQL (projects_svc.list_projects' own
    `q`) instead of a full non-archived-project scan filtered in Python --
    the same fix /ui/search got, since this route used to copy-paste that
    exact loop. `keep()` no longer only excludes the source itself: a result
    already linked to/from the source (links_svc.existing_targets, one extra
    query, run only when src_kind/src_id name a real entity) is excluded too
    -- picking it again would just be re-confirming a link that already
    exists, which the panel above this box already shows.
    """
    src_id = _int_or(src_id, 0)
    q = (q or "").strip()
    results: list[dict[str, Any]] = []
    if q:
        hidden = set(_device_view(request)["hidden_note_tags"])
        src_norm = links_svc.normalise(session, src_kind, src_id) if src_kind else None
        already = links_svc.existing_targets(session, src_kind, src_id) if src_norm else set()

        def visible(rows: list[Note]) -> list[Note]:
            return [n for n in rows if not (hidden & set(n.tags or []))]

        # shelved=None: same "always in search" rule /ui/search follows above --
        # the Linked panel's own "+ Link to..." box must be able to point at a
        # note the owner put away just as well as one still on the wall.
        notes = visible(
            notes_svc.list_notes(session, q=q, limit=6 + (6 if hidden else 0), shelved=None)
        )[:5]
        items = visible(notes_svc.list_notes(session, q=q, kind="item", limit=6 + (6 if hidden else 0)))[:5]
        posts = posts_svc.list_posts(session, q=q, limit=5, hidden_tags=list(hidden))
        projects = projects_svc.list_projects(session, archived=False, q=q, limit=5)

        def keep(kind: str, id_: int) -> bool:
            if src_norm is not None and (kind, id_) == src_norm:
                return False
            return (kind, id_) not in already

        results = (
            [
                {
                    "kind": "note", "id": n.id,
                    "title": (n.title or f"note {n.id}") + (" (Archived)" if n.shelved else ""),
                }
                for n in notes if keep("note", n.id)
            ]
            + [{"kind": "item", "id": n.id, "title": n.title or f"item {n.id}"}
               for n in items if keep("item", n.id)]
            + [{"kind": "post", "id": p.id, "title": p.title or md_svc.plain_text(p.body, 60) or f"post {p.id}"}
               for p in posts if keep("post", p.id)]
            + [{"kind": "project", "id": p.id, "title": p.name or f"project {p.id}"}
               for p in projects if keep("project", p.id)]
        )
    return templates.TemplateResponse(
        request, "partials/link_picker_results.html",
        {"results": results, "q": q, "src_kind": src_kind, "src_id": src_id},
    )


@router.get("/ui/links/{kind}/{id}")
def ui_links_panel(
    kind: str, id: int, request: Request, session: Session = Depends(get_session),
):
    if kind not in links_svc.KINDS:
        raise HTTPException(404, "unknown kind")
    return _link_panel_response(request, session, kind, id)


@router.post("/ui/links")
def ui_create_link(
    request: Request, src_kind: str = Form(...), src_id: int = Form(...),
    dst_kind: str = Form(...), dst_id: int = Form(...),
    render: str = Form("panel"), tag: str = Form(""), author: str = Form(""),
    q: str = Form(""), thread: str = Form(""),
    session: Session = Depends(get_session),
):
    if src_kind not in links_svc.KINDS or dst_kind not in links_svc.KINDS:
        raise HTTPException(404, "unknown kind")
    links_svc.link(session, (src_kind, src_id), (dst_kind, dst_id), implicit=False)
    session.commit()
    return _link_write_response(
        request, session, src_kind=src_kind, src_id=src_id, render=render,
        tag=tag, author=author, q=q, thread=thread,
    )


@router.post("/ui/links/unlink")
def ui_unlink(
    request: Request, src_kind: str = Form(...), src_id: int = Form(...),
    dst_kind: str = Form(...), dst_id: int = Form(...),
    render: str = Form("panel"), tag: str = Form(""), author: str = Form(""),
    q: str = Form(""), thread: str = Form(""),
    session: Session = Depends(get_session),
):
    if src_kind not in links_svc.KINDS or dst_kind not in links_svc.KINDS:
        raise HTTPException(404, "unknown kind")
    links_svc.unlink(session, (src_kind, src_id), (dst_kind, dst_id))
    session.commit()
    return _link_write_response(
        request, session, src_kind=src_kind, src_id=src_id, render=render,
        tag=tag, author=author, q=q, thread=thread,
    )


def _link_write_response(
    request: Request, session: Session, *, src_kind: str, src_id: int, render: str,
    tag: str, author: str, q: str, thread: str,
) -> Any:
    """The response a link/unlink write re-renders: normally the SOURCE's own
    Linked panel (the ordinary case -- a note, post or project's own "+
    Link..."/"x" controls live right there in that panel already). A post's
    feed-card "Attach to project..." menu has no panel on screen to swap
    into, though -- see post_card.html -- so `render="post_card"` re-renders
    the whole card instead, the same "every write re-renders its own card"
    contract every other post action already keeps.
    """
    if render == "post_card" and src_kind == "post":
        post = session.get(Post, src_id)
        if post is None:
            raise HTTPException(404, "post not found")
        section = session.scalar(select(Section).where(Section.kind == "posts"))
        owner = actors_svc.current(session, request)
        ctx = _post_card_ctx(
            session, post, section, owner=owner, active_tag=tag, active_author=author,
            query=q, thread=bool(thread), request=request,
        )
        return templates.TemplateResponse(request, "partials/post_card.html", ctx)
    return _link_panel_response(request, session, src_kind, src_id)


def _device_view(request: Request | None) -> dict[str, list[str] | str]:
    """This browser's view preferences. Every surface that renders notes has to
    go through here -- the htmx path that re-renders the wall after a save was
    reading the unfiltered list, so hidden notes came back until a reload.
    """
    return device_svc.read(
        request.cookies.get(device_svc.COOKIE_NAME) if request else None
    )


def _device_name(request: Request | None) -> str | None:
    """This browser's display name, for attributing a NoteRevision to the
    device that wrote it (see models.py). None rather than "" -- an unnamed
    device's revisions belong in the nullable `device` column as NULL, not as
    an empty string a history row would render as a blank."""
    return _device_view(request).get("name") or None


def _resolve_note_order(request: Request | None, explicit: str | None) -> str:
    """"Date", "My order", or "Updated" (as "updated"/"updated_asc",
    see list_notes' own docstring for the direction split) -- an explicit
    ?order= (a click on one of the wall's own sort chips, or a pasted deep
    link) wins; otherwise the cookie notes.js wrote last; otherwise "date".
    Same split as _resolve_sort's own FILES_SORT_COOKIE handling above,
    threaded through _notes_response so a plain write (a pin, a save, a
    delete) that never mentions ?order= at all still re-renders the wall in
    whichever order the person was looking at.
    """
    if explicit in NOTE_ORDER_VALUES:
        return explicit
    cookie = request.cookies.get(NOTE_ORDER_COOKIE) if request else None
    return cookie if cookie in NOTE_ORDER_VALUES else "date"


def _resolve_posts_sort(request: Request | None, explicit: str | None) -> str:
    """"Hot", "New", or "Top" -- the feed's own sort chips (posts_body.html).
    An explicit ?sort= (a chip click, or a pasted deep link) wins; otherwise
    the `posts_sort` key of the lifedash_view cookie (see device.py); "new"
    if neither says anything. Read from `request` rather than threaded
    through every caller of _posts_context: a write route (react, reply, pin)
    carries no ?sort= of its own, so its only way to keep the page's current
    sort across its own re-render is the SAME cookie the feed page itself
    just wrote, not a value it would otherwise have to pass along on every
    hx-vals in the card."""
    if explicit in device_svc.POSTS_SORT_VALUES:
        return explicit
    stored = _device_view(request).get("posts_sort", "new")
    return stored if stored in device_svc.POSTS_SORT_VALUES else "new"


_BOARD_FILTER_KEYS = ("assignee", "priority", "tag", "due", "q")


def _resolve_board_filters(
    request: Request | None, project_id: int | None, explicit: dict[str, str | None],
) -> dict[str, str]:
    """The filter bar's own five values -- an explicit query param (a chip
    click, the text box, or a pasted deep link) wins the moment ANY of the
    five is present at all, even blank (the bar's own "Clear" link carries
    every key back as an empty string, which is how a clear tells this apart
    from a plain, filter-less page load); otherwise this device's last
    filter set for THIS board, from the board_filters key of the
    lifedash_view cookie (see device.py), keyed by project id so a filter
    set for one board never leaks onto another. Same "explicit wins, cookie
    is only the fallback" shape as _resolve_posts_sort above."""
    if any(explicit.get(key) is not None for key in _BOARD_FILTER_KEYS):
        return {key: v for key, v in explicit.items() if v}
    if project_id is None:
        return {}
    stored = _device_view(request).get("board_filters", {})
    return dict(stored.get(str(project_id), {}))


def _board_lanes(board_data: list[dict[str, Any]], group_by: str) -> list[dict[str, Any]] | None:
    """Reshapes board()'s own column list into swimlanes for the board
    template, entirely at the view layer -- services/projects.py's board()
    keeps answering the same "bucket -> items" shape it always has (agent.py
    and tests/test_phase111_projects_api.py both call it with no `group_by`
    of their own), and grouping is just a second pass over rows it already
    filtered and ordered.

    None for group_by == "none" (the common case -- the template renders the
    plain column strip exactly as before). Otherwise one lane per group VALUE
    actually present on the board (never one for every possible priority
    whether or not anything uses it -- an empty lane teaches nothing), each
    carrying the same per-bucket column shape board() itself returns so
    projects_board.html can reuse its own card-rendering macro unchanged
    inside every lane.

    Tag grouping is many-to-many -- an item with two tags appears in BOTH
    tags' lanes, which is exactly why the brief calls a tag lane "read-only
    for the lane change": moving a card between tag lanes cannot mean
    "remove the old tag, add the new one" without deciding which of an
    item's several tags that drag was even about.
    """
    if group_by not in ("priority", "assignee", "tag"):
        return None

    all_items = [it for col in board_data for it in col["items"]]

    if group_by == "priority":
        order = [p for p in ("urgent", "high", "med", "low", "none") if any(it["priority"] == p for it in all_items)]
        def _label(k: str) -> str:
            return "No priority" if k == "none" else k.capitalize()
        def _in_lane(it: dict[str, Any], k: str) -> bool:
            return it["priority"] == k
    elif group_by == "assignee":
        names = sorted({it["assignee"] for it in all_items if it["assignee"]})
        order = names + (["__unassigned__"] if any(not it["assignee"] for it in all_items) else [])
        def _label(k: str) -> str:
            return "Unassigned" if k == "__unassigned__" else f"@{k}"
        def _in_lane(it: dict[str, Any], k: str) -> bool:
            return (not it["assignee"]) if k == "__unassigned__" else it["assignee"] == k
    else:  # tag
        tags = sorted({t for it in all_items for t in it["tags"] if t != "files"})
        order = tags + (["__untagged__"] if any(not [t for t in it["tags"] if t != "files"] for it in all_items) else [])
        def _label(k: str) -> str:
            return "No tags" if k == "__untagged__" else f"#{k}"
        def _in_lane(it: dict[str, Any], k: str) -> bool:
            own = [t for t in it["tags"] if t != "files"]
            return (not own) if k == "__untagged__" else k in own

    lanes: list[dict[str, Any]] = []
    for key in order:
        columns = [
            {"bucket": col["bucket"], "items": [it for it in col["items"] if _in_lane(it, key)]}
            for col in board_data
        ]
        lanes.append({
            "key": key, "label": _label(key), "readonly": group_by == "tag",
            "columns": columns, "count": sum(len(c["items"]) for c in columns),
        })
    return lanes


def _notes_context(
    session: Session, section: Section, *, tag: str | None = None, q: str | None = None,
    hidden_tags: list[str] | None = None, archived: bool = False, shelf: bool = False,
    order: str = "date",
) -> dict[str, Any]:
    """The wall, minus anything this device is set to hide -- or, with
    ``archived=True``, the Trash: everything "deleted" in the last 30 days,
    each one restorable, none of it composed into or tagged from -- or, with
    ``shelf=True``, the Archive : everything the owner put away, none of
    it auto-purged, all of it still reachable from search.

    Filtered in Python after the query rather than in SQL: tags are a JSON array,
    the wall is bounded at a couple of hundred notes, and a NOT-LIKE per hidden
    tag is a lot of machinery for a list comprehension. Asking for a hidden tag
    explicitly still shows it -- the setting keeps a tag off the wall, it doesn't
    pretend the notes are gone. Applied to Trash and the Archive too, for the
    same reason: a device hiding #personal shouldn't reveal it just because the
    note is one undo away from gone for good, or sitting on the shelf instead.

    `archived` and `shelf` are never both true -- a note is in exactly one of
    live/shelved/trashed at a time (see Note.shelved's own docstring), and
    nothing in this app ever asks for both views at once.
    """
    # Neither Trash nor the Archive is ever in "My order" -- both orderings
    # are wall-only (see services/notes.py's module docstring) -- so either
    # view always reads as "date" regardless of what's in the cookie or the
    # URL a person happened to carry over from the live wall.
    effective_order = "date" if (archived or shelf) else order
    hidden = {t for t in (hidden_tags or [])}
    # `shelved` is meaningless for the Trash view (a trashed note is never
    # shelved -- see list_notes()'s own docstring), so that branch passes
    # None rather than reasoning about the interaction; the live wall wants
    # its own default (False, excluding the shelf), and the Archive view
    # wants only what's shelved.
    shelved_filter = True if shelf else (None if archived else False)
    notes = notes_svc.list_notes(
        session, tag=tag, q=q, archived=archived, shelved=shelved_filter, order=effective_order,
    )
    tags = notes_svc.all_tags(session)
    # Every tag currently on a note, unfiltered by this device's hide list --
    # hiding a tag from the wall is not the same as refusing to let you add it
    # to something you're writing right now.
    available_tags = [name for name, _ in tags]
    hidden_count = 0

    # "Asking for a hidden tag explicitly still shows it" means exactly the
    # hidden tag ITSELF -- filtering by #home must not become the side door
    # that reveals every #home note that also carries a hidden tag. So the
    # hide list stands down only when the selected tag is one of the hidden
    # ones; any other filter keeps it in force. (It used to stand down for
    # ANY tag filter, which read as deliberate and was just a leak.)
    if hidden and (not tag or notes_svc.clean_tag(tag) not in hidden):
        kept = [n for n in notes if not (hidden & set(n.tags or []))]
        hidden_count = len(notes) - len(kept)
        notes = kept
        tags = [(name, count) for name, count in tags if name not in hidden]

    return {
        "section": section,
        "notes": notes,
        "tags": tags,
        "available_tags": available_tags,
        "active_tag": notes_svc.clean_tag(tag) if tag else "",
        "query": q or "",
        "archived_view": archived,
        "shelf_view": shelf,
        # The sort toggle's own state -- see notes_body.html's chips and
        # note_tile.html's `draggable`, which is only ever present when this
        # reads "custom".
        "order": effective_order,
        # Both counts computed only on the live wall -- neither Trash nor the
        # Archive needs to know the other's size, and the wall's own header
        # (section_notes.html) is the only place either number is shown.
        "archived_count": notes_svc.count_archived(session) if not archived and not shelf else 0,
        "shelved_count": notes_svc.count_shelved(session) if not archived and not shelf else 0,
        "hidden_by_device": hidden_count,
        "hidden_tags": sorted(hidden),
        # Removed attachments, shown in the Trash view beside trashed notes:
        # a file deleted from a note that was NOT deleted had nowhere to appear
        # before, which made it look permanently gone the moment it was removed.
        # The Archive never has these -- nothing shelved ever loses a file.
        "trashed_assets": notes_svc.trashed_assets(session) if archived else [],
        "retention_days": notes_svc.retention_days(session),
    }


# How many posts the PAGE renders before it offers to go on. The API keeps its
# own, larger default: an agent asking for posts is not a phone rendering them.
#
# Every post rendered in full, two hundred at a time, made /posts a 345 KB HTML
# response -- by a wide margin the biggest thing this app sends anybody.
POSTS_PER_PAGE = 50

# Every pulse route (10B) answers with this -- each is polled every 10s by
# every open tab, and a shared cache in front of it (a browser's own
# heuristic cache, a corporate proxy) answering a stale "nothing changed"
# from its own cache is a badge that stops moving and a wall that stops
# noticing new posts, silently, on whatever device happened to cache it
# first. `no-store` (not just `no-cache`) because there is genuinely nothing
# here worth even a conditional re-fetch: the whole POINT of the poll is "ask
# again in 10s regardless."
_PULSE_HEADERS = {"Cache-Control": "no-store"}


def _posts_context(
    session: Session, section: Section, request: Request, *, tag: str | None = None,
    q: str | None = None, archived: bool = False, limit: int = POSTS_PER_PAGE,
    author: str | None = None, mentions: bool = False, unread: bool = False,
    sort: str | None = None, compose_open: bool = False,
    compose_tags: list[str] | None = None,
) -> dict[str, Any]:
    device_view = _device_view(request)
    hidden_tags = device_view["hidden_note_tags"]
    # Passed to the templates as `owner` -- post_card.html and
    # post_composer.html read that name for "is this MY post" and the
    # composer avatar -- but it is whoever this device acts as
    # (actors_svc.current), which is the owner only for an unassigned device.
    owner = actors_svc.current(session, request)
    # `sort` is the raw ?sort= a caller passed (or None for a write route that
    # never carries one) -- resolved here, not by every caller, so a react()/
    # reply()/pin() re-render keeps whatever this device is currently sorted
    # by without threading it through every one of those routes' own forms.
    active_sort = _resolve_posts_sort(request, sort)

    # Mentions/Unread are views onto the INBOX, not the ordinary tag/author/q
    # filters above them -- they start from a set of root ids gathered by
    # posts_svc.mentioned_root_ids/unread_root_ids and only fall back to the
    # plain feed when there is no owner actor to own an inbox at all (a
    # database bootstrap() never touched -- see actors_svc.owner's own note).
    if mentions and owner is not None:
        all_ids = posts_svc.mentioned_root_ids(session, owner)
        found_all = posts_svc.list_by_ids(session, all_ids, hidden_tags=hidden_tags)
    elif unread and owner is not None:
        all_ids = posts_svc.unread_root_ids(session, owner)
        found_all = posts_svc.list_by_ids(session, all_ids, hidden_tags=hidden_tags)
    else:
        mentions = unread = False
        # One more than asked for, which is how the page knows whether there
        # is anything behind it without a second COUNT query.
        found_all = posts_svc.list_posts(
            session, archived=archived, tag=tag, q=q, author=author,
            hidden_tags=hidden_tags, limit=limit + 1, sort=active_sort,
        )
    more = len(found_all) > limit
    posts_shown = found_all[:limit]
    active_tag = notes_svc.clean_tag(tag) if tag else ""
    active_author = actors_svc.clean_handle(author) if author else ""

    # Everything below is ONE query apiece for the WHOLE page rather than one
    # per card -- _post_card_ctx used to run reaction_counts/my_reactions/
    # thread()/list_projects itself, each call scoped to a single post, which
    # made a 50-card page cost 50x each of them. Batched here and threaded
    # down as plain dicts/lists so _post_card_ctx can index into them instead
    # of asking the database again.
    root_ids = [p.id for p in posts_shown]
    replies_by_root = posts_svc.replies_preview_for(session, root_ids)
    reaction_ids = list(root_ids)
    for previews in replies_by_root.values():
        reaction_ids.extend(r.id for r in previews)
    reaction_counts_by_id = posts_svc.reaction_counts(session, reaction_ids)
    my_reactions_by_id = posts_svc.my_reactions(session, owner, reaction_ids) if owner else {}
    # The card's own "Attach to project..." menu (see _post_card_ctx's own
    # comment) -- a handful of boards at most, read once for the page rather
    # than once per card.
    projects_for_cards = projects_svc.list_projects(session, archived=False)

    # Every card's own reaction counts/my-reaction/reply-preview, keyed by
    # post id -- computed once here rather than inside post_card.html's own
    # include loop, which has no session and no way to ask for them itself.
    # posts_body.html pulls each post's entry back out with `cards[post.id]`
    # (see that template's own comment) right before including the SAME
    # partial _post_card_response renders standalone after a react/reply.
    cards = {
        p.id: _post_card_ctx(
            session, p, section, owner=owner, active_tag=active_tag,
            active_author=active_author, query=q or "", archived_view=archived,
            request=request, reaction_counts_by_id=reaction_counts_by_id,
            my_reactions_by_id=my_reactions_by_id, replies_by_root=replies_by_root,
            projects=projects_for_cards,
        )
        for p in posts_shown
    }
    return {
        "section": section,
        "posts": posts_shown,
        "cards": cards,
        "shown": min(len(found_all), limit),
        "more_to_show": more,
        "next_limit": limit + POSTS_PER_PAGE,
        "all_tags": posts_svc.all_tags(session, archived=archived),
        "available_tags": [t for t, _ in posts_svc.all_tags(session)],
        "authors": posts_svc.author_counts(session, hidden_tags=hidden_tags),
        "active_tag": active_tag,
        "active_author": active_author,
        "query": q or "",
        "archived_view": archived,
        "archived_count": posts_svc.counts(session)["archived"] if not archived else 0,
        "mentions_view": mentions,
        "unread_view": unread,
        "active_sort": active_sort,
        "owner": owner,
        # ?compose=1&tags=bug (the help drawer's own "Report a bug" footer
        # link, and anything else that wants to land on Posts with the
        # composer already open) -- read once here rather than in
        # post_composer.html, which has no request of its own to read it
        # from.
        "compose_open": compose_open,
        "compose_tags": compose_tags or [],
    }


def _post_card_ctx(
    session: Session, post: Post, section: Section, *, owner: Actor | None,
    active_tag: str = "", active_author: str = "", query: str = "",
    archived_view: bool = False, thread: bool = False,
    request: Request | None = None,
    reaction_counts_by_id: dict[int, dict[str, int]] | None = None,
    my_reactions_by_id: dict[int, int] | None = None,
    replies_by_root: dict[int, list[Post]] | None = None,
    projects: list[Any] | None = None,
) -> dict[str, Any]:
    """Everything post_card.html needs about ONE post, so the partial renders
    standalone for an htmx card swap (react/reply) the same way it renders
    inline inside the wall -- one context builder, not two copies of "how do
    I count this post's reactions" that could drift.

    `thread=False` (the wall) shows only the latest two replies -- a full
    thread on the card that started this feature was the 345KB-response bug
    all over again, one post at a time instead of two hundred. `thread=True`
    (the thread page) shows every reply at every depth, because reading the
    whole conversation is the one thing that page is for.

    `reaction_counts_by_id`/`my_reactions_by_id`/`replies_by_root`/`projects`
    (10B) are the WHOLE PAGE's own batched lookups, threaded down from
    _posts_context so this function never re-queries per card -- see that
    function's own comment on why a 50-card page used to cost 50x each of
    these. None (a standalone card render after a react/reply/pin write, see
    _post_card_response) falls back to querying for this one post alone,
    which is still exactly one query -- there is no "page" to batch across.
    """
    if reaction_counts_by_id is not None:
        counts = reaction_counts_by_id.get(post.id, {"up": 0, "down": 0})
    else:
        counts = posts_svc.reaction_counts(session, [post.id]).get(post.id, {"up": 0, "down": 0})
    if my_reactions_by_id is not None:
        my_reaction = my_reactions_by_id.get(post.id)
    else:
        my_reaction = (
            posts_svc.my_reactions(session, owner, [post.id]).get(post.id) if owner else None
        )
    replies: list[dict[str, Any]] = []
    reply_tree: list[dict[str, Any]] = []
    if post.reply_count:
        if thread:
            # The full conversation, nested under its own real parents -- see
            # build_reply_tree's own docstring on why the wall below does NOT
            # share this path.
            reply_tree = posts_svc.build_reply_tree(session, post, owner)
        else:
            if replies_by_root is not None:
                convo = replies_by_root.get(post.id, [])
            else:
                convo = posts_svc.thread(session, post)[1:]  # oldest first, root excluded
                convo = convo[-2:]  # the wall only ever teases the last two
            for reply in convo:
                if reaction_counts_by_id is not None:
                    counts_r = reaction_counts_by_id.get(reply.id, {"up": 0, "down": 0})
                else:
                    counts_r = posts_svc.reaction_counts(session, [reply.id]).get(
                        reply.id, {"up": 0, "down": 0},
                    )
                if my_reactions_by_id is not None:
                    reply_my_reaction = my_reactions_by_id.get(reply.id)
                else:
                    reply_my_reaction = (
                        posts_svc.my_reactions(session, owner, [reply.id]).get(reply.id)
                        if owner else None
                    )
                replies.append({
                    # A direct child of the root indents one level; anything
                    # deeper (a reply to a reply) flattens to level 2 with its
                    # own "↪ @handle" prefix -- see post_card.html.
                    "post": reply,
                    "level": 1 if reply.parent_id == post.id else 2,
                    "reaction_counts": counts_r,
                    "score": posts_svc.post_score(counts_r["up"], counts_r["down"]),
                    "my_reaction": reply_my_reaction,
                })
    return {
        "post": post,
        "section": section,
        "reaction_counts": counts,
        "score": posts_svc.post_score(counts["up"], counts["down"]),
        "my_reaction": my_reaction,
        "active_tag": active_tag,
        "active_author": active_author,
        "query": query,
        "archived_view": archived_view,
        "thread": thread,
        "replies": replies,
        "reply_tree": reply_tree,
        "hidden_replies": max(0, (post.reply_count or 0) - len(replies)) if not thread else 0,
        # The feed card's own "Attach to project..." menu -- see
        # _link_write_response's own comment on why a card write, not a
        # Linked-panel write, is what re-renders after picking one. A
        # handful of boards at most, same "no index needed" reasoning
        # ui_global_search's own project search already makes.
        "projects": projects if projects is not None else projects_svc.list_projects(session, archived=False),
        # Who's looking -- the card's own Edit/Delete controls (slice 5A) only
        # ever show on a post whose author IS the viewer, and only the viewer can act on
        # them server-side either way (see ui_edit_post/ui_delete_post's own
        # 403). Passed through rather than re-derived in the template, same
        # "one lookup, not one per card" reasoning as `owner` being computed
        # once in _posts_context and threaded down to here.
        "owner": owner,
    }


def _card_root(session: Session, post: Post) -> Post:
    """The post whose card OWNS `post` on screen -- itself if it's a root,
    otherwise its thread's root. Every card swap (react, reply) re-renders
    this one: replies are rendered nested INSIDE their root's card, not as
    cards of their own, so reacting on a reply three levels deep still has
    to redraw the root to show that reaction in place."""
    if post.root_id is None:
        return post
    root = session.get(Post, post.root_id)
    return root if root is not None else post



@router.post("/ui/section/{slug}/mark-seen")
def ui_mark_section_seen(slug: str, request: Request, session: Session = Depends(get_session)):
    section = session.scalar(select(Section).where(Section.slug == slug))
    if section is None:
        raise HTTPException(404, "section not found")
    mark_section_seen(session, section.id)
    session.commit()
    ctx = _sidebar_context(session, request)
    return templates.TemplateResponse(request, "partials/_sidebar_oob.html", ctx)


# --------------------------------------------------------------------- weather


@router.get("/ui/weather/banner")
def ui_weather_banner(request: Request, session: Session = Depends(get_session)):
    """Polled every 300s from Overview. Only renders anything when the storm
    threat clears the promote threshold -- otherwise Overview should look
    exactly like a dashboard with no active weather concern."""
    assessment = weather_svc.get_weather_assessment(session)
    session.commit()
    return templates.TemplateResponse(
        request, "partials/storm_banner.html", {"weather": assessment}
    )


@router.post("/ui/weather/refresh")
def ui_weather_refresh(request: Request, session: Session = Depends(get_session)):
    """The cache badge's own click-to-refresh (16D, weather_cache_badge.html;
    17D made it a page refresh in substance, not just a new timestamp): a
    synchronous fetch of the primary storms feed (services/weather.py::
    force_refresh_current_storms), then the whole assessment re-read so the
    reply always reflects the fetch just run -- success moves the
    fetched-ago time forward; a failed upstream leaves the OLD cached row in
    place (and the badge says so) rather than losing it.

    The reply (partials/weather_refresh_response.html) is the badge --
    `hx-target="this"` means IT repaints wherever the click came from, the
    Weather page's own header or the storm banner -- plus OOB tails for
    everything else on the page that `current_storms` feeds: the storm
    cards, the Watching panel, and the storm banner wherever else it happens
    to be sitting (Overview's #storm-banner-slot)."""
    ok = weather_svc.force_refresh_current_storms(session)
    session.commit()
    assessment = weather_svc.get_weather_assessment(session)
    session.commit()
    return templates.TemplateResponse(
        request, "partials/weather_refresh_response.html",
        {"weather": assessment, "refresh_failed": not ok, "oob": True},
    )


@router.post("/ui/weather/location")
def ui_weather_location(
    request: Request, zip: str = Form(...), session: Session = Depends(get_session)
):
    """A one-off look at another area. The ZIP rides back in the URL so the view
    is shareable and reloadable, and nothing is written -- home is a Settings
    decision, because moving it changes the hurricane math and the forecast,
    which a control on the weather page should not do in passing. An unresolvable ZIP still redirects: the page says so itself."""
    zip_code = zip.strip()
    location_svc.geocode_zip_cached(session, zip_code)
    session.commit()
    return _post_redirect(request, f"/weather?zip={zip_code}")


# --------------------------------------------------------------------- settings
#
# Settings is deliberately thin: home location and notification delivery, and
# nothing else. WHAT gets searched -- categories, criteria, price caps, queries,
# which sites to watch -- is owned by an AI agent through /api/v1 (POST/PATCH/DELETE
# on categories and queries), so there is exactly one place a search is defined.
# A second, divergent editor in the dashboard is what this removal is fixing.
#
# The two forms below use plain <form method="post"> + a 303 redirect, not htmx:
# a settings page is infrequent and not performance-sensitive, and a real reload
# is simpler to reason about (and to test) than granular OOB re-renders.


def _settings_context(request: Request, session: Session) -> dict[str, Any]:
    """Home location, and that is the whole of it.

    Everything else this page used to hold -- search criteria, sites, query
    approval, notification delivery -- is owned by an AI agent through /api/v1 now.
    The dashboard displays what the agent files; it is not a second place to
    configure the agent. Home location stays because it is the one input a
    person sets about themselves rather than about a search, and it changes
    distance scoring and hurricane math app-wide.
    """
    lat, lon = home_coords(session)
    label_row = session.get(KVSetting, "home_label")
    zip_row = session.get(KVSetting, "home_zip")
    radius_row = session.get(KVSetting, "default_radius_mi")

    return {
        "location": {
            "lat": lat, "lon": lon,
            "label": label_row.value if label_row else "",
            "zip": zip_row.value if zip_row else "",
            "default_radius_mi": radius_row.value if radius_row else 50,
        },
        "location_error": request.query_params.get("location_error"),
        # Which basin(s) beyond home's own the weather page also shows. Read
        # fresh, like everything else on this page -- see weather_svc's own
        # module note for why "West coast" is stored as one flag ("epac") that
        # expands to two NHC basins (epac + cpac) rather than three checkboxes.
        "weather_basins": weather_svc.basin_checkbox_state(session),
        "nas": files_svc.settings_view(session),
        "archive_days": notes_svc.retention_days(session),
        # Pulled from the same constants store_upload()/store_upload_stream()
        # actually enforce, rather than hardcoded prose next to them that can
        # drift the next time one of the two numbers changes.
        "max_attachment_gb": notes_svc.MAX_ATTACHMENT_BYTES // (1024 ** 3),
        "max_image_mb": notes_svc.MAX_UPLOAD_BYTES // (1024 ** 2),
        "nas_error": request.query_params.get("nas_error"),
        # Menu options: order, rename and (this device's) Show checkbox, all in
        # one list. Home/Dashboard is not a row here -- it isn't in the sidebar
        # either, and there is nothing to reorder it against. Settings IS a row
        # (renameable) but carries no Show checkbox -- see settings.html.
        "menu_sections": [
            sec for sec in ordered_sections(session) if sec.kind != "overview"
        ],
        "available_tags": [name for name, _ in notes_svc.all_tags(session)],
        # Device view preferences for this browser, so the settings form can
        # read this device's name and show/restore hidden sections.
        "device_view": _device_view(request),
        "bookmark_icons_enabled": bookmarks_svc.icons_enabled(session),
        # The identity panel (People & agents) -- the same dict every htmx
        # reply that re-renders it builds, see _agent_table_context.
        **_agent_table_context(session, request),
    }


def _agent_table_context(
    session: Session, request: Request | None = None, **state: Any,
) -> dict[str, Any]:
    """Everything identity_panel.html needs -- built here for the settings
    page's first paint AND for every htmx reply that re-renders the panel
    (`_identity_panel` below), so the two can never drift apart on what a
    row shows or when Delete is allowed.

    `identities` is one dict per actor, the owner first, then by display name:
    the actor, its one active key (api_keys_svc.active_key_for -- one per
    identity since v1.41), the devices assigned to it, and the reason its
    Delete is disabled (None when it isn't). Pre-built here rather than in
    the template so the template never has to group a key list or count
    posts itself, and so `is_agent` goes through actors_svc.is_agent (the
    one reader `Actor.kind` is allowed -- tests/test_phase163 greps for a
    second one).

    `state` is what a write just did, threaded through to the panel:
    `open_actor_id` / `open_new` (which row's form is open after this
    reply), `plaintext` (a key shown exactly once), `device_notice` (a
    device that was moved from someone else), `form_error` and
    `oob_toggles` (the two API-access checkboxes, re-sent out-of-band
    because creating the FIRST key flips them on -- see
    services/api_keys.py::create_key).
    """
    owner_h = actors_svc.owner_handle(session)
    actors = sorted(
        actors_svc.list_actors(session),
        key=lambda a: (a.handle != owner_h, a.display_name.lower(), a.handle),
    )
    post_counts = _actor_total_post_counts(session)
    assignments: dict[int, list[str]] = {}
    for device_name, actor_id in actors_svc.assignments(session).items():
        assignments.setdefault(actor_id, []).append(device_name)
    identities = []
    for a in actors:
        key = api_keys_svc.active_key_for(session, a)
        posts_n = post_counts.get(a.id, 0)
        identities.append({
            "actor": a,
            "is_agent": actors_svc.is_agent(a),
            "is_owner": a.handle == owner_h,
            "key": key,
            "devices": sorted(assignments.get(a.id, []), key=str.lower),
            # No longer a refusal reason (16D) -- threaded through only so
            # the confirm step can say what deleting keeps, not to gate the
            # button.
            "posts_n": posts_n,
            "delete_reason": _identity_delete_reason(a, key, owner_h),
        })
    this_device = str(_device_view(request).get("name") or "") if request is not None else ""
    return {
        "identities": identities,
        "note_colors": notes_svc.NOTE_COLORS,
        "owner_handle": owner_h,
        "api_key_resources": api_keys_svc.RESOURCES,
        # The device picker: every name this install has seen, with the
        # requesting browser's own name first -- a device that has only ever
        # read pages is not in known_device_names (see its docstring), and
        # "this phone" is the one a person most often means.
        "known_devices": _known_devices_with_this_one(session, this_device),
        "this_device": this_device,
        "open_actor_id": state.get("open_actor_id"),
        "open_new": bool(state.get("open_new")),
        "plaintext": state.get("plaintext"),
        "device_notice": state.get("device_notice"),
        "form_error": state.get("form_error"),
        "oob_toggles": bool(state.get("oob_toggles")),
        "api_require_reads": api_keys_svc.require_key_for_reads(session),
        "api_require_writes": api_keys_svc.require_key_for_writes(session),
    }


def _known_devices_with_this_one(session: Session, this_device: str) -> list[str]:
    names = actors_svc.known_device_names(session)
    if this_device and this_device not in names:
        names.insert(0, this_device)
    elif this_device:
        names.remove(this_device)
        names.insert(0, this_device)
    return names


def _actor_total_post_counts(session: Session) -> dict[int, int]:
    """{actor_id: count of EVERY post by that actor, reply and archived
    included} -- the same total ui_delete_actor's own guard checks."""
    rows = session.execute(
        select(Post.author_id, func.count()).group_by(Post.author_id)
    ).all()
    return {author_id: n for author_id, n in rows if author_id is not None}


def _identity_delete_reason(actor: Actor, key: ApiKey | None, owner_h: str | None) -> str | None:
    """Why the row's Delete is disabled, or None when it would work -- the
    exact mirror of ui_delete_actor's own refusal, so the button is never
    enabled on a row the route is about to 400. An ACTIVE key counts; a
    revoked one does not (15A flagged the old any-key-row guard: a dead key
    is history, not a reason to keep an identity alive). Posts are no longer
    a refusal reason at all (16D): deleting keeps them, credited to the name
    the actor had -- see actors_svc.delete_actor. An active key is the only
    guard left, because deleting the row would otherwise leave a working
    credential with no owner."""
    if actor.handle == owner_h:
        return "The owner is the fallback every unassigned device acts as"
    if key is not None:
        return "Delete is unavailable — has an active API key, revoke it first"
    return None


@router.post("/ui/settings/location")
def ui_save_location(
    request: Request,
    # Defaulted, not required: the two buttons send `action` in hx-vals, but
    # pressing Enter in a field submits the form itself with no button involved,
    # and geocoding the ZIP is the right thing to do with that.
    action: str = Form("geocode_and_save"),
    zip: str = Form(""), lat: str = Form(""), lon: str = Form(""),
    label: str = Form(""), default_radius_mi: int = Form(50),
    session: Session = Depends(get_session),
):
    resolved_lat, resolved_lon, resolved_label = None, None, label

    if action == "geocode_and_save":
        geocoded = location_svc.geocode_zip(zip)
        if geocoded is None:
            return _post_redirect(
                request,
                f"/settings?location_error=Could not geocode ZIP '{zip}' -- enter lat/lon manually",
            )
        resolved_lat, resolved_lon = geocoded["lat"], geocoded["lon"]
        resolved_label = label or geocoded["display_name"]
    else:
        try:
            resolved_lat, resolved_lon = float(lat), float(lon)
        except ValueError:
            return _post_redirect(request, "/settings?location_error=lat/lon must be numbers")

    location_svc.update_home_location(
        session, lat=resolved_lat, lon=resolved_lon, label=resolved_label,
        zip_code=zip, default_radius_mi=default_radius_mi,
    )
    session.commit()
    return _post_redirect(request, "/settings")


@router.post("/ui/settings/location/latlon")
def ui_save_location_latlon(
    request: Request, lat: str = Form(""), lon: str = Form(""),
    session: Session = Depends(get_session),
):
    """Location's OTHER Save button: coordinates typed in directly.

    Honors the same promise the ZIP save makes in reverse -- it derives the
    place name (and, when Nominatim's reverse lookup has one, the ZIP) rather
    than leaving them stale. reverse_geocode() can genuinely come back with no
    postcode (see its own docstring), and when it does the ZIP is left blank
    here rather than keeping whatever ZIP used to be on file -- a blank box is
    an honest "we don't know"; a stale ZIP would silently describe a place
    that's no longer where home points.
    """
    try:
        resolved_lat, resolved_lon = float(lat), float(lon)
    except ValueError:
        return _post_redirect(request, "/settings?location_error=lat/lon must be numbers")

    reverse = location_svc.reverse_geocode(resolved_lat, resolved_lon)
    label = reverse["label"] if reverse else f"{resolved_lat}, {resolved_lon}"
    zip_code = reverse["zip"] if reverse else ""

    location_svc.update_home_location(
        session, lat=resolved_lat, lon=resolved_lon, label=label, zip_code=zip_code,
    )
    session.commit()
    return _post_redirect(request, "/settings")


@router.post("/ui/settings/weather-basins")
def ui_save_weather_basins(
    request: Request,
    # Unchecked HTML checkboxes send nothing at all -- there is no "false" on
    # the wire, only absence -- so these default to "" (falsy) rather than
    # being required.
    atl: str = Form(""), west_coast: str = Form(""),
    session: Session = Depends(get_session),
):
    """Settings' "also show me..." checkboxes. Additive only -- home's own
    basin is never something this route can turn off; see weather_svc for
    where that union actually happens."""
    weather_svc.save_basin_checkboxes(session, atl=bool(atl), west_coast=bool(west_coast))
    session.commit()
    return _post_redirect(request, "/settings")


@router.post("/ui/settings/archive")
def ui_save_archive(
    request: Request, archive_days: int = Form(90),
    session: Session = Depends(get_session),
):
    """One retention value for everything archived -- notes, removed
    attachments, deleted NAS files. Three separate settings would only ever
    disagree with each other."""
    location_svc._set(session, "archive_days", max(1, min(int(archive_days), 3650)))
    session.commit()
    return _post_redirect(request, "/settings")


@router.post("/ui/settings/nas")
def ui_save_nas(
    request: Request, entry_id: str = Form(""), name: str = Form(""),
    host: str = Form(""), share: str = Form(""), root: str = Form(""),
    username: str = Form(""), domain: str = Form(""), port: int = Form(445),
    password: str = Form(""), clear_password: str = Form(""),
    default_path: str = Form(""), session: Session = Depends(get_session),
):
    """Add a NAS, or edit one. An empty entry_id means a new one."""
    try:
        files_svc.save_host(
            session, entry_id=entry_id.strip(), name=name, host=host, share=share,
            root=root, username=username, domain=domain, port=port,
            default_path=default_path,
            password=password or None, clear_password=bool(clear_password),
        )
    except (nas.NasPathError, ValueError) as exc:
        session.rollback()
        return _post_redirect(request, f"/settings?nas_error={quote(str(exc))}")
    session.commit()
    # Drop a session that is now pointed at the wrong host or holding the wrong
    # password, rather than waiting for a restart to notice.
    files_svc.apply_config(session)
    return _post_redirect(request, "/settings")


@router.post("/ui/settings/nas/delete")
def ui_delete_nas(
    request: Request, entry_id: str = Form(""),
    session: Session = Depends(get_session),
):
    """Forget a NAS. Nothing on it is touched -- this is the dashboard's own
    address book, not the share."""
    files_svc.delete_host(session, entry_id.strip())
    session.commit()
    files_svc.apply_config(session)
    return _post_redirect(request, "/settings")


@router.post("/ui/settings/nas/test")
def ui_test_nas(
    request: Request, entry_id: str = Form(""), host: str = Form(""),
    share: str = Form(""), root: str = Form(""),
    username: str = Form(""), domain: str = Form(""), port: int = Form(445),
    password: str = Form(""), session: Session = Depends(get_session),
):
    """Try the login in the form, and ask the host what shares it has.

    This is the step that fills the share list in, so it deliberately does NOT
    need a share to run -- needing one would mean typing the answer to the
    question you are asking. A password that has not been saved yet is used as
    typed; the stored one is only borrowed for the entry being edited, because
    with several logins configured, reaching for another one's credentials
    would report a success that says nothing about the box in front of you.

    Answers with the whole probe block -- status and share field together --
    so the field arrives already carrying the list.
    """
    ctx = {
        "entry_id": entry_id.strip(), "share": share.strip(),
        "shares": [], "share_error": None,
        "probe_ran": True, "probe_ok": False, "probe_error": None,
        "probe_read_only": False,
        "probe_user": username.strip(),
    }

    if not host.strip():
        ctx["probe_error"] = "Enter a host or IP first."
        return templates.TemplateResponse(request, "partials/nas_probe.html", ctx)

    saved = ""
    if not password and entry_id.strip():
        for cfg in files_svc.load_config(session):
            if cfg.entry_id == entry_id.strip():
                saved = cfg.password
                break

    probe = nas.NasConfig(
        host=host.strip(), share=share.strip().strip("\\/"),
        username=username.strip(), password=password or saved,
        domain=domain.strip(), port=port,
        entry_id="__probe__", name="__probe__",
    )

    # Listing the shares IS the connection test: it authenticates, then asks a
    # question only a logged-in session can ask. One round trip, and the answer
    # is the thing the next field needs.
    shares, share_error = nas.list_shares(probe)
    if shares:
        ctx.update(probe_ok=True, shares=shares)
        return templates.TemplateResponse(request, "partials/nas_probe.html", ctx)

    # No list. Either the login failed, or it worked and the host simply will
    # not enumerate -- and those are very different things to be told, so find
    # out which by opening the share if one was named.
    if share.strip():
        try:
            probe = replace(probe, root=nas.normalize_rel(root))
        except nas.NasPathError as exc:
            ctx["probe_error"] = str(exc)
            return templates.TemplateResponse(request, "partials/nas_probe.html", ctx)

        nas.configure(files_svc.load_config(session) + [probe])
        try:
            ok, error = nas.probe("__probe__")
            # probe() finds out whether the share takes writes as well as
            # reads. Worth saying HERE, when someone is setting the thing up,
            # rather than leaving it to be discovered by a failed upload.
            writable = not nas.read_only("__probe__") if ok else True
        finally:
            nas.use_host(None)
            files_svc.apply_config(session)
        ctx.update(probe_ok=ok, probe_error=error, share_error=share_error,
                   probe_read_only=not writable)
    else:
        ctx["probe_error"] = share_error or "Could not connect."
    return templates.TemplateResponse(request, "partials/nas_probe.html", ctx)


def _menu_panel_response(request: Request, session: Session) -> Any:
    """The shared reply for move/rename/show: an OOB update of the Menu
    options list AND the sidebar nav, nothing else. No HX-Redirect, no 303 --
    those reload the whole page, which is exactly the "jumped back to the top"
    bug this round was asked to fix. htmx finds both `#menu-order` and
    `#nav-list` already on the settings page (and `#nav-list` on every other
    page too) and swaps them in place; every control that posts to these three
    routes sends hx-swap="none" so there is no primary target fighting the OOB
    swaps for the same content.
    """
    sidebar_ctx = _sidebar_context(session, request)
    ctx = dict(sidebar_ctx)
    ctx["menu_sections"] = [
        sec for sec in ordered_sections(session) if sec.kind != "overview"
    ]
    return templates.TemplateResponse(request, "partials/menu_panel_oob.html", ctx)


@router.post("/ui/settings/menu/{slug}/move")
def ui_move_menu_section(
    slug: str, request: Request, direction: str = Form(...),
    session: Session = Depends(get_session),
):
    if direction not in ("up", "down"):
        raise HTTPException(422, "direction must be 'up' or 'down'")
    move_section(session, slug, direction)
    session.commit()
    return _menu_panel_response(request, session)


@router.post("/ui/settings/menu/{slug}/rename")
def ui_rename_menu_section(
    slug: str, request: Request, title: str = Form(""),
    session: Session = Depends(get_session),
):
    """Menu options' rename field. GLOBAL -- a Section row property, unlike the
    Show checkbox next to it used to be before it became global too -- because
    a title is a fact about the app, not about one browser looking at it.

    Written to `custom_title`, never `title`: app/bootstrap.py reasserts
    `title` from SEED_SECTIONS on every boot, so a rename living there would
    be silently undone by the next deploy. An empty field reverts to the
    seeded name -- see Section.display_title, the one place the "or" lives.
    """
    section = session.scalar(select(Section).where(Section.slug == slug))
    if section is None:
        raise HTTPException(404, "section not found")
    cleaned = title.strip()[:128]
    section.custom_title = cleaned or None
    session.commit()
    return _menu_panel_response(request, session)


@router.post("/ui/settings/menu/{slug}/show")
def ui_toggle_menu_visibility(
    slug: str, request: Request,
    # Unchecked sends nothing at all -- same convention as the weather-basins
    # checkboxes above: "" is falsy, "1" is checked.
    show: str = Form(""),
    session: Session = Depends(get_session),
):
    """Menu options' Show checkbox. GLOBAL, as of this round -- a reversal of
    the round before, which made this a per-device cookie flag (the exact
    thing /ui/settings/device's `hidden_sections` field still is). "If someone
    never uses Weather, they should be able to turn it off" doesn't hold if
    the next device that opens the dashboard sees it anyway, so this writes
    `Section.hidden` instead: one row, read by every client, no cookie in the
    loop. The per-device cookie machinery is untouched -- see
    _sidebar_context() and settings.html's "This device" panel -- it simply
    lost its only writer in the UI.

    Dashboard and Settings never post here: neither row in Menu options
    carries this checkbox, so there is nothing client-side to wire up, but the
    route still refuses them server-side -- a hand-crafted request must not be
    able to hide the one control that gets you back into Settings, or the
    homepage, for anyone.
    """
    if slug in ("overview", "settings"):
        raise HTTPException(404, "this section cannot be hidden")

    section = session.scalar(select(Section).where(Section.slug == slug))
    if section is None:
        raise HTTPException(404, "section not found")
    section.hidden = not bool(show)
    session.commit()
    return _menu_panel_response(request, session)


@router.post("/ui/settings/menu/{slug}/phone")
def ui_toggle_menu_phone(
    slug: str, request: Request,
    # Same "unchecked sends nothing" convention as the Show checkbox next to
    # this one -- "" is falsy, "1" is checked.
    pinned: str = Form(""),
    session: Session = Depends(get_session),
):
    """Menu options' "On phone bar" checkbox (slice 17C). GLOBAL, like `hidden`
    and `custom_title` -- one bar layout for whoever's phone opens the
    dashboard, not a per-device pin list layered on top of a shared menu order.

    Refuses `overview`/`settings` the same way `ui_toggle_menu_visibility`
    refuses hiding them: neither has a checkbox in the UI (menu_row.html), but
    a hand-crafted request must not be able to strand someone without a way
    back to Settings or the homepage on a phone either.
    """
    if slug in ("overview", "settings"):
        raise HTTPException(404, "this section is always on the phone bar")

    section = session.scalar(select(Section).where(Section.slug == slug))
    if section is None:
        raise HTTPException(404, "section not found")
    section.mobile_pinned = bool(pinned)
    session.commit()
    return _menu_panel_response(request, session)


@router.post("/ui/settings/device")
def ui_save_device_view(
    request: Request,
    hidden_sections: list[str] = Form(default=[]),
    hidden_note_tags: str = Form(""),
    device_name: str = Form(""),
    session: Session = Depends(get_session),
):
    """Save this browser's view. Written to a cookie, never to the database:
    the database is shared by every device that opens the dashboard, so storing
    a per-device preference there would apply it to all of them."""
    tags = [notes_svc.clean_tag(t) for t in re.split(r"[\s,]+", hidden_note_tags) if t.strip()]
    existing = device_svc.read(request.cookies.get(device_svc.COOKIE_NAME) if request else None)
    payload = device_svc.serialize_view(
        existing,
        hidden_sections=hidden_sections,
        hidden_note_tags=[t for t in tags if t],
        name=device_name,
    )

    response = _post_redirect(request, "/settings")
    response.set_cookie(
        device_svc.COOKIE_NAME, payload,
        max_age=device_svc.COOKIE_MAX_AGE, path="/", samesite="lax",
    )
    return response


@router.post("/ui/settings/device/name")
def ui_rename_device(request: Request, name: str = Form("")):
    """Rename this device. The name identifies the browser for presence in the UI.

    Read the existing cookie to preserve hidden_sections and hidden_note_tags,
    update with the new name (cleaned by serialize/_clean_name), and persist
    with a Set-Cookie. Empty name allowed -- next page load draws a random one.
    """
    device_view = device_svc.read(
        request.cookies.get(device_svc.COOKIE_NAME) if request else None
    )
    # serialize_view re-serializes the WHOLE read() dict with just `name`
    # overridden -- see its own docstring on why a hand-built positional
    # serialize() call here has twice been how a slice silently wiped a
    # field it didn't know to carry forward.
    payload = device_svc.serialize_view(device_view, name=name)
    # Re-read the cleaned name from the serialized payload so the response
    # body matches what's in the cookie.
    cleaned = device_svc.read(payload).get("name", "")

    response = PlainTextResponse(cleaned)
    response.set_cookie(
        device_svc.COOKIE_NAME, payload,
        max_age=device_svc.COOKIE_MAX_AGE, path="/", samesite="lax",
    )
    return response


@router.post("/ui/settings/menu/order")
def ui_reorder_menu(
    request: Request, slugs: str = Form(...), session: Session = Depends(get_session),
):
    """Save a whole menu order, as produced by a drag.

    Comma-separated slugs in a form field rather than a JSON body: it posts from
    the page with the same fetch the rest of the settings controls use, and the
    order is the entire payload -- there is nothing here worth a schema.
    """
    order = [slug.strip() for slug in slugs.split(",") if slug.strip()]
    if not reorder_sections(session, order):
        raise HTTPException(422, "no known sections in the submitted order")
    session.commit()
    return _post_redirect(request, "/settings")


# ----------------------------------------------------------- API access
#
# The two enforcement toggles. Not per-identity, so they sit on their own
# "API access" line above the identity list rather than inside it (slice
# 15B). See app/services/api_keys.py and app/auth.py for the actual
# enforcement -- these two routes just flip the kv rows.


@router.post("/ui/settings/api-keys/require-reads")
def ui_toggle_api_require_reads(
    request: Request,
    # Unchecked sends nothing at all -- same convention as the weather-basins
    # and Show checkboxes elsewhere on this page.
    on: str = Form(""), session: Session = Depends(get_session),
):
    api_keys_svc.set_require_key_for_reads(session, bool(on))
    session.commit()
    return Response(status_code=204)


@router.post("/ui/settings/api-keys/require-writes")
def ui_toggle_api_require_writes(
    request: Request,
    on: str = Form(""), session: Session = Depends(get_session),
):
    """The write-side twin of require-reads above -- see
    services/api_keys.py::require_key_for_writes for why this one, unlike
    "any active key exists", survives every key being revoked: this is the
    control a person reaches for to deliberately reopen writes, not something
    revoking a key should ever flip on their behalf."""
    api_keys_svc.set_require_key_for_writes(session, bool(on))
    session.commit()
    return Response(status_code=204)


@router.post("/ui/settings/bookmarks/icons")
def ui_toggle_bookmark_icons(
    request: Request, on: str = Form(""), session: Session = Depends(get_session),
):
    """The Settings -> Bookmarks panel's one control: whether the hourly tick
    (bookmarks_svc.fetch_icons_tick, wired into notes_svc.housekeeping_tick)
    is allowed to fetch favicons at all. On by default; turning it off is for
    someone who would rather every tile show its monogram than have this box
    make an outbound request per bookmark, guarded or not."""
    bookmarks_svc.set_icons_enabled(session, bool(on))
    session.commit()
    return Response(status_code=204)


# ----------------------------------------------------------- identities
#
# The Settings panel over Actor rows -- one list, one form (slice 15B, from
# The owner's own "the add people and key settings section is way too confusing").
# An identity is a name, one API key, the devices that act as it, a
# permissions chart, a colour and an AI-agent badge; people and agents are
# the same thing (services/actors.py). Every write below re-renders the
# whole panel (partials/identity_panel.html) with the row that was being
# edited left open, so a "create key" reply shows the plaintext in place and
# a device assignment shows its new chip without a second round trip.
# The owner -- the seeded fallback every unassigned device acts as -- is a row
# like any other except for the two things that would strand every "is this
# the owner" check elsewhere: its handle, and existing at all.

_HANDLE_RE = re.compile(r"^[a-z0-9_-]{2,32}$")


def _identity_panel(request: Request, session: Session, **state: Any) -> Any:
    """The panel, re-rendered after a write. `oob_toggles` is on for every
    reply here: the two API-access checkboxes live OUTSIDE #agents-table
    and creating the first key flips them (services/api_keys.py), so the
    reply always carries them out-of-band -- an id that only shows up in
    the OOB reply half the time is an OOB swap that silently no-ops the
    other half."""
    state.setdefault("oob_toggles", True)
    return templates.TemplateResponse(
        request, "partials/identity_panel.html", _agent_table_context(session, request, **state),
    )


def _identity_error(message: str, status_code: int) -> HTMLResponse:
    """An inline sentence for the form's own error slot -- app.js's identity
    IIFE swaps a 4xx reply's body into `[data-identity-error]` inside the
    open form (htmx itself never swaps a 4xx), so the shape here is just
    the one paragraph, escaped like any other user string."""
    return HTMLResponse(
        f'<p class="settings-error">{escape(message)}</p>', status_code=status_code,
    )


def _key_scopes_from_form(form: Any) -> dict[str, str | None]:
    """The permissions chart's `<resource>_r`/`<resource>_w` checkbox pairs
    reduced to the "r"/"w"/"rw"/None normalize_scopes() expects -- one
    place, used by every route here that mints a key, and iterated off
    api_keys_svc.RESOURCES so a new resource needs no change here, only a
    row in identity_form.html's own loop over the same list."""
    def _scope(resource: str) -> str | None:
        read_on = form.get(f"{resource}_r")
        write_on = form.get(f"{resource}_w")
        if read_on and write_on:
            return "rw"
        if write_on:
            return "w"
        if read_on:
            return "r"
        return None

    return {resource: _scope(resource) for resource in api_keys_svc.RESOURCES}


def _clean_device(raw: str) -> str:
    return device_svc._clean_name(raw or "")


def _assign_with_notice(session: Session, actor: Actor, device_name: str) -> str | None:
    """assign_device plus the one thing the form has to say afterwards: a
    device that belonged to someone else was MOVED here (one row per device,
    see actors_svc.assign_device), which the panel shows inline as "was
    Albus's" rather than silently."""
    previous_id = actors_svc.assignments(session).get(device_name)
    previous = session.get(Actor, previous_id) if previous_id and previous_id != actor.id else None
    actors_svc.assign_device(session, actor, device_name)
    if previous is None:
        return None
    return f"{device_name} was {previous.display_name}'s"


@router.get("/ui/settings/actors/form")
def ui_identity_form_new(request: Request, session: Session = Depends(get_session)):
    """The one form, empty -- "Add someone" fetches it into the slot at the
    bottom of the list. The same partial an existing row's Edit fetches
    (below), so there is exactly one form shape on the page, ever."""
    return templates.TemplateResponse(
        request, "partials/identity_form.html",
        {**_agent_table_context(session, request, open_new=True), "it": None},
    )


@router.get("/ui/settings/actors/suggest-handle")
def ui_identity_suggest_handle(
    display_name: str = Query(""), session: Session = Depends(get_session),
):
    """What the handle will be for a display name typed into the new-identity
    form, live -- the form's Name field hx-gets this on every pause in
    typing and shows the answer under it. Server-side rather than derived in
    JS because the interesting half of actors_svc.suggest_handle is the
    clash suffix (`alex-2`), which only the database can answer; the create
    route derives it again at save time, so this is a preview, never the
    value that gets stored. Plain text, escaped: a display name is a user
    string and this lands in the DOM."""
    if not display_name.strip():
        return PlainTextResponse("")
    return PlainTextResponse(escape(actors_svc.suggest_handle(session, display_name)))


@router.get("/ui/settings/actors/{actor_id}/form")
def ui_identity_form_edit(actor_id: int, request: Request, session: Session = Depends(get_session)):
    actor = session.get(Actor, actor_id)
    if actor is None:
        raise HTTPException(404, "actor not found")
    ctx = _agent_table_context(session, request, open_actor_id=actor.id)
    it = next((i for i in ctx["identities"] if i["actor"].id == actor.id), None)
    return templates.TemplateResponse(request, "partials/identity_form.html", {**ctx, "it": it})


@router.post("/ui/settings/actors")
async def ui_create_actor(
    request: Request, handle: str = Form(""), display_name: str = Form(""),
    kind: str = Form(""), is_agent: str = Form(""), color: str = Form(""),
    action: str = Form("save"), device: str = Form(""),
    session: Session = Depends(get_session),
):
    """Creates an identity from the form. `action` is which button was
    pressed: "save" (the identity alone), "create_key" (the identity AND
    its key, scopes from the chart, plaintext shown once in the reply) or
    "assign_device" (the identity AND its first device) -- a new identity
    has no id for the key and device buttons to post to, so on the empty
    form those two buttons create it on the way. Either way the reply
    leaves the new row's form open so the next thing (its key, its device)
    is one click away.

    The handle is optional: blank, it is derived from the display name
    (actors_svc.suggest_handle -- "Research Scout" becomes
    research-scout, suffixed if taken); typed, it must be legal and free.
    `kind` (an older form's radio) and `is_agent` (the checkbox) are two
    spellings of the same flag, and it only decides the feed's badge
    (services/actors.py::is_agent). `emoji`/`bio`/`want_key`/`key_name`,
    which older forms still post, are simply not read any more.
    """
    typed = handle.strip().lower()
    if typed and not _HANDLE_RE.match(typed):
        return _identity_error("Handle must be 2-32 lowercase letters, numbers, - or _.", 422)
    try:
        agent_flag = actors_svc.parse_is_agent(kind, is_agent)
    except ValueError:
        return _identity_error("Kind must be Person or AI agent.", 422)
    if typed and session.scalar(select(Actor).where(Actor.handle == typed)) is not None:
        return _identity_error(f"@{typed} already exists.", 409)

    try:
        actor = actors_svc.create_actor(
            session, display_name=display_name.strip() or typed, color=color or None,
            is_agent=bool(agent_flag), handle=typed or None,
        )
    except ValueError as exc:
        return _identity_error(str(exc), 422)

    state: dict[str, Any] = {"open_actor_id": actor.id}
    if action == "create_key":
        scopes = _key_scopes_from_form(await request.form())
        _, state["plaintext"] = api_keys_svc.rotate_key(session, actor, scopes=scopes)
    device_name = _clean_device(device)
    if device_name and action in ("assign_device", "save"):
        state["device_notice"] = _assign_with_notice(session, actor, device_name)
    elif action == "assign_device":
        session.rollback()
        return _identity_error("Type or pick a device name first.", 422)
    if action == "save":
        # A plain Save closes the form -- unless it just assigned a device,
        # in which case the chip (and its "was X's" note) belongs in view.
        state["open_actor_id"] = actor.id if device_name else None

    session.commit()
    return _identity_panel(request, session, **state)


@router.post("/ui/settings/actors/{actor_id}/edit")
async def ui_edit_actor(
    actor_id: int, request: Request,
    display_name: str = Form(""), handle: str = Form(""), color: str = Form(""),
    kind: str = Form(""), is_agent: str = Form(""), device: str = Form(""),
    session: Session = Depends(get_session),
):
    """The form's Save on an existing identity: name, handle, colour, the
    agent flag -- and a device typed into the assign box but not yet
    assigned, so Enter in that box (which submits the form) does what it
    looks like it does. `handle` blank means "leave it": a renamed display
    name never drags the handle with it, because the handle is what every
    @mention and inbox row is keyed by (services/actors.py::update_actor).

    The permissions chart IS read here when the form carries it
    (`perms_present`): on a keyed identity Save applies it to the live key
    in place (api_keys.set_scopes), same plaintext. It used to be read at
    mint time only, and ticking boxes then pressing Save left the key with
    no scopes at all -- every API call a 403. The checkbox for the badge is
    always on the form, so absent means unticked -- the same "unchecked
    sends nothing" convention every checkbox on this page follows."""
    actor = session.get(Actor, actor_id)
    if actor is None:
        raise HTTPException(404, "actor not found")
    try:
        agent_flag = actors_svc.parse_is_agent(kind, is_agent)
    except ValueError:
        return _identity_error("Kind must be Person or AI agent.", 422)
    try:
        actors_svc.update_actor(
            session, actor,
            display_name=display_name,
            handle=handle.strip() or None,
            color=color,
            is_agent=bool(agent_flag),
        )
    except ValueError as exc:
        return _identity_error(str(exc), 422)
    form = await request.form()
    if form.get("perms_present"):
        key = api_keys_svc.active_key_for(session, actor)
        if key is not None:
            api_keys_svc.set_scopes(session, key, _key_scopes_from_form(form))
    state: dict[str, Any] = {}
    device_name = _clean_device(device)
    if device_name:
        state["device_notice"] = _assign_with_notice(session, actor, device_name)
        state["open_actor_id"] = actor.id
    session.commit()
    return _identity_panel(request, session, **state)


@router.post("/ui/settings/api-keys")
async def ui_create_api_key(
    request: Request,
    name: str = Form(""), actor_handle: str = Form(""),
    new_actor_handle: str = Form(""), actor_display_name: str = Form(""),
    session: Session = Depends(get_session),
):
    """The form's Create key AND its Regenerate: one key per identity
    (services/api_keys.py::create_key), so minting for an identity that
    already holds one revokes it in the same transaction, and the reply
    shows the new plaintext exactly once, inside that identity's open form.
    Scopes come from the permissions chart (`_key_scopes_from_form`).

    `actor_handle` names the identity. `new_actor_handle` /
    `actor_display_name` / `name` are the older key form's fields, still
    honoured -- a scripted seed (tests/test_phase108_api_keys.py drives this
    route unchanged) may name a handle that doesn't exist yet and expects
    it created, and a key name it passes is kept. The panel itself never
    sends a name: a key is named by its owner now.
    """
    handle = (new_actor_handle.strip() or actor_handle.strip()).lower()
    if not _HANDLE_RE.match(handle):
        return _identity_error("Handle must be 2-32 lowercase letters, numbers, - or _.", 422)

    actor = session.scalar(select(Actor).where(Actor.handle == handle))
    if actor is None:
        actor = actors_svc.create_actor(
            session, display_name=actor_display_name.strip() or handle, handle=handle,
        )

    scopes = _key_scopes_from_form(await request.form())
    if name.strip():
        _, plaintext = api_keys_svc.create_key(session, name=name, actor=actor, scopes=scopes)
    else:
        _, plaintext = api_keys_svc.rotate_key(session, actor, scopes=scopes)
    session.commit()
    return _identity_panel(request, session, open_actor_id=actor.id, plaintext=plaintext)


@router.post("/ui/settings/api-keys/{key_id}/revoke")
def ui_revoke_api_key(key_id: int, request: Request, session: Session = Depends(get_session)):
    """Revoke stops the key working and keeps its row as history (prefix,
    last used); the row itself goes the next time this identity's key
    turns over (create_key deletes an actor's older revoked rows), which
    is where the old "Delete all revoked keys" button went. An install
    upgrading with a pile of pre-v1.41 revoked rows clears them the same
    way, one identity at a time, on its next Create key."""
    key = session.get(ApiKey, key_id)
    if key is None:
        raise HTTPException(404, "key not found")
    api_keys_svc.revoke(session, key)
    session.commit()
    return _identity_panel(request, session, open_actor_id=key.actor_id)


@router.post("/ui/settings/actors/{actor_id}/devices")
def ui_assign_device(
    actor_id: int, request: Request, device: str = Form(""),
    session: Session = Depends(get_session),
):
    """The form's Assign: `device` is a name picked from the datalist (every
    name this install has seen, this browser's own first) or typed -- a
    device that has only ever browsed is not in the known list, which is
    why the box is free text with suggestions rather than a <select>. A
    device that belongs to someone else moves here, and the reply says so
    next to the new chip."""
    actor = session.get(Actor, actor_id)
    if actor is None:
        raise HTTPException(404, "actor not found")
    device_name = _clean_device(device)
    if not device_name:
        return _identity_error("Type or pick a device name first.", 422)
    notice = _assign_with_notice(session, actor, device_name)
    session.commit()
    return _identity_panel(request, session, open_actor_id=actor.id, device_notice=notice)


@router.post("/ui/settings/actors/{actor_id}/devices/unassign")
def ui_unassign_device(
    actor_id: int, request: Request, device: str = Form(""),
    session: Session = Depends(get_session),
):
    """The x on a device chip. Only this identity's own chip can send it,
    so a name assigned elsewhere is left alone rather than unassigned from
    whoever holds it."""
    actor = session.get(Actor, actor_id)
    if actor is None:
        raise HTTPException(404, "actor not found")
    device_name = _clean_device(device)
    if device_name in actors_svc.devices_for(session, actor):
        actors_svc.unassign_device(session, device_name)
        session.commit()
    return _identity_panel(request, session, open_actor_id=actor.id)


@router.post("/ui/settings/actors/{actor_id}/delete")
def ui_delete_actor(actor_id: int, request: Request, session: Session = Depends(get_session)):
    """The row's own Delete -- offered for any identity but the owner, refused
    only while it holds an ACTIVE key (a revoked one is history, not a
    reason to keep it alive -- 15A's own note on the old any-key-row guard).
    Posts are no longer a refusal reason (16D, the owner's own decision): deleting
    an identity KEEPS its posts, credited to the name it had -- see
    actors_svc.delete_actor for what that snapshot does and why reactions,
    inbox rows and device assignments need no explicit cleanup here.

    The owner can never be deleted: every "is this the owner" check in this app
    (actors_svc.owner, actors_svc.current's own fallback, notify()) assumes
    the seeded row always exists.
    """
    actor = session.get(Actor, actor_id)
    if actor is None:
        raise HTTPException(404, "actor not found")
    if actor.handle == actors_svc.owner_handle(session):
        raise HTTPException(403, "The owner can't be deleted")
    if api_keys_svc.active_key_for(session, actor) is not None:
        raise HTTPException(400, "this actor still has an active key")
    actors_svc.delete_actor(session, actor)
    session.commit()
    return _identity_panel(request, session)


# --------------------------------------------------------------------- notes
#
# Every write here posts back the whole wall. A note is small and the wall is
# capped, so re-rendering it is cheaper than the bookkeeping needed to insert
# one tile in the right place and update the tag rail's counts -- two things
# that have to agree and would be two chances to disagree.


class WallView:
    """Which notes wall the request came from, read off the four bare hidden
    inputs at the top of #notes-wall (notes_body.html, sent by notes.js's
    addWallFilters on every write).

    `tag`/`q` have ridden along on these routes since the composer owned
    them; `archived`/`shelf` were added for -- "when I go into
    archive, open a note, then close the note, it shows all regular notes but
    you're still on the 'archive' page". Every write here answers with the
    whole wall re-rendered (see the section comment above), and a write that
    is told the filter but not the VIEW answers with the live wall no matter
    which of the three walls asked. Trash had a half-fix for exactly this,
    in JS, for its own refresh path only; the Archive had none.

    A dependency rather than four more Form() parameters on ten routes: they
    all want the same four fields, and the only thing any of them does with
    them is hand them straight back to _notes_response.
    """

    def __init__(
        self, tag: str = Form(""), q: str = Form(""),
        archived: str = Form(""), shelf: str = Form(""),
    ):
        self.tag = tag
        self.q = q
        # "1" only, the value notes_body.html renders -- a stray "0" or "false"
        # from an older cached fragment means the live wall, same as absent.
        self.archived = archived == "1"
        self.shelf = shelf == "1"

    def kwargs(self, **overrides: Any) -> dict[str, Any]:
        """What _notes_response wants, so a route never re-spells it (and
        never spells three of the four)."""
        return {
            "tag": self.tag or None, "q": self.q or None,
            "archived": self.archived, "shelf": self.shelf, **overrides,
        }


def _notes_response(
    request: Request, session: Session, *, tag: str | None = None,
    q: str | None = None, archived: bool = False, shelf: bool = False,
    push_url: bool = False, order: str | None = None,
) -> Any:
    """`order` is the explicit ?order= a caller already parsed off its own
    request (only ui_notes_wall's chip-driven GET ever passes one); every
    other write route leaves it None and gets whatever _resolve_note_order
    falls back to -- the cookie notes.js wrote last, or "date" -- so a pin, a
    save or a delete never silently resets which order the wall was showing.
    """
    resolved_order = _resolve_note_order(request, order)
    section = session.scalar(select(Section).where(Section.kind == "notes"))
    ctx = _notes_context(
        session, section, tag=tag, q=q, archived=archived, shelf=shelf, order=resolved_order,
        hidden_tags=_device_view(request)["hidden_note_tags"],
    )
    # The canonical, shareable address for this exact filter -- what a fresh
    # `GET /{slug}` would need to reproduce it. Used both as the redirect
    # target for a non-htmx visitor and (via push_url) as the address bar
    # entry for an htmx-driven swap, so a live-search request and a page
    # reload land on the same URL.
    params: dict[str, str | int] = {}
    if tag:
        params["tag"] = tag
    if q:
        params["q"] = q
    if archived:
        params["archived"] = 1
    if shelf:
        params["shelf"] = 1
    # Any non-default order needs to ride along in the shareable link, not
    # just "custom" -- "date" is the one value a fresh visit already falls
    # back to on its own, so it's the only one safe to leave off.
    if resolved_order != "date":
        params["order"] = resolved_order
    canonical = f"/{section.slug}" + (f"?{urlencode(params)}" if params else "")
    if request.headers.get("HX-Request") != "true":
        return _post_redirect(request, canonical)
    response = templates.TemplateResponse(request, "partials/notes_body.html", ctx)
    if push_url:
        response.headers["HX-Push-Url"] = canonical
    # The header's own Archive/Trash counts, as an OOB tail (slice 16B, note
    # #47: "Archive count doesn't increase when a note is added to the
    # archive"). Computed unconditionally -- NOT from ctx's own
    # archived_count/shelved_count, which _notes_context deliberately zeroes
    # out whenever `archived` or `shelf` is the view already showing (see its
    # own comment) -- the header this rides into is only ever present in the
    # live wall's DOM, but a write can land here from Trash or the Archive
    # too (restoring, un-archiving), and either count can move regardless of
    # which view the write happened from. Same one extra query per call as
    # _posts_response's own unseen_count and _projects_response's own
    # overdue -- paid by every write's existing re-render, and by a pulse
    # refresh, which only fires when the wall's fingerprint actually moved.
    oob = templates.TemplateResponse(
        request, "partials/notes_badges_oob.html",
        {
            "archived_count": notes_svc.count_archived(session),
            "shelved_count": notes_svc.count_shelved(session),
        },
    )
    response.body += oob.body
    response.headers["content-length"] = str(len(response.body))
    return response


@router.post("/ui/notes/start")
def ui_start_note(
    request: Request,
    # Projects' own "+ Add" reuses this exact route rather than duplicating
    # its instant-create/empty-discard semantics (see BRIEF_3B) -- kind=item
    # plus a project/bucket turns this into "start a card" instead of "start
    # a note", landing on /projects?project=&item= rather than /notes?note=.
    kind: str = Form("note"), project_id: int | None = Form(None),
    bucket_id: int | None = Form(None),
    session: Session = Depends(get_session),
):
    """"Start a note": the composer's replacement, in full.

    Per the owner's own framing -- type into a box, click Save, is a step
    worth removing -- this creates a real, empty row THIS INSTANT and hands
    back the same "open this note" redirect ui_duplicate_note and
    ui_use_template already use, landing on the note's ordinary editor modal
    from the very first keystroke. That is the whole point: autosave,
    collab, history, attachments, reminders and save-as-template all just
    work, because this note was never a draft in a different shape from
    every other note -- it is a note, from row one.

    No filters carried through (contrast _notes_response's canonical-URL
    dance): the redirect always lands on the plain, unfiltered wall. Starting
    a note while filtered to a tag or a search would otherwise open an editor
    for a note that is about to not match the filter that created it.

    The wall behind the modal shows one more (empty) tile until the note
    closes -- see ui_discard_empty_note below for why that's fine: the modal
    covers it, and every way of closing a note refreshes the wall anyway.
    """
    if kind == "item" and project_id and bucket_id:
        project = session.get(Project, project_id)
        bucket = session.get(Bucket, bucket_id)
        if project is None or bucket is None or bucket.project_id != project.id:
            raise HTTPException(404, "project or bucket not found")
        item = projects_svc.create_item(session, project, bucket, title=None, body="", tags=[], source="ui")
        session.commit()
        return _post_redirect(request, f"/projects?project={project.id}&item={item.note_id}")

    note = notes_svc.create_note(session, body="", title=None, tags=[], source="ui")
    session.commit()
    return _post_redirect(request, f"/notes?note={note.id}")


@router.post("/ui/notes/{note_id}/discard-empty")
def ui_discard_empty_note(note_id: int, session: Session = Depends(get_session)):
    """The other half of /ui/notes/start: a note created only to open the
    editor, closed with nothing ever typed into it, should leave no trace --
    to the owner it never existed, so it gets none of archive_note()'s
    30-day grace either. Called by notes.js's leave() once the close-time
    flush has settled, as a keepalive fetch (the same survives-the-tab-
    closing trick collab.js's leaveSession uses).

    Every no-op below answers 204 and does nothing, silently -- this route
    has no user-visible failure mode, only "the row is still there" or "it
    isn't", and the wall the client refreshes right after tells the whole
    story either way:

    * the note is gone (already discarded by a race, or never existed) --
      nothing to do;
    * it isn't actually empty (title, body or tags carry something), or it
      is a template -- never discard something a person or the templates
      library is keeping on purpose;
    * a NoteRevision row exists for it -- it said something once, even
      though it is empty now, so that history is real and belongs in the
      archive's own 30-day grace (archive_note) rather than being erased
      outright;
    * another device currently has a live collab session on this note (see
      collab.has_live_session) -- two people racing to type into a
      brand-new note is exactly the moment a silent delete would eat
      someone's first keystrokes, so this refuses the same way any other
      write it doesn't own would.

    Only a note that clears every one of those hard-deletes, via
    delete_note().
    """
    note = session.get(Note, note_id)
    if note is None:
        return Response(status_code=204)
    if not notes_svc.is_empty_note(note) or note.is_template:
        return Response(status_code=204)
    if collab_svc.has_live_session(note_id):
        return Response(status_code=204)

    has_history = session.scalar(
        select(func.count()).select_from(NoteRevision).where(NoteRevision.note_id == note_id)
    ) or 0
    if has_history:
        notes_svc.archive_note(session, note_id)
    else:
        notes_svc.delete_note(session, note_id)
    session.commit()
    return Response(status_code=204)


@router.post("/ui/notes")
def ui_create_note(
    request: Request, body: str = Form(""), title: str = Form(""),
    tags: str = Form(""), pinned: str = Form(""),
    wall: WallView = Depends(),
    session: Session = Depends(get_session),
):
    """Capture, in one POST. Nothing in the UI calls this any more -- the
    composer that used to (a title box, a body and a Save button) is gone as
    of phase 85, replaced by /ui/notes/start's instant, always-something-to-
    show creation -- but the route stays: an agent or any other caller that
    wants to POST a fully-formed note in one request still can, and several
    tests still use it as a plain, no-DOM way to seed one.

    A request with nothing in it at all is a no-op rather than an error: an
    empty POST here is a caller with nothing to say, not a mistake worth
    interrupting them about.

    A TITLE on its own is not that slip, though -- it is a note whose body has
    not been written yet.
    """
    if body.strip() or title.strip():
        notes_svc.create_note(
            session,
            body=body,
            title=title,
            tags=[t for t in tags.replace(",", " ").split() if t],
            pinned=pinned in ("1", "true", "on"),
            source="ui",
        )
        session.commit()
    return _notes_response(request, session, **wall.kwargs())


def _note_moved_on(note: Note, base_updated_at: str) -> str | None:
    """The note's current stamp if something wrote it since `base_updated_at`,
    else None.

    Ten MILLISECONDS of tolerance, which is close to none, and that is right.
    When nothing else has written, the two values are the same value round
    tripped: the editor echoes back verbatim what a previous response handed
    it, so the difference is exactly zero. The only drift worth absorbing is
    representation -- JavaScript's Date truncates microseconds to
    milliseconds -- and ten covers that with room to spare.

    It was written as a full second first, which is long enough to MISS a real
    conflict: two machines saving inside the same second is not a corner case,
    it is precisely what "we were both editing this" looks like. A tolerance
    that wide silently reinstates the bug it was added to prevent.

    An unparseable value is treated as no claim at all rather than as a
    conflict: a client sending nonsense should find out by not working, not by
    having its writes quietly rejected.
    """
    try:
        base = datetime.fromisoformat(base_updated_at.strip())
    except ValueError:
        return None
    current = ensure_utc(note.updated_at)
    if (current - ensure_utc(base)).total_seconds() > 0.01:
        return current.isoformat()
    return None


def _parse_remind_at(value: str) -> datetime | None:
    """The popover already converted its local input to a UTC ISO string
    client-side (`new Date(value).toISOString()`) before posting, so this is
    only a parse, not a conversion. Unparseable input -- which nothing this
    app's own JS sends -- is treated as a no-op rather than a 422, the same
    graceful-degradation choice _note_moved_on makes above for a bad
    base_updated_at."""
    try:
        return ensure_utc(datetime.fromisoformat(value))
    except ValueError:
        return None


@router.post("/ui/notes/{note_id}/edit")
def ui_edit_note(
    note_id: int, request: Request, body: str = Form(""), title: str = Form(""),
    tags: str = Form(""), wall: WallView = Depends(),
    base_updated_at: str = Form(""),
    # A non-empty ISO string sets the reminder; absent (the ordinary
    # autosave shape -- notes.js's payload never mentions this field) leaves
    # it alone. Clearing is its OWN flag, remind_clear, rather than an empty
    # remind_at: FastAPI's Form() cannot tell "the field was sent empty" apart
    # from "the field was never sent" for an Optional[str] parameter -- both
    # arrive here as remind_at is None -- so an empty string could never be
    # told apart from an ordinary autosave that says nothing about the
    # reminder at all. Kept separate from the body/title/tags guard below on
    # purpose either way: the reminder popover posts ONLY one of these two
    # fields, and folding either into that guard would make an autosave-
    # shaped POST out of a request that must never touch the body.
    remind_at: str | None = Form(None),
    remind_clear: str = Form(""),
    session: Session = Depends(get_session),
):
    """Also the autosave endpoint: the editor modal posts here on every pause
    in typing, not just once on an explicit Save. There is no Save button --
    the note IS its own draft, so there's nothing a save button would commit
    that autosave hasn't already.

    The guard below is a backstop against a serializer bug wiping a note to
    nothing, NOT a rule that a note must have a body. Testing the body alone
    made three ordinary edits vanish without a word: adding a tag to a note you
    hadn't typed into yet, retitling a note that is only a title, and clearing
    a body on purpose. Any one of the three fields carrying something means the
    person meant something, so the write goes through; only a post with nothing
    at all in it is treated as the accident it almost certainly is.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")

    # What the editor had when it started typing, if it said. A save that
    # carries one is checked against the note as it stands now, and REFUSED if
    # something else wrote in between -- never merged. Merging two markdown
    # bodies nobody asked to have merged is how you lose a paragraph and never
    # find out; the same note open on two machines used to be last-writer-wins
    # with no message at all.
    #
    # An empty value means a client that does not track this -- /ui/notes,
    # the API, anything older -- and is trusted exactly as before. It is also
    # what the editor sends deliberately after you have chosen "keep mine",
    # which is what makes that an override rather than a suggestion.
    if base_updated_at.strip():
        stale = _note_moved_on(note, base_updated_at)
        if stale is not None:
            return JSONResponse({"conflict": True, "updated_at": stale}, status_code=409)

    if body.strip() or title.strip() or tags.strip():
        notes_svc.update_note(
            session, note, body=body, title=title,
            tags=[t for t in tags.replace(",", " ").split() if t],
            actor_device=_device_name(request), actor_source="ui",
        )
        session.commit()

    # A separate call, deliberately not folded into the one above: that call
    # always passes body= (even ""), and update_note treats a present "body"
    # key as "this is the new body" -- so joining the two would let a
    # reminder-only POST (nothing in body/title/tags, see the popover in
    # notes.js) wipe the note's text back to empty the moment it merely set a
    # reminder. remind_clear wins if somehow both arrive on the same POST --
    # the two are mutually exclusive from the JS that sends them, so this
    # only decides an ordering nothing in practice exercises.
    if remind_clear.strip():
        notes_svc.update_note(session, note, remind_at=None)
        session.commit()
    elif remind_at is not None and remind_at.strip():
        parsed = _parse_remind_at(remind_at.strip())
        if parsed is not None:
            notes_svc.update_note(session, note, remind_at=parsed)
            session.commit()

    response = _notes_response(request, session, **wall.kwargs())
    # So the editor can check its next save against what it just wrote rather
    # than against what it opened. A header, not a change to the body: the
    # response IS the wall, and everything that consumes it would otherwise
    # have to learn about this.
    response.headers["HX-Note-Updated"] = ensure_utc(note.updated_at).isoformat()
    return response


# A note synced through here is a whole body every 1.2s, not a diff -- so the
# ceiling is generous compared to /ui/notes/render's 256KB (one paste), but it
# is still a ceiling: this is polling traffic, and a client bug that started
# sending megabytes should 413 loudly rather than get accepted and merged.
_MAX_COLLAB_BODY_BYTES = 512 * 1024


def _collab_payload(payload: Any) -> dict[str, Any]:
    """Turn a raw JSON body into handle_sync's keyword arguments, or raise.

    Hand-validated rather than a pydantic model in schemas.py, on purpose: this
    is the one request shape in the app that is neither a form post nor an
    agent-facing API contract worth documenting in /api-docs -- it exists only
    for this app's own poller, and the checks below exist to turn a client bug
    into a 422/413 instead of a 500 or a silently corrupted note.
    """
    if not isinstance(payload, dict):
        raise HTTPException(422, "payload must be a JSON object")

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        raise HTTPException(422, "device_id is required")
    device_id = device_id.strip()[:64]

    base_version = payload.get("base_version")
    if not isinstance(base_version, int) or isinstance(base_version, bool):
        raise HTTPException(422, "base_version must be an integer")

    body = payload.get("body")
    if body is not None and not isinstance(body, str):
        raise HTTPException(422, "body must be a string or null")
    if isinstance(body, str) and len(body.encode("utf-8")) > _MAX_COLLAB_BODY_BYTES:
        raise HTTPException(413, "that's more than a sync should carry")

    title = payload.get("title")
    if title is not None and not isinstance(title, str):
        raise HTTPException(422, "title must be a string or null")

    tags = payload.get("tags")
    if tags is not None and (
        not isinstance(tags, list) or not all(isinstance(t, str) for t in tags)
    ):
        raise HTTPException(422, "tags must be a list of strings or null")

    caret = payload.get("caret")
    if caret is not None and not isinstance(caret, dict):
        raise HTTPException(422, "caret must be an object or null")

    name = payload.get("name")
    if name is not None and not isinstance(name, str):
        raise HTTPException(422, "name must be a string")

    # The long-poll flag. Hand-validated like everything else here rather
    # than left to fall back to a truthy check: `wait: 1` or `wait: "true"`
    # silently doing the wrong thing (or the right thing by accident) is
    # exactly the kind of bug this file's whole hand-validated shape exists
    # to turn into a loud 422 instead.
    wait = payload.get("wait", False)
    if not isinstance(wait, bool):
        raise HTTPException(422, "wait must be a boolean")

    return {
        "device_id": device_id, "name": name or "", "base_version": base_version,
        "body": body, "caret": caret, "closing": bool(payload.get("closing", False)),
        "title": title, "tags": tags, "wait": wait,
    }


@router.post("/ui/notes/{note_id}/collab/sync")
def ui_notes_collab_sync(
    note_id: int, payload: dict = Body(...), session: Session = Depends(get_session),
):
    """Join, push, pull and heartbeat, all in the one request a device sends
    every ~1.2s while a note is open for editing.

    Four separate endpoints were the other shape this could have taken --
    one to announce presence, one to send an edit, one to ask what changed,
    one to say "still here" -- and on a cadence this tight that would have
    been four round trips doing the work of one. A device that has typed
    nothing this tick still has to report its cursor and pick up anyone
    else's, so there is no version of this feature where the "just checking
    in" request is meaningfully cheaper than the "I typed something" one.

    Delegates everything to collab.handle_sync, which is where the merge and
    the persistence happen -- this function's only job is turning a JSON body
    into arguments it trusts and a 404/422/413 into the cases handle_sync was
    never meant to have an opinion about.
    """
    kwargs = _collab_payload(payload)
    result = collab_svc.handle_sync(session, note_id, **kwargs)
    if result.get("gone"):
        raise HTTPException(404, "note not found")
    return JSONResponse(result)


@router.post("/ui/notes/render")
# The posts composer's Preview tab posts here too, under a name that isn't
# note-specific -- /ui/render is the SAME function, not a second renderer,
# registered under both paths so nothing already linking to /ui/notes/render
# has to change.
@router.post("/ui/render")
def ui_render_markdown(markdown: str = Form("")):
    """Markdown in, the editor's own DOM out.

    The editor cannot render its own markdown: render() is Python, and it is
    the ONLY thing allowed to decide what markup exists in this app. So
    anything that needs to become editor content -- a paste from Word, a table
    pulled out of a spreadsheet -- is turned into markdown on the client and
    rendered here, which means it arrives subject to exactly the escaping, the
    URL checks and the closed vocabulary that a note written by an agent over
    the API is. No second, weaker gatekeeper.

    No session and no state: a pure function over its input.

    link_cards stays OFF. A card is markup no markdown describes, so it must
    not exist inside an editor -- the serializer would have to invent a way to
    write it back. Same reason render() defaults it off; see the note there.
    """
    # A ceiling, because this is reachable from a paste and a paste can be a
    # whole document. Big enough for any note somebody means to write.
    if len(markdown) > 256 * 1024:
        raise HTTPException(413, "that's more than a note")
    return PlainTextResponse(md_svc.render(markdown, link_cards=False))


@router.get("/ui/notes/pulse")
def ui_notes_pulse(archived: str = "", session: Session = Depends(get_session)):
    """A stamp that changes whenever the wall would look different.

    `archived` is `str`, not `int`, for the same reason ui_posts_wall's flags
    are (slice 14B): notes.js's addWallFilters sends every wall filter on
    every request, EMPTY when unset -- `archived=` -- and FastAPI rejects an
    empty string against an `int` with a 422 instead of falling back to the
    default. Since slice 14A started sending it that way, this route 422'd
    for every live wall in every open tab, so no tab ever noticed another
    tab's edit. Parsed the "1"/"true"/"on" way every other flag here is.

    Three numbers, not a list of notes: every open tab polls this, so it has
    to be one aggregate query and a response small enough that asking often
    is cheaper than being wrong.

    The COUNT is not redundant with the timestamp. max(updated_at) goes
    BACKWARDS when the note that was most recently touched is the one that just
    got archived -- the new maximum is some older note -- and a client watching
    only for "is this different from what I had" would read a deletion as
    nothing having happened at all. Together they move on every edit, every
    new note and every archive.

    `latest_id` is the third number, alongside `count` and
    `latest_updated_at` (the same instant `stamp` already folds together,
    spelled out separately so a client -- or a test -- can watch one field
    move without parsing the other). It is what tells a CREATE apart from an
    ARCHIVE on the rare tie: two notes touched in the same wall-clock instant
    (bulk-imported, or a clock with coarse resolution) leave `count` and
    `latest_updated_at` both looking like "one more note appeared" even when
    what actually happened was one archived while a different one, already
    that old, took over the max. max(id) only ever grows when a row is
    actually inserted, so it is the one field a same-timestamp archive can
    never move.

    Filtered to real, live notes: `is_template` is excluded the same as
    `archived_at` is -- a template sits in the library, never on the wall
    (see Note.is_template's own docstring), and editing one should not be
    the thing that makes every open tab refetch a wall that never had it.

    `stamp` is kept for callers that only want "did ANYTHING change" as one
    opaque string (a plain `!=` is cheaper to write than comparing three
    fields) -- it is exactly `f"{latest_updated_at}|{count}"`, unchanged in
    shape from before this field split existed.

    Also carries `editing`, live cursors from collab.py keyed by note id: the
    wall paints a "being edited by <name>" badge from it. Left out of the
    payload entirely when nobody has a note open, rather than sent as `{}` --
    this response is polled by every open tab and the common case is nobody
    editing anything, so the field costs nothing on the wire when it would say
    nothing. A client built before this field existed already ignores unknown
    keys, so adding it here is harmless to it.
    """
    conditions = [
        Note.is_template.is_(False),
        # A project item is never on THIS wall (Projects has its own
        # board), so an item's edit must not make every open Notes tab
        # think the wall changed -- same exclusion list_notes()'s own
        # default kind="note" already gives every other reader of this
        # table.
        Note.kind == "note",
    ]
    if archived in ("1", "true", "on"):
        conditions.append(Note.archived_at.is_not(None))
    else:
        conditions.append(Note.archived_at.is_(None))
        # A note the owner put away (the Archive -- not Trash) is off
        # this wall the same way a trashed one is, so it must not make every
        # open tab think the LIVE wall changed either. See Note.shelved's own
        # docstring in models.py.
        conditions.append(Note.shelved.is_(False))
    newest, count, latest_id = session.execute(
        select(func.max(Note.updated_at), func.count(Note.id), func.max(Note.id))
        .where(*conditions)
    ).one()
    latest_iso = ensure_utc(newest).isoformat() if newest else None
    stamp = f"{latest_iso or '-'}|{count}"
    payload: dict[str, Any] = {
        "stamp": stamp,
        "count": count,
        "latest_id": latest_id,
        "latest_updated_at": latest_iso,
    }
    editing = collab_svc.presence()
    if editing:
        payload["editing"] = {str(note_id): names for note_id, names in editing.items()}
    return JSONResponse(payload, headers=_PULSE_HEADERS)


@router.get("/ui/export")
# Kept at its original address too -- settings.html linked /ui/notes/export
# for two releases before this became "everything", and a bookmark or a
# script that still points there should keep working rather than 404 the
# day this slice ships.
@router.get("/ui/notes/export")
def ui_export_notes(session: Session = Depends(get_session)):
    """Export everything as a zip: notes, posts, projects, actors and API
    keys (never their hashes) -- to the person downloading this, "my stuff"
    means everything they or an agent filed, not just the one table that
    happened to get an export button first.

    Markdown files because a note or post's body already IS markdown source
    -- the export is a copy, not a conversion. Media deliberately not
    included: images live next to the database where the deploy backup
    already covers them, and a zip that balloons with photos stops being the
    thing you casually download.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # The archive is included on purpose: to the person downloading this,
        # "my notes" means everything they wrote, and a note one accidental
        # purge away from gone is the one an export exists to save.
        #
        # Templates get their OWN folder rather than being left out or mixed
        # into "notes" -- they're still the person's own writing, just not
        # captures. `templates=False` on the first two rows keeps an active
        # template out of "notes" (list_notes()'s own default would already
        # do that; spelled out here so the split reads as deliberate next to
        # the row below it); the archive row asks for `templates=None` -- an
        # archived template is a deleted note first, so it belongs with
        # everything else 30 days from gone rather than sorted by what it
        # used to be.
        for folder, archived, templates in (
            ("notes", False, False),
            ("trash", True, None),  # renamed from "archive" -- see CLAUDE.md item 1
            ("templates", False, True),
        ):
            for note in notes_svc.list_notes(
                session, archived=archived, templates=templates, limit=100000
            ):
                name = slugify(note.title, 40) if note.title else "untitled"
                body = f"# {note.title}\n\n{note.body}\n" if note.title else f"{note.body}\n"
                zf.writestr(f"{folder}/{note.id:04d}-{name}.md", body)

        # Project items are notes too (Note.kind="item", see models.py), but
        # they don't belong mixed into "notes" above -- list_notes()'s own
        # default kind="note" already keeps them out of that loop. Each board
        # gets its own project.json (the fields a note has no notion of:
        # colour, icon, position, archived) alongside an items/ folder, one
        # file per active item, so an export reads the same way the board
        # does rather than as a flat pile.
        for project in projects_svc.list_projects(session, archived=None):
            proj_folder = slugify(project.name, 40) if project.name else f"project-{project.id}"
            zf.writestr(
                f"projects/{proj_folder}/project.json",
                json.dumps({
                    "id": project.id, "name": project.name,
                    "description": project.description, "color": project.color,
                    "icon": project.icon, "archived": project.archived_at is not None,
                    "created_at": project.created_at.isoformat() if project.created_at else None,
                }, indent=2),
            )
            for item in project.items:
                note = item.note
                if note is None or note.archived:
                    continue
                name = slugify(note.title, 40) if note.title else "untitled"
                # A YAML-ish front-matter block of everything a Note has no
                # column for (bucket, dates, priority, assignee, ...) --
                # item_to_dict() is the one place that shape is already
                # assembled (the API's own item response), so this reuses it
                # rather than re-listing the same fields a second time.
                fields = projects_svc.item_to_dict(item)
                front_matter = "\n".join(
                    f"{key}: {value}" for key, value in fields.items()
                    if key not in ("body", "title", "tags", "id", "note_id", "project_id")
                )
                body = f"---\n{front_matter}\n---\n\n"
                body += f"# {note.title}\n\n" if note.title else ""
                body += f"{note.body}\n"
                zf.writestr(f"projects/{proj_folder}/items/{note.id:04d}-{name}.md", body)

        # Every post's whole thread, one file per root -- a reply has no
        # export entry of its own, the same "a thread is one card" rule the
        # feed itself follows (see posts_svc.list_posts' roots_only default).
        # Archived roots are included too (`archived=None` would be nicer
        # than two passes, but list_posts' own `archived` parameter is a
        # plain bool -- see its signature -- so this asks for each explicitly
        # rather than growing that parameter's contract for one caller).
        for root in (
            posts_svc.list_posts(session, archived=False, limit=100000)
            + posts_svc.list_posts(session, archived=True, limit=100000)
        ):
            convo = posts_svc.thread(session, root)
            lines: list[str] = []
            for p in convo:
                who = p.author.handle if p.author else (p.source or "unknown")
                when = p.created_at.isoformat() if p.created_at else ""
                lines.append(f"## @{who} -- {when}")
                lines.append("")
                lines.append(p.body or "")
                lines.append("")
            header = f"# {root.title}\n\n" if root.title else ""
            content = header + "\n".join(lines)
            date_str = root.created_at.date().isoformat() if root.created_at else "0000-00-00"
            name = slugify(root.title, 40) if root.title else "untitled"
            zf.writestr(f"posts/{date_str}-{root.id}-{name}.md", content)

        # Actors: every identity a key can speak as or a post can be from.
        zf.writestr("actors.json", json.dumps([
            {
                "id": a.id, "handle": a.handle, "display_name": a.display_name,
                "kind": a.kind, "is_agent": actors_svc.is_agent(a), "color": a.color,
                "created_at": a.created_at.isoformat() if a.created_at else None,
                "last_seen_at": a.last_seen_at.isoformat() if a.last_seen_at else None,
            }
            for a in actors_svc.list_actors(session)
        ], indent=2))

        # API keys: name, prefix, scopes, created, revoked -- NEVER a hash.
        # The prefix is already the "enough to recognise it, not enough to
        # replay it" shape settings.html shows; the hash itself never leaves
        # api_keys.py, and this export is exactly the kind of file that ends
        # up emailed to someone or dropped in a shared folder.
        zf.writestr("api-keys.json", json.dumps([
            {
                "name": k.name, "prefix": k.prefix, "actor": k.actor.handle if k.actor else None,
                "scopes": k.scopes, "created_at": k.created_at.isoformat() if k.created_at else None,
                "revoked_at": k.revoked_at.isoformat() if k.revoked_at else None,
            }
            for k in api_keys_svc.list_keys(session)
        ], indent=2))

        # Every link, explicit and implicit, so a restore elsewhere can rebuild
        # the Linked panels without re-saving every body first.
        from app.models import Link as _Link
        zf.writestr("links.json", json.dumps([
            {
                "src": {"kind": l.src_kind, "id": l.src_id},
                "dst": {"kind": l.dst_kind, "id": l.dst_id},
                "implicit": bool(l.implicit),
                "created_at": l.created_at.isoformat() if l.created_at else None,
            }
            for l in session.scalars(select(_Link).order_by(_Link.id)).all()
        ], indent=2))

    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": content_disposition(f"lifedash-notes-{date.today().isoformat()}.zip", inline=False)},
    )


@router.get("/ui/notes/{note_id}/files.zip")
def ui_note_files_zip(note_id: int, session: Session = Depends(get_session)):
    """Every attachment ON this note, zipped -- the "download all" a person
    reaches for once a note has collected more than one file.

    Which files "are on" a note is exactly the question referenced_assets()
    already answers for the orphan sweep, one body at a time -- assets_in()
    IS that per-body helper (referenced_assets calls it in a loop over every
    Note and Post), so there is nothing to extract here: reusing it is
    reusing the one regex, not restating it.

    Live assets only. A file this note used to reference but no longer does
    is sitting in the 90-day trash for a reason -- an export is not a way
    back in for something the note itself let go of.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")

    filenames = notes_svc.assets_in(note.body or "")
    rows = session.scalars(
        select(NoteAsset).where(
            NoteAsset.filename.in_(filenames), NoteAsset.trashed_at.is_(None)
        )
    ).all() if filenames else []

    buf = io.BytesIO()
    used_names: dict[str, int] = {}
    added = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for row in rows:
            path = notes_svc.asset_path(row.filename)
            if path is None:
                continue
            # original_name for the human, the random on-disk name only as a
            # fallback for the rare row that somehow has none.
            base_name = os.path.basename((row.original_name or row.filename).strip() or row.filename)
            count = used_names.get(base_name, 0)
            used_names[base_name] = count + 1
            # First one keeps its plain name; a collision (two uploads that
            # both happened to be called "report.pdf") gets numbered rather
            # than silently overwriting the first inside the archive.
            name = base_name if count == 0 else f"{count}-{base_name}"
            zf.write(path, arcname=name)
            added += 1

    if added == 0:
        raise HTTPException(404, "no files on this note")

    buf.seek(0)
    zip_name = f"{slugify(note.title, 40) if note.title else f'note-{note.id}'}-files.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": content_disposition(zip_name, inline=False)},
    )


@router.get("/ui/notes/wall")
def ui_notes_wall(
    request: Request, tag: str = "", q: str = "", archived: str = "", shelf: str = "",
    order: str = "", session: Session = Depends(get_session),
):
    """The wall on its own, for a client that knows its tiles are stale.

    `archived`/`shelf` are `str`, not `int` (see ui_notes_pulse and slice
    14B): notes.js sends them EMPTY when unset, and an empty string against
    an `int` is a 422, not a default. That 422 is why, from v1.40.0 until
    this line, closing a note never refreshed the wall behind it.

    A GET, unlike every other wall response in this file, because it asks for
    the current state rather than reporting the result of a write. Two callers
    need exactly that and neither may POST to get it: the editor, when a save
    failed or lost the response-ordering race and it can no longer say what the
    tiles should look like; and the sync poller, which asks on a timer.

    `archived`/`shelf` because Trash and the Archive are each a wall too, and
    the filters a refresh sends come from the two bare hidden inputs at the
    top of #notes-wall -- which neither view has. A refresh that forgot them
    would swap Trash or the Archive out for the live wall.

    `order` is the third caller this route actually needs it for: notes_body.
    html's own "Date"/"My order" chips are plain hx-get links onto this exact
    route, carrying ?order= explicitly -- see _resolve_note_order.
    """
    return _notes_response(
        request, session, tag=tag or None, q=q or None,
        archived=archived in ("1", "true", "on"), shelf=shelf in ("1", "true", "on"),
        order=order or None, push_url=True,
    )


@router.post("/ui/notes/reorder")
def ui_reorder_note(
    request: Request, note_id: int = Form(...), before_id: str = Form(""),
    wall: WallView = Depends(),
    session: Session = Depends(get_session),
):
    """Persist one drag from the wall's "My order" view. See
    reorder_note() in services/notes.py for the pinned-block clamp and the
    gap-based positioning scheme -- this route is a thin wrapper around it:
    parse `before_id` (empty means "end of the note's own block"), call it,
    commit, and answer with the wall re-rendered.

    Always re-rendered in order="custom": a drag can only ever have happened
    there (notes.js hides every tile's `draggable` attribute in "Date" --
    see note_tile.html), so there is nothing to resolve from the cookie or
    the request here the way _notes_response's other callers do.

    A `before_id` that doesn't parse as an integer is treated exactly like
    an empty one -- reorder_note()'s own "falls back to append" rule already
    covers a value that parses but no longer names a live note (a delete
    that raced the drag), so this only has to keep a garbage STRING from
    reaching it as an int at all.
    """
    before = int(before_id) if before_id.strip().lstrip("-").isdigit() else None
    notes_svc.reorder_note(session, note_id, before)
    session.commit()
    return _notes_response(request, session, **wall.kwargs(order="custom"))


@router.post("/ui/notes/{note_id}/editing")
def ui_open_note_editor(
    note_id: int, request: Request, session: Session = Depends(get_session),
):
    """Return the standalone editor modal for one note -- NOT a re-render of
    the wall. The wall's tiles are absolutely positioned by notes.js's masonry
    pass, and swapping #notes-wall to open an editor would have re-laid out
    every other note on the screen just to look at one of them. The modal is a
    sibling of #notes-wall, not a replacement for it, so opening one never
    moves anything already on screen; only an actual edit (autosaved into
    #notes-wall) does.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    # The homepage feed's "last opened": a card opens through this same route,
    # and opening a card counts as opening its PROJECT, not a note.
    if note.kind == "item" and note.item is not None:
        _touch_recent(session, request, "projects", note.item.project_id)
    elif note.kind == "note":
        _touch_recent(session, request, "notes", note.id)
    # _note_editor_ctx folds in the project strip (partials/item_strip.html)
    # when this note is a Kanban card (note.kind == "item") -- opening one
    # from the board (projects.js's card-click handler) hits this exact
    # route, unchanged, so the strip has to be added here rather than in a
    # second copy of this handler under /ui/projects.
    return templates.TemplateResponse(
        request, "partials/note_editor_modal.html", _note_editor_ctx(session, note),
    )


@router.post("/ui/notes/{note_id}/pin")
def ui_pin_note(
    note_id: int, request: Request, wall: WallView = Depends(),
    session: Session = Depends(get_session),
):
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    # A toggle: pinning is how a note is kept in sight, and unpinning has to be
    # the same button or the wall slowly fills with things pinned last March.
    notes_svc.update_note(session, note, pinned=not note.pinned)
    session.commit()
    return _notes_response(request, session, **wall.kwargs())


@router.post("/ui/notes/{note_id}/color")
def ui_color_note(
    note_id: int, request: Request, color: str = Form(""),
    wall: WallView = Depends(),
    session: Session = Depends(get_session),
):
    """The ring around a note. An empty colour clears it, which is how the
    picker's selected swatch turns itself off -- see notes_svc.clean_color,
    which also decides what counts as a colour at all."""
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    notes_svc.update_note(session, note, color=color)
    session.commit()
    return _notes_response(request, session, **wall.kwargs())


@router.post("/ui/notes/{note_id}/task")
def ui_toggle_note_task(
    request: Request, note_id: int, index: int = Form(...),
    wall: WallView = Depends(),
    session: Session = Depends(get_session),
):
    """Tick a to-do straight from the tile.

    Writes the change into the note's markdown rather than holding it in the
    DOM: the body is the note, and a checkbox that only looked ticked until the
    next reload would be worse than one that doesn't move at all.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    if not notes_svc.toggle_task(session, note, index):
        raise HTTPException(422, f"note {note_id} has no task at index {index}")
    session.commit()
    return _notes_response(request, session, **wall.kwargs())


@router.post("/ui/notes/{note_id}/duplicate")
def ui_duplicate_note(
    note_id: int, request: Request, session: Session = Depends(get_session),
):
    """A quiet copy, opened straight into its own editor.

    Same body, tags and colour as the original -- create_note() already
    reconciles the machine-managed `files` tag from the body it's handed, so
    a copy of an attachment-bearing note keeps that tag with zero extra work
    here. Never pinned: pinning is a decision about ONE note, not something a
    copy should inherit just because the original had it made.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")

    title = (note.title or "").strip()
    copy = notes_svc.create_note(
        session,
        body=note.body or "",
        title=f"Copy of {title}" if title else "Copy of untitled",
        tags=list(note.tags or []),
        pinned=False,
        color=note.color,
        source="ui",
    )
    session.commit()
    # Same HX-Redirect pattern every other write in this app uses. Landing on
    # /notes?note=<id> rather than swapping a fragment in place is what opens
    # the copy in the editor -- section_page's own `note` query param already
    # does that (see the notes branch below), so this reuses it rather than
    # growing a second way to open a note server-side.
    return _post_redirect(request, f"/notes?note={copy.id}")


@router.post("/ui/notes/{note_id}/delete")
def ui_delete_note(
    note_id: int, request: Request, wall: WallView = Depends(),
    session: Session = Depends(get_session),
):
    """The button still says Delete, and the note still leaves the wall the
    instant this fires -- no confirmation dialog, because there's a real undo
    now rather than a dialog standing in for one. What actually happens is
    archive_note(): 30 days to change your mind, in Settings -> Notes archive,
    before it's gone for good."""
    if not notes_svc.archive_note(session, note_id):
        raise HTTPException(404, "note not found")
    session.commit()
    return _notes_response(request, session, **wall.kwargs())


@router.post("/ui/notes/{note_id}/restore")
def ui_restore_note(
    note_id: int, request: Request, session: Session = Depends(get_session),
):
    if not notes_svc.restore_note(session, note_id):
        raise HTTPException(404, "note not found or not archived")
    session.commit()
    # Always re-renders the ARCHIVE view: this route is only ever called from
    # there, and the note that was just restored has to visibly leave the list
    # it was clicked from.
    return _notes_response(request, session, archived=True)


@router.post("/ui/notes/{note_id}/archive")
def ui_toggle_note_archive(
    note_id: int, request: Request, on: str = Form(...),
    wall: WallView = Depends(), session: Session = Depends(get_session),
):
    """Archive / un-archive: The owner's own "put this away" shelf from,
    kept apart from Delete/Trash above (archive_note()/restore_note()) --
    see Note.shelved's own docstring in models.py for why they're two
    columns rather than one.

    Same "on"=1/0 toggle shape /template already uses, for the same reason:
    one editor button whose label flips server-side (note_editor_modal.html)
    depending on which way it currently points, plus one wall-tile action
    that only ever archives (its own inverse lives on the archive page next
    to Trash's own Restore, see ui_notes_wall's `shelf=1`).

    Archiving (on=1) re-renders the LIVE wall the note just left, same as
    /delete does; un-archiving (on=0) re-renders the Archive view, same as
    /restore re-renders Trash -- the only place either half of this route is
    ever called from is the side the note is currently leaving.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    if on == "1":
        if not notes_svc.shelve_note(session, note_id):
            raise HTTPException(409, "note can't be archived")
        session.commit()
        return _notes_response(request, session, **wall.kwargs())
    if not notes_svc.unshelve_note(session, note_id):
        raise HTTPException(409, "note can't be un-archived")
    session.commit()
    return _notes_response(request, session, shelf=True)


@router.post("/ui/notes/{note_id}/shelf-trash")
def ui_trash_from_shelf(
    note_id: int, request: Request, session: Session = Depends(get_session),
):
    """The Archive page's own "move to trash" action -- archive_note()
    already clears `shelved` on its way in (see its own docstring), so this
    is nothing more than that same Trash write, re-rendering the Archive
    view it was clicked from."""
    if not notes_svc.archive_note(session, note_id):
        raise HTTPException(404, "note not found")
    session.commit()
    return _notes_response(request, session, shelf=True)


@router.post("/ui/notes/asset/{filename}/delete")
def ui_delete_asset(
    filename: str, request: Request, session: Session = Depends(get_session),
):
    """Purge one removed attachment now, from the archive."""
    notes_svc.delete_asset_now(session, filename)
    session.commit()
    return _notes_response(request, session, archived=True)


@router.post("/ui/notes/archive/empty")
def ui_empty_archive(request: Request, session: Session = Depends(get_session)):
    """Empty the whole archive: archived notes AND removed attachments.

    Irreversible by definition -- it is the button whose entire purpose is to
    skip the grace period -- so the confirmation is on the page, not here.

    templates=None: an archived template is still in this same archive (see
    ui_export_notes's own comment on the same split) and this button's whole
    job is emptying it completely, not emptying everything except whatever
    used to be a template.
    """
    for note in notes_svc.list_notes(session, archived=True, templates=None):
        notes_svc.delete_note(session, note.id)
    notes_svc.empty_asset_trash(session)
    session.commit()
    return _notes_response(request, session, archived=True)


@router.post("/ui/notes/upload")
async def ui_upload_note_image(
    request: Request, file: UploadFile = File(...),
    relative_path: str = Form(""), session: Session = Depends(get_session),
):
    """Paste or drop anything into a note.

    Returns the markdown to splice into the body rather than the note itself:
    the file belongs wherever the caret was, and the open editor is the only
    thing that knows where that is. Images come back as an image tag,
    everything else as a link that renders as a download chip.

    `relative_path` carries a dropped FOLDER's internal path (trip/day1/x.jpg).
    It is display text only -- it becomes the link label so a dropped tree still
    reads like one -- and never touches the filesystem; the stored name is
    always random.

    Images and everything else part ways right here, before a single byte is
    read. An image is bounded to MAX_UPLOAD_BYTES (12MB) and read whole --
    cheap, and it always was. Anything else has no real cap any more (see
    MAX_ATTACHMENT_BYTES) and is streamed straight to disk by
    store_upload_stream() instead: `await file.read()` on a body that could
    legitimately be gigabytes would hold the whole thing in memory before
    ever checking a limit, which is a guaranteed OOM on this app's little
    server. Streaming enforces the cap DURING the transfer instead.
    """
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    original_name = relative_path or file.filename
    try:
        if notes_svc.is_image(content_type):
            data = await file.read()
            asset = notes_svc.store_upload(
                session, data=data, content_type=content_type, original_name=original_name,
            )
        else:
            asset = await notes_svc.store_upload_stream(
                session, upload=file, content_type=content_type, original_name=original_name,
            )
    except notes_svc.UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()

    url = f"/media/{asset.filename}"
    label = (relative_path or file.filename or "file").strip()[:120]
    if notes_svc.is_image(asset.content_type):
        alt = label.rsplit(".", 1)[0][:60]
        return {"url": url, "markdown": f"![{alt}](%s)" % url, "is_image": True,
                "label": label, "size": asset.size_bytes}
    # Square brackets in a filename would close the markdown link early and
    # leave the rest of the name loose in the paragraph.
    safe_label = label.replace("[", "(").replace("]", ")")
    return {"url": url, "markdown": f"[{safe_label}]({url})", "is_image": False,
            "label": label, "size": asset.size_bytes}


@router.post("/ui/notes/{note_id}/attach")
def ui_attach_to_note(
    note_id: int, request: Request, markdown: str = Form(...),
    wall: WallView = Depends(),
    session: Session = Depends(get_session),
):
    """Append already-uploaded markdown to a saved note's body.

    This is the read-only tile's drop target. The modal has a live editor
    that knows where the caret is; a tile on the wall is server-rendered
    HTML with no editor attached, so "where does it go" has exactly one
    sensible answer -- the end.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    addition = (markdown or "").strip()
    if addition:
        body = (note.body or "").rstrip()
        notes_svc.update_note(
            session, note, body=f"{body}\n\n{addition}" if body else addition,
            actor_device=_device_name(request), actor_source="ui",
        )
        session.commit()
    return _notes_response(request, session, **wall.kwargs())


# --------------------------------------------------------------------- templates
#
# The library: notes moved off the wall to be reused instead of rewritten.
# services/notes.py's set_template()/use_template() own the actual flag flip
# and the dated copy; these four routes are the library's own read (list,
# preview) and its two writes (the note modal's "Save as template" toggle,
# and "Use template" from the preview). Registered here, well before
# section_page's bare `/{slug}` -- see test_new_routes_are_registered_before_
# the_bare_slug_route's own convention for why that ordering is load-bearing
# and not just tidy.


@router.get("/ui/notes/tags.json")
def ui_notes_tags_json(request: Request, session: Session = Depends(get_session)):
    """Every tag currently in use on a note, as a plain list -- the backing
    list for the note editor's own `#tag` autocomplete (slice 9E), the exact
    counterpart of `/ui/posts/tags.json` above for the Notes wall instead of
    the feed. Hidden-tags aware for the same reason that route is: a note
    editor offering a tag this device has chosen not to see on the wall back
    to itself as a suggestion is the same small surprise either way."""
    hidden = set(_device_view(request)["hidden_note_tags"])
    tags = [name for name, _ in notes_svc.all_tags(session) if name not in hidden]
    return JSONResponse(tags)


@router.get("/ui/notes/templates")
def ui_notes_templates(request: Request, session: Session = Depends(get_session)):
    """The library overlay's list view: one card per template, most recently
    touched first -- same ordering list_notes() already gives everything
    else, reused rather than re-derived. The empty state is the template's
    own onboarding: there is no separate "how do I make one" page, so the
    library itself has to say where the button lives.
    """
    rows = [
        {
            "id": t.id, "title": t.title,
            "snippet": md_svc.plain_text(t.body, 140),
            "updated_at": t.updated_at,
        }
        for t in notes_svc.list_notes(session, templates=True, archived=False)
    ]
    return templates.TemplateResponse(
        request, "partials/notes_templates_list.html", {"templates": rows},
    )


@router.get("/ui/notes/templates/{note_id}")
def ui_notes_template_preview(
    note_id: int, request: Request, session: Session = Depends(get_session),
):
    """The preview a card opens into: the rendered body plus Use/Edit/Move
    back/Delete. Rendered through the same `note_markdown_cards` filter the
    wall's own tile uses in the template below -- this is read-only chrome
    around a note body, not a second renderer.

    404s for a note that either doesn't exist or isn't (or is no longer) a
    template -- the library never links to one it wouldn't also list, and a
    stale card left open in another tab from before a "Move back to notes"
    should not go on posing as a template preview after.
    """
    note = session.get(Note, note_id)
    if note is None or not note.is_template:
        raise HTTPException(404, "template not found")
    return templates.TemplateResponse(
        request, "partials/notes_template_preview.html", {"note": note},
    )


@router.post("/ui/notes/{note_id}/template")
def ui_set_note_template(
    note_id: int, request: Request, on: str = Form(""),
    wall: WallView = Depends(),
    session: Session = Depends(get_session),
):
    """The note modal's "Save as template" / "Remove from templates" toggle.

    Answers with the wall partial, same as pin/colour/task above -- the note
    just left (or rejoined) the wall, and notes.js holds this exactly like it
    holds an autosave's own response: applied once, on the way out of the
    modal, rather than swapped in behind it.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    notes_svc.set_template(session, note, on in ("1", "true", "on"))
    session.commit()
    return _notes_response(request, session, **wall.kwargs())


@router.post("/ui/notes/templates/{note_id}/use")
def ui_use_note_template(
    note_id: int, request: Request, session: Session = Depends(get_session),
):
    """"Use template": a dated copy, opened straight into its own editor --
    same HX-Redirect-to-/notes?note=<id> pattern ui_duplicate_note already
    uses, reused rather than growing a second way to land in the editor
    server-side (see section_page's own `note` query param)."""
    note = session.get(Note, note_id)
    if note is None or not note.is_template:
        raise HTTPException(404, "template not found")
    copy = notes_svc.use_template(session, note, actor_device=_device_name(request))
    session.commit()
    return _post_redirect(request, f"/notes?note={copy.id}")


# --------------------------------------------------------------------- history
#
# Read/restore only -- nothing here decides WHEN a revision gets written; see
# update_note()'s own snapshot/coalesce rule in services/notes.py for that.


@router.get("/ui/notes/{note_id}/history")
def ui_note_history(
    note_id: int, request: Request, session: Session = Depends(get_session),
):
    """The history panel's list view, newest first. A read-only fragment,
    same trust contract as the file-viewer's own preview partial: rendered
    and escaped server-side, safe to inject into the overlay directly."""
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    revisions = session.scalars(
        select(NoteRevision)
        .where(NoteRevision.note_id == note_id)
        .order_by(NoteRevision.saved_at.desc())
    ).all()
    rows = [
        {
            "id": rev.id,
            "saved_at": rev.saved_at,
            "device": rev.device or "Unnamed device",
            "source": notes_svc.REVISION_SOURCE_LABELS.get(rev.source, rev.source),
            "hint": notes_svc.revision_size_hint(rev.body),
        }
        for rev in revisions
    ]
    return templates.TemplateResponse(
        request, "partials/note_history_list.html", {"revisions": rows},
    )


@router.get("/ui/notes/{note_id}/history/{rev_id}")
def ui_note_history_view(
    note_id: int, rev_id: int, request: Request, session: Session = Depends(get_session),
):
    """One past version, rendered through the same markdown.render() gate a
    live note's body gets (note_markdown_cards, in templating.py) -- a
    revision is old user- or agent-written content, exactly as untrusted as
    the body it once was."""
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    rev = session.get(NoteRevision, rev_id)
    # Must belong to THIS note -- a revision id is guessable (sequential,
    # unscoped by note), and without this check a URL for one note's history
    # would show a page for whichever OTHER note last claimed that id.
    if rev is None or rev.note_id != note_id:
        raise HTTPException(404, "revision not found")
    return templates.TemplateResponse(
        request, "partials/note_history_view.html",
        {"rev_title": rev.title, "rev_body": rev.body, "rev_id": rev.id},
    )


@router.post("/ui/notes/{note_id}/history/{rev_id}/restore")
def ui_note_history_restore(
    note_id: int, rev_id: int, request: Request, session: Session = Depends(get_session),
):
    """Restore is a NORMAL save through update_note() -- body/title/tags from
    the revision, actor_source="restore" -- which is what makes the
    PRE-restore state itself get snapshotted by the same machinery every
    other write goes through: a restore is its own undo, for free.

    If a collab session is open on this note, its own persist path is not
    involved at all -- this is a plain write through update_note(), and
    collab.py's _fold_external_write already exists to adopt exactly that
    shape of change (an agent's PATCH, the old non-collab editor endpoint,
    and now this) into the live session on its next sync. Nothing here needs
    to know collab exists.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    rev = session.get(NoteRevision, rev_id)
    if rev is None or rev.note_id != note_id:
        raise HTTPException(404, "revision not found")

    notes_svc.update_note(
        session, note, body=rev.body, title=rev.title, tags=list(rev.tags or []),
        actor_device=_device_name(request), actor_source="restore",
    )
    session.commit()
    # Same HX-Redirect-to-the-editor pattern ui_duplicate_note uses: the
    # server-rendered modal reopens on /notes?note=<id> showing exactly what
    # was just restored, rather than this route trying to patch the open
    # editor's DOM from outside notes.js's own state.
    return _post_redirect(request, f"/notes?note={note_id}")


# ----------------------------------------------------------------------- posts


def _posts_section(session: Session) -> Section:
    section = session.scalar(select(Section).where(Section.kind == "posts"))
    if section is None:
        raise HTTPException(404, "posts section not found")
    return section


def _posts_response(
    request: Request, session: Session, *, tag: str | None = None,
    q: str | None = None, archived: bool = False, limit: int = POSTS_PER_PAGE,
    author: str | None = None, mentions: bool = False, unread: bool = False,
) -> Any:
    """Re-render the whole feed after a write, for the same reason the notes
    wall does it: archiving a post moves the tag rail's counts and the archive
    count as well as removing a card, and three fragments agreeing is harder to
    guarantee than one block being rendered once.

    Also carries the sidebar's own Posts badge as an OOB tail (slice 14B,
   ): every caller of this function is either a write a real htmx
    request drove (which already applies an OOB sibling on its own) or
    ui_posts_wall, the GET pulse.js's own apply() refetches when it notices
    the feed moved -- and that path does its own swap by hand (see
    pulse.js's apply()), so the badge riding along in the SAME response is
    what lets it move in that swap too, rather than waiting on this tab's
    next poll tick or the next full navigation. One extra query
    (posts_svc.unseen_count) per call -- paid already by every write's
    existing re-render, and now also by a pulse refresh, which only happens
    when the feed's own fingerprint changed, not on every 10s tick."""
    section = _posts_section(session)
    body = templates.TemplateResponse(
        request, "partials/posts_body.html",
        _posts_context(
            session, section, request, tag=tag, q=q, archived=archived, limit=limit,
            author=author, mentions=mentions, unread=unread,
        ),
    )
    me = actors_svc.current(session, request)
    hidden_tags = _device_view(request)["hidden_note_tags"]
    unseen = posts_svc.unseen_count(session, me, hidden_tags) if me else 0
    oob = templates.TemplateResponse(
        request, "partials/posts_badge_oob.html", {"unseen": unseen},
    )
    body.body += oob.body
    body.headers["content-length"] = str(len(body.body))
    return body


def _post_card_response(
    request: Request, session: Session, post: Post, *, tag: str | None = None,
    author: str | None = None, q: str | None = None, archived: bool = False,
    thread: bool = False,
) -> Any:
    """Re-render exactly one card -- the fast path react() and reply() take
    instead of _posts_response's whole-wall rebuild. `post` is whichever post
    is ON SCREEN as a card; _card_root resolves it to the root that actually
    owns the swap (see that function's own note)."""
    section = _posts_section(session)
    root = _card_root(session, post)
    owner = actors_svc.current(session, request)
    return templates.TemplateResponse(
        request, "partials/post_card.html",
        _post_card_ctx(
            session, root, section, owner=owner,
            active_tag=notes_svc.clean_tag(tag) if tag else "",
            active_author=actors_svc.clean_handle(author) if author else "",
            query=q or "", archived_view=archived, thread=thread, request=request,
        ),
    )


@router.get("/ui/actors.json")
def ui_actors_json(session: Session = Depends(get_session)):
    """Every actor, as `[{handle, display_name, kind}]` -- the backing list
    for a posts editor `@mention` autocomplete (slice 6D leaves the popover
    itself for a follow-up; this route is the piece a popover would fetch
    once per page load and cache, since this list changes about as often as
    the Agents panel does).

    Not `/api/v1/actors` (there isn't one) and not behind a write key: this is
    UI-only, the same trust boundary as every other bare `/ui/...json` route
    in this file (e.g. ui_projects_json below), read-only and carrying
    nothing a key could misuse.
    """
    return JSONResponse([
        {
            "handle": a.handle, "display_name": a.display_name, "kind": a.kind,
            "is_agent": actors_svc.is_agent(a),
        }
        for a in actors_svc.list_actors(session)
    ])


@router.get("/ui/posts/tags.json")
def ui_posts_tags_json(request: Request, session: Session = Depends(get_session)):
    """Every tag currently in use on a post, as a plain list -- the same
    backing list for a `#tag` autocomplete (see ui_actors_json's own note on
    why the popover itself is a follow-up). Hidden-tag aware like every other
    tag listing in this file (_notes_context's own available_tags is
    deliberately NOT filtered, for the same reason spelled out there --
    hiding a tag from the wall isn't refusing to let you type it -- but a
    post composer offering a tag this device has chosen not to see back to
    itself as a suggestion is a different kind of surprise than a note's tag
    field doing the same, so this one filters)."""
    hidden = set(_device_view(request)["hidden_note_tags"])
    tags = [name for name, _ in posts_svc.all_tags(session) if name not in hidden]
    return JSONResponse(tags)


@router.post("/ui/posts")
def ui_create_post(
    request: Request, title: str = Form(""), body: str = Form(""),
    tags: str = Form(""), tag: str = Form(""), q: str = Form(""),
    session: Session = Depends(get_session),
):
    """The composer's Post button. Writes as whoever this device acts as
    (actors_svc.current -- the device's assigned actor, or the owner for a device
    nobody has assigned); the UI carries no key of its own (see module
    docstring's "acts as the owner" rule), unlike /api/v1/posts, which writes as
    whichever key called it.

    A blank body is refused WITHOUT a round trip: the textarea itself carries
    `required` (post_composer.html), so a browser with JS intact never even
    sends this request empty. This still guards the case that leaves open --
    a body that is nothing but whitespace, which `required` does not catch --
    by quietly re-rendering the wall unchanged rather than filing an empty
    post. No toast either way: an empty post was never "an error", just
    nothing to do.
    """
    me = actors_svc.current(session, request)
    clean_body = (body or "").strip()
    if clean_body:
        posts_svc.create_post(
            session, body=body, title=(title or "").strip() or None,
            tags=[t for t in tags.replace(",", " ").split() if t], author=me,
        )
        session.commit()
    return _posts_response(request, session, tag=tag or None, q=q or None)


@router.post("/ui/posts/{post_id}/reply")
def ui_reply_to_post(
    post_id: int, request: Request, body: str = Form(""),
    tag: str = Form(""), author: str = Form(""), q: str = Form(""),
    archived: str = Form(""), thread: str = Form(""),
    session: Session = Depends(get_session),
):
    """The inline reply box under a card. `post_id` is whichever post the box
    opened under -- a root in the feed, or any post at all on the thread page
    -- and becomes the new reply's PARENT; create_post() works out the actual
    thread root from there. The response swaps just that thread's card (see
    _post_card_response), never the whole wall: a reply changes one thread's
    reply count and reply preview, nothing else on the page.

    `thread` is a hidden field the card itself sets (post_card.html), not
    something read off the URL -- htmx's POST here carries no query string of
    its own, so the ONLY way this route knows "the page I'm answering is the
    thread view, show every reply back" is the card telling it so directly.
    """
    parent = session.get(Post, post_id)
    if parent is None:
        raise HTTPException(404, "post not found")
    clean_body = (body or "").strip()
    if clean_body:
        me = actors_svc.current(session, request)
        posts_svc.create_post(session, body=body, author=me, parent=parent)
        session.commit()
        session.refresh(parent)
    return _post_card_response(
        request, session, parent, tag=tag or None, author=author or None,
        q=q or None, archived=bool(archived), thread=bool(thread),
    )


@router.post("/ui/posts/{post_id}/edit")
def ui_edit_post(
    post_id: int, request: Request, title: str = Form(""), body: str = Form(""),
    tag: str = Form(""), author: str = Form(""), q: str = Form(""),
    archived: str = Form(""), thread: str = Form(""),
    session: Session = Depends(get_session),
):
    """The card menu's "Edit", root or reply -- the current actor's own
    posts only (whoever this device acts as, see actors_svc.current). The
    server refuses on a post whose author is anyone else even if the button
    that reaches this route somehow got clicked anyway (post_card.html
    already never renders it for anyone else's post -- this is the actual
    guard, that markup is just the courtesy of not offering a control that
    would 403).

    update_post() re-derives tags from the new body the same way a note's own
    edit does, and calls _after_write() so a mention added or removed by the
    edit still fans out to the right inbox -- an edited post is not exempt
    from the rules a freshly-created one follows.
    """
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    me = actors_svc.current(session, request)
    if me is None or post.author_id != me.id:
        raise HTTPException(403, "only the author can edit this post")
    # A reply has no title of its own anywhere in this UI -- update_post()
    # only touches `title` when it's not None, so a reply's edit passes None
    # through rather than an empty string that would otherwise clear a title
    # a reply was never given a field to set in the first place.
    new_title = (title or "").strip() or None if post.parent_id is None else None
    posts_svc.update_post(session, post, body=body, title=new_title)
    session.commit()
    session.refresh(post)
    return _post_card_response(
        request, session, post, tag=tag or None, author=author or None,
        q=q or None, archived=bool(archived), thread=bool(thread),
    )


@router.post("/ui/posts/{post_id}/delete")
def ui_delete_post(
    post_id: int, request: Request,
    tag: str = Form(""), author: str = Form(""), q: str = Form(""),
    archived: str = Form(""), thread: str = Form(""),
    session: Session = Depends(get_session),
):
    """A reply's own "Delete" -- hard, with no undo, unlike a root post's
    Archive/"Move to trash" above it (see post_card.html's header buttons).
    Roots keep the softer verb; only a reply can be hard-deleted here, since a
    root carries a whole thread underneath it that Archive already handles
    honestly. The current actor's own replies only, same 403 as
    ui_edit_post above.

    reply_count on the reply's own root is decremented so the thread's own
    "N replies" pill stays correct; the reaction/mention/inbox rows this
    reply owns cascade at the database (see models.py's ondelete=CASCADE on
    each of their post_id/parent_id/root_id columns, enforced because
    app/db.py turns PRAGMA foreign_keys on for every connection) -- nothing
    here has to delete them by hand.
    """
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    if post.root_id is None:
        raise HTTPException(400, "only a reply can be deleted -- archive a root post instead")
    me = actors_svc.current(session, request)
    if me is None or post.author_id != me.id:
        raise HTTPException(403, "only the author can delete this post")

    root = session.get(Post, post.root_id)
    session.delete(post)
    if root is not None:
        root.reply_count = max(0, (root.reply_count or 0) - 1)
    session.commit()

    # The reply lived INSIDE its root's card (wall teaser or thread view --
    # see post_card.html's own comment on why a reply never gets a card of
    # its own), so the swap that removes it is always a re-render of the
    # ROOT's card, exactly what react()/reply() above already do.
    if root is None:
        return _posts_response(request, session, tag=tag or None, q=q or None,
                               archived=bool(archived))
    session.refresh(root)
    return _post_card_response(
        request, session, root, tag=tag or None, author=author or None,
        q=q or None, archived=bool(archived), thread=bool(thread),
    )


@router.post("/ui/posts/{post_id}/react")
def ui_react_to_post(
    post_id: int, request: Request, value: int = Form(...),
    tag: str = Form(""), author: str = Form(""), q: str = Form(""),
    archived: str = Form(""), thread: str = Form(""),
    session: Session = Depends(get_session),
):
    """👍/👎 on any card, root or reply. The current actor's own reaction
    (whoever this device acts as, see actors_svc.current) -- react()'s
    toggle/replace rule (see services/posts.py) means clicking the
    same thumb twice removes it, same as every other reaction control in
    this app. `thread` -- see ui_reply_to_post's own note on why it has to
    ride along as a value the card sets rather than something read off a URL
    this POST never carries."""
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    if value not in (1, -1):
        raise HTTPException(422, "value must be 1 or -1")
    me = actors_svc.current(session, request)
    if me is not None:
        posts_svc.react(session, post, me, value)
        session.commit()
    return _post_card_response(
        request, session, post, tag=tag or None, author=author or None,
        q=q or None, archived=bool(archived), thread=bool(thread),
    )


@router.post("/ui/posts/{post_id}/pin")
def ui_pin_post(
    post_id: int, request: Request, on: str = Form(""),
    tag: str = Form(""), q: str = Form(""), archived: str = Form(""),
    session: Session = Depends(get_session),
):
    """Pin/Unpin. Re-renders the WHOLE wall, not just the card: pinning moves
    where the post sits (pinned floats to the top, see list_posts'
    pinned_first default), so the one card that changed is not the only
    thing on the page that just became wrong."""
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    posts_svc.pin(session, post, on in ("1", "true", "on"))
    session.commit()
    return _posts_response(request, session, tag=tag or None, q=q or None,
                           archived=bool(archived))


@router.post("/ui/posts/{post_id}/archive")
def ui_archive_post(
    post_id: int, request: Request, tag: str = Form(""), q: str = Form(""),
    archived: str = Form(""),
    session: Session = Depends(get_session),
):
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    posts_svc.archive(session, post)
    session.commit()
    return _posts_response(request, session, tag=tag or None, q=q or None,
                           archived=bool(archived))


@router.post("/ui/posts/{post_id}/unarchive")
def ui_unarchive_post(
    post_id: int, request: Request, tag: str = Form(""), q: str = Form(""),
    archived: str = Form(""),
    session: Session = Depends(get_session),
):
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    posts_svc.unarchive(session, post)
    session.commit()
    return _posts_response(request, session, tag=tag or None, q=q or None,
                           archived=bool(archived))


@router.get("/ui/posts/wall")
def ui_posts_wall(
    request: Request, tag: str = "", q: str = "", author: str = "",
    archived: str = "", mentions: str = "", unread: str = "",
    limit: str = "", session: Session = Depends(get_session),
):
    """pulse.js's own refresh target (`data-pulse-refresh`): the same wall
    _posts_response renders after a write, reachable as a plain GET so a poll
    that noticed the feed moved can ask for the current page again with
    whatever filters this tab already has active.

    `archived`/`mentions`/`unread` are `str`, not `bool`/`int` (slice 14B,
   ): section_posts.html's own `data-pulse-refresh` prints
    `archived={{ '1' if archived_view else '' }}` -- an empty string, not an
    omitted param, for every plain feed view -- and FastAPI 422s an `int`
    query param on an empty string rather than falling back to its default.
    That meant this route 422'd on EVERY poll for the one view most people
    actually sit on (no tag, no filters, no mentions/unread), so pulse's own
    feed refresh had never once succeeded there; only a filtered/mentions/
    unread view ever sent a non-empty value and worked by accident. `in
    ("1", "true", "on")` matches how every other boolean-ish query param in
    this file already reads a plain GET's string value (see mentions_on/
    unread_on in section_page just below).
    """
    limit = _int_or(limit, POSTS_PER_PAGE)
    archived_on = archived in ("1", "true", "on")
    mentions_on = mentions in ("1", "true", "on")
    unread_on = unread in ("1", "true", "on")
    return _posts_response(
        request, session, tag=tag or None, q=q or None, author=author or None,
        archived=archived_on, mentions=mentions_on, unread=unread_on,
        limit=max(POSTS_PER_PAGE, min(limit, 1000)),
    )


@router.get("/ui/posts/pulse")
def ui_posts_pulse(request: Request, session: Session = Depends(get_session)):
    """A stamp that changes whenever the feed would look different -- the
    same three-number shape /ui/notes/pulse answers with (see that route's
    own docstring for why count/latest_id/latest_updated_at are three fields
    rather than one opaque string), plus `unseen`, which notes has no
    equivalent of: pulse.js paints that straight into #sidebar-badge-posts so
    the badge moves the instant a poll notices, not on this tab's next full
    navigation.

    Roots only (a reply changing does move `latest_updated_at`/`count` on
    ITS thread's root implicitly through reply_count, but is not itself
    counted here -- same "one card per thread" rule list_posts' own
    roots_only default keeps) and hidden-tags aware, so a device hiding a tag
    never polls its way into noticing a post it would not otherwise see.
    """
    hidden = _device_view(request)["hidden_note_tags"]
    stmt = select(func.max(Post.updated_at), func.count(Post.id), func.max(Post.id)).where(
        Post.archived_at.is_(None), Post.root_id.is_(None),
    )
    for raw in hidden:
        cleaned = notes_svc.clean_tag(raw)
        if cleaned:
            stmt = stmt.where(~Post.tags.cast(String).like(f'%"{cleaned}"%'))
    newest, count, latest_id = session.execute(stmt).one()
    me = actors_svc.current(session, request)
    unseen = posts_svc.unseen_count(session, me, hidden) if me else 0
    return JSONResponse({
        "count": count,
        "latest_id": latest_id,
        "latest_updated_at": ensure_utc(newest).isoformat() if newest else None,
        "unseen": unseen,
    }, headers=_PULSE_HEADERS)


# -------------------------------------------------------------------- projects
#
# Kanban boards over the Notes table -- see services/projects.py's own module
# docstring for the "an item IS a note" shape this whole UI leans on. Opening
# a card reuses the plain note editor modal wholesale (ui_open_note_editor
# below, unchanged), with a project strip (partials/item_strip.html) folded in
# only when note.kind == "item" -- see _note_editor_ctx.


def _item_strip_ctx(session: Session, item: ProjectItem) -> dict[str, Any]:
    """Everything partials/item_strip.html needs, keyed so it can be handed
    straight to a TemplateResponse whether the caller is the strip's own
    field/dependency routes (a bare fragment) or _note_editor_ctx folding it
    into the editor modal's own context.

    `strip_project`, not `project` -- section_projects.html's own context
    already owns `project` for the board currently being VIEWED, which is not
    always the same request as an item's editor being open (a deep link, or a
    stale tab), so this never risks clobbering it.
    """
    strip_project = item.project
    buckets = list(session.scalars(
        select(Bucket).where(Bucket.project_id == strip_project.id).order_by(Bucket.position)
    ).all())
    # Every other live item on this board, as a plain list rather than a
    # search-as-you-type picker -- BRIEF_3B asks for "search items in the
    # same project"; a board is a handful of cards, not a corpus worth a
    # server round trip per keystroke to filter, so a <select> does the same
    # job with no JS of its own.
    sibling_items = list(session.scalars(
        select(ProjectItem)
        .where(ProjectItem.project_id == strip_project.id, ProjectItem.id != item.id)
    ).all())
    return {
        "note": item.note,
        "item": item,
        "strip_project": strip_project,
        "buckets": buckets,
        "priorities": projects_svc.PRIORITIES,
        "actors": actors_svc.list_actors(session),
        "deps": projects_svc.dependencies_of(session, item),
        "sibling_items": sibling_items,
    }


def _note_editor_ctx(session: Session, note: Note) -> dict[str, Any]:
    """The context every opener of the note editor modal shares -- factored
    out so ui_open_note_editor and _projects_context's own ?item= deep link
    can't drift on what a card's editor needs beyond a plain note's."""
    ctx: dict[str, Any] = {
        "note": note,
        "available_tags": [name for name, _ in notes_svc.all_tags(session)],
        "note_colors": notes_svc.NOTE_COLORS,
    }
    if note.kind == "item" and note.item is not None:
        ctx.update(_item_strip_ctx(session, note.item))
    return ctx


def _calendar_weeks(year: int, month: int) -> list[list[date]]:
    """Six Mon-Sun rows (42 dates) covering `month`, padded with the tail of
    the previous month and the head of the next -- always six, never five or
    four, so the grid's own height never jumps between months (a template
    checking `date.month != month` is what tells a padding cell from a real
    one, see projects_calendar.html)."""
    first = date(year, month, 1)
    start = first - timedelta(days=first.weekday())  # Monday on/before the 1st
    return [
        [start + timedelta(days=7 * week + day) for day in range(7)]
        for week in range(6)
    ]


def _add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    """`month` (1-12) shifted by `delta` months, carrying into `year`."""
    zero_based = (month - 1) + delta
    return year + zero_based // 12, zero_based % 12 + 1


def _projects_context(
    session: Session, section: Section, request: Request, *,
    project_id: int | None = None, view: str = "board", item_id: int | None = None,
    month: str | None = None, sort: str = "position", direction: str = "asc",
    due: str | None = None, archived: bool = False,
    filters: dict[str, str] | None = None, group: str = "none", density: str = "comfortable",
) -> dict[str, Any]:
    """The grid (no project chosen) or one board -- mirrors _notes_context's
    own "everything the page and every write's re-render need" role, see
    _projects_response below for the write-time half of that mirror.

    `archived` only ever changes what the GRID lists -- same "a small text
    link, not a whole second page" shape as the Notes wall's own archive
    toggle -- a board that's already open never becomes the archived list
    underneath you just because ?archived=1 is sitting in the URL from a
    back button."""
    device_view = _device_view(request)
    hidden_tags = set(device_view["hidden_note_tags"])
    projects = projects_svc.list_projects(session, archived=False)
    project = session.get(Project, project_id) if project_id else None
    # A gone or archived board falls back to the grid -- same "the link is
    # older than the thing" tolerance _notes_context's own ?note= handling
    # extends to a deleted note, rather than a 404 for a bookmarked URL.
    if project is not None and project.archived_at is not None:
        project = None

    # Active for the switcher/tabs whenever a board is open; the archived
    # list ONLY when the grid itself is asking to see it -- see the
    # docstring above.
    grid_projects = projects_svc.list_projects(session, archived=True) if (project is None and archived) else projects

    # ONE combined items query across every grid card, rather than
    # project_progress()+project_counts() each running their own _all_items()
    # per project -- see grid_summaries()'s own docstring for the statement
    # count this replaces (8 queries PER PROJECT CARD -> a constant 4 total).
    summaries = projects_svc.grid_summaries(session, grid_projects)

    ctx: dict[str, Any] = {
        "section": section,
        "projects": projects,
        "grid_projects": grid_projects,
        "archived_view": archived,
        "project": project,
        "view": view if view in ("board", "list", "gantt", "calendar") else "board",
        "progress": {pid: s["progress"] for pid, s in summaries.items()},
        # The grid card's own meta row (items/overdue/updated) -- only ever
        # rendered when no project is open, but cheap enough (comes off the
        # same grid_summaries() pass progress already pays for above) that
        # computing it unconditionally beats threading "are we on the grid"
        # through this function just to skip it.
        "counts": {pid: s["counts"] for pid, s in summaries.items()},
        "note_colors": notes_svc.NOTE_COLORS,
        # For due_label() (templating.py) on the board/list/calendar views
        # below -- one read of the clock shared by every item's label rather
        # than each template re-deriving "today" its own way.
        "today_date": local_today(),
    }

    if project is not None:
        # Fetched ONCE for the whole request and handed to every view below
        # (table/board/calendar/gantt_rows all accept a pre-fetched `items`)
        # -- each of those used to run its own _all_items() (1 select + 3
        # selectinload) even though they're all reading the SAME open
        # project's items in the same request. This is the other half of the
        # statement-count fix grid_summaries() above starts (see
        # AUDIT_FINDINGS_round2_g.md's perf table: board/list/gantt/calendar
        # were all running 2-3x more of these than they needed to).
        project_items = projects_svc.items_for_project(session, project.id)

        # Slice 9A's filter bar: the same options row (assignee/tag chips)
        # regardless of view, built off an UNFILTERED table() pass -- a chip
        # for a value the active filter just hid would otherwise vanish from
        # its own disclosure the moment you used it, which is how you'd end
        # up unable to ever clear it again.
        all_rows = projects_svc.table(session, project, hidden_tags=hidden_tags, items=project_items)
        ctx["filter_assignees"] = sorted({r["assignee"] for r in all_rows if r["assignee"]})
        ctx["filter_tags"] = sorted({t for r in all_rows for t in r["tags"] if t != "files"})
        ctx["filters"] = filters or {}
        ctx["board_group"] = group
        ctx["board_density"] = density
        ctx["priorities"] = projects_svc.PRIORITIES
        # The quick-add popover's own bucket select needs this in every view,
        # not only List's own (which used to query it itself) -- "+ Add" from
        # anywhere is the whole point of that popover (slice 9A).
        ctx["buckets"] = list(session.scalars(
            select(Bucket).where(Bucket.project_id == project.id).order_by(Bucket.position)
        ).all())

        if ctx["view"] == "list":
            rows = projects_svc.table(
                session, project, sort=sort, direction=direction, hidden_tags=hidden_tags,
                filters=filters, items=project_items,
            )
            # The Calendar's own "+N more" link (?due=YYYY-MM-DD) -- a plain
            # substring of the list rather than a service-level filter, since
            # this is a client-of-a-client one-off view, not a shape any
            # other reader of table() needs.
            if due:
                rows = [r for r in rows if r["due_date"] == due]
            ctx["rows"] = rows
            ctx["due_filter"] = due
            ctx["sort"] = sort
            ctx["direction"] = direction
        elif ctx["view"] == "board":
            board_data = projects_svc.board(
                session, project, hidden_tags=hidden_tags, filters=filters, items=project_items,
            )
            ctx["board"] = board_data
            ctx["board_lanes"] = _board_lanes(board_data, group)
        elif ctx["view"] == "calendar":
            today = local_today()
            try:
                year, mon = (int(p) for p in (month or "").split("-", 1))
                date(year, mon, 1)  # raises ValueError on an out-of-range month
            except ValueError:
                year, mon = today.year, today.month
            ctx["calendar"] = projects_svc.calendar(
                session, project, year, mon, hidden_tags=hidden_tags, items=project_items,
            )
            ctx["calendar_year"] = year
            ctx["calendar_month"] = mon
            ctx["calendar_today"] = today
            ctx["calendar_weeks"] = _calendar_weeks(year, mon)
            prev_year, prev_mon = _add_months(year, mon, -1)
            next_year, next_mon = _add_months(year, mon, 1)
            ctx["calendar_prev"] = f"{prev_year:04d}-{prev_mon:02d}"
            ctx["calendar_next"] = f"{next_year:04d}-{next_mon:02d}"
        elif ctx["view"] == "gantt":
            today = local_today()
            ctx["gantt"] = projects_svc.gantt_rows(
                session, project, hidden_tags=hidden_tags, items=project_items,
            )
            ctx["gantt_mode"] = device_view.get("gantt_mode", "Day")
            # The Unscheduled tray's own "Schedule" button -- start=today,
            # due=today+3, computed once here rather than in JS so it reads
            # the server's own clock, same as everything else in
            # services/projects.py that calls utcnow() rather than trusting
            # the browser's.
            ctx["gantt_today"] = today.isoformat()
            ctx["gantt_default_due"] = (today + timedelta(days=3)).isoformat()
            # The "Add dependency" picker's two selects -- table() rather
            # than a second bespoke query, since it already builds exactly
            # {id, title} (plus everything else, unused here) per live item
            # on this board, sorted for a human to scan a dropdown of.
            ctx["gantt_items"] = projects_svc.table(
                session, project, sort="title", hidden_tags=hidden_tags, items=project_items,
            )

    if item_id is not None:
        wanted = session.get(Note, item_id)
        if wanted is not None and wanted.kind == "item" and wanted.archived_at is None:
            ctx["open_note"] = wanted
            ctx.update(_note_editor_ctx(session, wanted))

    return ctx


def _projects_response(
    request: Request, session: Session, *, project_id: int | None, view: str = "board",
    sort: str = "position", direction: str = "asc", month: str | None = None,
) -> Any:
    """The write-time half of _projects_context's mirror of _notes_response:
    every board mutation (a drag, a field edit, a bucket added/renamed/
    deleted, a project created/renamed/archived) re-renders #projects-body
    and nothing else, the same "one fragment, every write" contract the wall
    keeps for #notes-wall.

    A write never carries its own ?assignee=/?group=/etc. (projects.js's own
    htmx.ajax calls only ever send bucket_id/before_id/field/value) -- the
    filter bar and swimlane grouping the person was looking at survive a
    drag or an edit ONLY because this reads them back off the SAME
    lifedash_view cookie the page itself just wrote (see section_page's own
    "projects" branch), same as _resolve_posts_sort's own reasoning for why a
    react/reply/pin re-render still lands in whatever sort the feed was in.

    Also carries the sidebar's own Projects badge as an OOB tail (slice 14E,
    same shape as _posts_response's own): every caller here is
    either a board write (already applying an OOB sibling itself, same as any
    htmx-driven request) or ui_projects_body, the GET pulse.js's own apply()
    refetches when it notices THIS board's item fingerprint moved -- and that
    path does its own swap by hand (see pulse.js's apply()), so the badge
    riding along in the SAME response is what lets it move in that swap too,
    rather than waiting on the next full navigation. One extra query
    (projects_svc.overdue, which is a single SELECT with a selectinload of
    each item's note -- roughly two queries) per call, paid already by every
    board write's existing re-render and now also by a board's own pulse
    refresh, which only fires when that board's own fingerprint changed, not
    on every 10s tick.

    Deliberately NOT wired into /ui/projects/{id}/pulse (unlike Posts' own
    pulse, which paints `unseen` via data-pulse-badge on every tick): that
    route polls every 10s for as long as a board stays open, fingerprint
    match or not, so adding a global overdue() query there would mean paying
    for it on a clock instead of on a write -- exactly the "chase the clock"
    cost this slice's brief says not to add speculatively. The result is two
    related gaps this fragment does NOT close, both left alone on purpose:
    a card that becomes overdue only because midnight passed moves nothing
    until some write re-renders a board, and completing an overdue card on
    a DIFFERENT board than the one open in this tab doesn't move THIS tab's
    badge either, since this board's own pulse fingerprint didn't change."""
    section = session.scalar(select(Section).where(Section.kind == "projects"))
    device_view = _device_view(request)
    filters = _resolve_board_filters(request, project_id, {k: None for k in _BOARD_FILTER_KEYS})
    ctx = _projects_context(
        session, section, request, project_id=project_id, view=view, sort=sort,
        direction=direction, month=month, filters=filters,
        group=device_view.get("board_group", "none"),
        density=device_view.get("board_density", "comfortable"),
    )
    body = templates.TemplateResponse(request, "partials/projects_body.html", ctx)
    hidden_tags = set(device_view["hidden_note_tags"])
    overdue_count = len(projects_svc.overdue(session, hidden_tags=hidden_tags))
    oob = templates.TemplateResponse(
        request, "partials/projects_badge_oob.html", {"overdue": overdue_count},
    )
    body.body += oob.body
    body.headers["content-length"] = str(len(body.body))
    return body


def _parse_item_field(
    session: Session, item: ProjectItem, field: str, value: str,
) -> dict[str, Any]:
    """Turns one (field, value) pair off the editor strip or a table row into
    the kwargs update_item() understands -- one place to keep the strip's own
    vocabulary and the service's in step, rather than duplicating this
    per-field parsing in both ui_set_item_field and any other future caller."""
    if field == "title":
        # The inline rename on a board card / list row (projects.js). A blank
        # title would silently CLEAR the note's title (update_note strips and
        # stores None), which a stray Enter in an emptied field must never do.
        if not value.strip():
            raise HTTPException(400, "title is required")
        return {"title": value.strip()[:200]}
    if field == "bucket_id":
        if not value:
            raise HTTPException(400, "bucket_id is required")
        return {"bucket_id": int(value)}
    if field in ("start_date", "due_date"):
        return {field: date.fromisoformat(value) if value else None}
    if field == "priority":
        return {"priority": value}
    if field == "milestone":
        return {"milestone": value in ("1", "true", "on")}
    if field == "estimate_hours":
        return {"estimate_hours": float(value) if value else None}
    if field == "assignee":
        actor = session.scalar(select(Actor).where(Actor.handle == value)) if value else None
        return {"assignee": actor}
    raise HTTPException(400, f"unknown field {field!r}")


@router.post("/ui/projects")
def ui_create_project(
    request: Request, name: str = Form(""), description: str = Form(""),
    color: str = Form(""), icon: str = Form(""),
    session: Session = Depends(get_session),
):
    """"+ New project" -- always a full reload onto the fresh board (never an
    htmx swap of #projects-body), same reasoning as /ui/notes/start's own
    redirect: the new board's own switcher chip, tabs and three seeded
    buckets are not shaped like a partial re-render of whatever was on
    screen a second ago."""
    project = projects_svc.create_project(
        session, name=name, description=description, color=color or None, icon=icon or None,
    )
    session.commit()
    return _post_redirect(request, f"/projects?project={project.id}")


@router.get("/ui/projects/people")
def ui_projects_people(q: str = "", session: Session = Depends(get_session)):
    """The assignee picker's autocomplete source (static/assignee_picker.js):
    people whose display name contains `q`, case-insensitive. `exact` is true
    when one of them IS the typed name, so the picker knows whether to offer
    "Add <name>"."""
    people = actors_svc.search_people(session, q)
    typed = q.strip().lower()
    return JSONResponse({
        "people": [
            {"handle": a.handle, "name": a.display_name, "color": a.color} for a in people
        ],
        "exact": bool(typed) and any((a.display_name or "").strip().lower() == typed for a in people),
    }, headers={"Cache-Control": "no-store"})


@router.post("/ui/projects/people")
def ui_projects_add_person(name: str = Form(""), session: Session = Depends(get_session)):
    """The picker's "Add <name>": the person with that exact name if one
    exists, else a new one (display name only, no API key). The picker then
    assigns the returned handle through the normal field/bulk routes."""
    try:
        actor, created = actors_svc.find_or_create_person(session, name)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    session.commit()
    return JSONResponse(
        {"handle": actor.handle, "name": actor.display_name, "created": created},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/ui/projects/{project_id}/edit")
def ui_edit_project(
    project_id: int, request: Request,
    name: str = Form(None), description: str = Form(None),
    color: str = Form(None), icon: str = Form(None), col_width: str = Form(None),
    view: str = Form("board"),
    session: Session = Depends(get_session),
):
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    try:
        projects_svc.update_project(
            session, project, name=name, description=description, color=color, icon=icon,
            col_width=col_width,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    session.commit()
    return _projects_response(request, session, project_id=project_id, view=view)


@router.post("/ui/projects/{project_id}/archive")
def ui_archive_project(project_id: int, request: Request, session: Session = Depends(get_session)):
    """Archiving drops a board off the switcher -- same "reversible, not
    gone" shape as archiving a note -- so this always lands back on the grid
    rather than trying to keep #projects-body pointed at a board that just
    left it."""
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    projects_svc.archive_project(session, project)
    session.commit()
    return _post_redirect(request, "/projects")


@router.post("/ui/projects/{project_id}/restore")
def ui_restore_project(project_id: int, request: Request, session: Session = Depends(get_session)):
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    projects_svc.restore_project(session, project)
    session.commit()
    return _post_redirect(request, f"/projects?project={project.id}")


@router.post("/ui/projects/{project_id}/buckets")
def ui_add_bucket(
    project_id: int, request: Request, name: str = Form(...), view: str = Form("board"),
    session: Session = Depends(get_session),
):
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    projects_svc.add_bucket(session, project, name)
    session.commit()
    return _projects_response(request, session, project_id=project_id, view=view)


@router.post("/ui/projects/buckets/{bucket_id}/rename")
def ui_rename_bucket(
    bucket_id: int, request: Request, name: str = Form(...), view: str = Form("board"),
    session: Session = Depends(get_session),
):
    bucket = session.get(Bucket, bucket_id)
    if bucket is None:
        raise HTTPException(404, "bucket not found")
    projects_svc.rename_bucket(session, bucket, name)
    session.commit()
    return _projects_response(request, session, project_id=bucket.project_id, view=view)


@router.post("/ui/projects/buckets/{bucket_id}/wip")
def ui_set_bucket_wip(
    bucket_id: int, request: Request, limit: str = Form(""), view: str = Form("board"),
    session: Session = Depends(get_session),
):
    bucket = session.get(Bucket, bucket_id)
    if bucket is None:
        raise HTTPException(404, "bucket not found")
    projects_svc.set_wip_limit(session, bucket, int(limit) if limit.strip() else None)
    session.commit()
    return _projects_response(request, session, project_id=bucket.project_id, view=view)


@router.post("/ui/projects/buckets/{bucket_id}/done")
def ui_set_bucket_done(
    bucket_id: int, request: Request, on: str = Form(""), view: str = Form("board"),
    session: Session = Depends(get_session),
):
    """Marks (or unmarks) the ONE column whose items count as finished --
    see Bucket.is_done's own docstring. Setting the flag directly rather than
    through a service function: nothing else in services/projects.py touches
    this column outside create_project's own seeding, and a one-line setter
    earns its keep less than the comment explaining why it doesn't exist."""
    bucket = session.get(Bucket, bucket_id)
    if bucket is None:
        raise HTTPException(404, "bucket not found")
    bucket.is_done = on in ("1", "true", "on")
    session.flush()
    session.commit()
    return _projects_response(request, session, project_id=bucket.project_id, view=view)


@router.post("/ui/projects/buckets/{bucket_id}/delete")
def ui_delete_bucket(
    bucket_id: int, request: Request, move_to: int = Form(...), view: str = Form("board"),
    session: Session = Depends(get_session),
):
    bucket = session.get(Bucket, bucket_id)
    target = session.get(Bucket, move_to)
    if bucket is None or target is None or target.project_id != bucket.project_id:
        raise HTTPException(404, "bucket not found")
    try:
        projects_svc.delete_bucket(session, bucket, target)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    session.commit()
    return _projects_response(request, session, project_id=target.project_id, view=view)


@router.post("/ui/projects/buckets/reorder")
def ui_reorder_bucket(
    request: Request, bucket_id: int = Form(...), before_id: str = Form(""),
    project: int = Form(...), view: str = Form("board"),
    session: Session = Depends(get_session),
):
    """The column strip's own drag, via a second Sortable instance
    (`handle: .board-col-head`, see projects.js) sitting alongside the
    per-column card lists -- same gap-integer reorder as a card's own drag,
    scoped to buckets instead of items."""
    bucket = session.get(Bucket, bucket_id)
    if bucket is None:
        raise HTTPException(404, "bucket not found")
    before_bucket = session.get(Bucket, int(before_id)) if before_id else None
    projects_svc.reorder_bucket(session, bucket, before_bucket)
    session.commit()
    return _projects_response(request, session, project_id=project, view=view)


@router.post("/ui/projects/items/{item_id}/move")
def ui_move_item(
    item_id: int, request: Request, bucket_id: int = Form(...), before_id: str = Form(""),
    project: int = Form(...), view: str = Form("board"),
    session: Session = Depends(get_session),
):
    """A card's own drag -- projects.js's Sortable `onEnd` posts here with
    the column it landed in and the card it should now sit directly above
    (blank for "bottom of the column"). `over_wip` isn't read back from this
    response directly; the re-rendered board carries `.is-over-wip` on
    whichever column earned it (see services/projects.py's own board())."""
    item = session.get(ProjectItem, item_id)
    bucket = session.get(Bucket, bucket_id)
    if item is None or bucket is None:
        raise HTTPException(404, "item or bucket not found")
    before_item = session.get(ProjectItem, int(before_id)) if before_id else None
    try:
        projects_svc.move_item(session, item, bucket, before_item)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    session.commit()
    return _projects_response(request, session, project_id=project, view=view)


@router.post("/ui/projects/items/{item_id}/field")
def ui_set_item_field(
    item_id: int, request: Request, field: str = Form(...), value: str = Form(""),
    # Present (and non-empty) only when this POST came from the table's own
    # inline controls -- the editor strip never sends them (see
    # partials/item_strip.html), which is the switch below uses to decide
    # whether to hand back the whole re-rendered board/table or just its own
    # fragment. See _projects_response's own docstring for why a table edit
    # needs the bigger swap: a due-date or priority change can move or
    # resort the very row it came from.
    project: int = Form(None), view: str = Form(""),
    session: Session = Depends(get_session),
):
    """One field, one write -- shared by the list view's inline selects/date
    inputs and the item editor's project strip (partials/item_strip.html).
    Deliberately never touches note.title/body/tags/pinned/color/archived
    (see _parse_item_field): every field this route knows how to set lands on
    the ProjectItem row only, through update_item()'s own kwargs split, which
    is what keeps a due-date edit from bumping the note's own `updated_at` --
    see tests/test_phase116_projects_ui.py's own assertion of exactly that.
    """
    item = session.get(ProjectItem, item_id)
    if item is None:
        raise HTTPException(404, "item not found")
    kwargs = _parse_item_field(session, item, field, value)
    try:
        projects_svc.update_item(session, item, actor_device=_device_name(request), actor_source="ui", **kwargs)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    session.commit()
    if project:
        return _projects_response(request, session, project_id=project, view=view or "list")
    return templates.TemplateResponse(
        request, "partials/item_strip.html", _item_strip_ctx(session, item),
    )


@router.post("/ui/projects/items/{item_id}/dates")
def ui_set_item_dates(
    item_id: int, request: Request,
    start_date: str = Form(""), due_date: str = Form(""),
    # Present (and non-empty) only from the Unscheduled tray's own "Schedule"
    # button (partials/projects_gantt.html) -- a plain htmx post that wants
    # the whole board back so the item it just dated slides out of the tray
    # and onto the chart. The chart's own drag (projects.js's onDateChange)
    # never sends them: it already redrew its own SVG bar by the time this
    # fires, and only wants JSON back to confirm the write stuck (or a
    # status to revert the drag and toast on).
    project: int = Form(None), view: str = Form(""),
    # The calendar's own drag-to-reschedule (projects_calendar.html +
    # projects.js's calendar Sortable group): a chip dropped on a new day
    # sends only due_date plus this flag, and the SHIFT that keeps the
    # item's duration constant is computed HERE, server-side, off the item's
    # OWN prior start/due -- never trust a client-computed start_date for
    # this, because two chips dragged back to back would each need to see
    # the other's write to shift correctly, which only the server can do.
    keep_duration: bool = Form(False),
    session: Session = Depends(get_session),
):
    """One write, both ends of a bar -- unlike the list view's own /field
    route, which only ever touches one date at a time (see
    _parse_item_field)."""
    item = session.get(ProjectItem, item_id)
    if item is None:
        raise HTTPException(404, "item not found")
    try:
        start = date.fromisoformat(start_date) if start_date else None
        due = date.fromisoformat(due_date) if due_date else None
    except ValueError:
        raise HTTPException(422, "start_date/due_date must be YYYY-MM-DD")
    if keep_duration and due is not None and not start_date:
        # Duration is the gap between the item's OWN existing start/due (both
        # already set is what the calendar ever shows a draggable chip for);
        # anything else has nothing to preserve, so due moves alone.
        if item.start_date is not None and item.due_date is not None:
            start = due - (item.due_date - item.start_date)
        else:
            start = item.start_date
    try:
        projects_svc.update_item(
            session, item, actor_device=_device_name(request), actor_source="ui",
            start_date=start, due_date=due,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    session.commit()
    if project:
        return _projects_response(request, session, project_id=project, view=view or "gantt")
    return JSONResponse({
        "id": item.id,
        "start_date": item.start_date.isoformat() if item.start_date else None,
        "due_date": item.due_date.isoformat() if item.due_date else None,
    })


@router.get("/ui/projects/{project_id}/gantt.json")
def ui_projects_gantt_json(
    project_id: int, request: Request, session: Session = Depends(get_session),
):
    """The Gantt view's own data feed -- projects.js fetches this on
    `htmx:afterSettle` (see that file) rather than the partial embedding the
    tasks inline, so a re-init after a dependency add/remove or a device's
    hidden tags changing always reflects the current board without the
    server having to hand-roll Frappe's own task shape into the template
    twice. `today` rides along so the chart's own scroll-to-today and the
    "Today" button agree with the server's clock rather than the browser's."""
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    hidden_tags = set(_device_view(request)["hidden_note_tags"])
    data = projects_svc.gantt_rows(session, project, hidden_tags=hidden_tags)
    return JSONResponse({
        "tasks": data["tasks"], "unscheduled": data["unscheduled"],
        "today": local_today().isoformat(),
    })


@router.post("/ui/projects/gantt-mode")
def ui_set_gantt_mode(request: Request, mode: str = Form("Day")):
    """Persists the Gantt zoom level to the `gantt_mode` key of the
    lifedash_view cookie -- see device.py's own GANTT_MODES. A 204: the
    chart itself is already re-drawn client-side (Frappe's own
    change_view_mode, see projects.js) by the time this fires, so there is
    nothing left for a response body to carry."""
    device_view = device_svc.read(request.cookies.get(device_svc.COOKIE_NAME) if request else None)
    payload = device_svc.serialize_view(device_view, gantt_mode=mode)
    response = Response(status_code=204)
    response.set_cookie(
        device_svc.COOKIE_NAME, payload,
        max_age=device_svc.COOKIE_MAX_AGE, path="/", samesite="lax",
    )
    return response


@router.post("/ui/projects/density")
def ui_set_board_density(request: Request, density: str = Form("comfortable")):
    """Persists the card-density toggle to the `board_density` key of the
    lifedash_view cookie -- see device.py's own DENSITY_VALUES. A 204, same
    reasoning as ui_set_gantt_mode above: projects.js toggles the
    `.is-compact` class on the board itself the moment the button is
    clicked, so nothing here needs to hand anything back for the page to
    redraw with."""
    device_view = device_svc.read(request.cookies.get(device_svc.COOKIE_NAME) if request else None)
    payload = device_svc.serialize_view(device_view, board_density=density)
    response = Response(status_code=204)
    response.set_cookie(
        device_svc.COOKIE_NAME, payload,
        max_age=device_svc.COOKIE_MAX_AGE, path="/", samesite="lax",
    )
    return response


@router.post("/ui/projects/items/{item_id}/delete")
def ui_delete_item(item_id: int, request: Request, session: Session = Depends(get_session)):
    item = session.get(ProjectItem, item_id)
    if item is None:
        raise HTTPException(404, "item not found")
    project_id = item.project_id
    projects_svc.delete_item(session, item)
    session.commit()
    return _post_redirect(request, f"/projects?project={project_id}")


@router.post("/ui/projects/{project_id}/quick-add")
def ui_quick_add_item(
    project_id: int, request: Request, title: str = Form(...),
    bucket_id: int = Form(None), due_date: str = Form(""), view: str = Form("board"),
    session: Session = Depends(get_session),
):
    """The header's own "+" popover (slice 9A) -- a title, an optional bucket
    and an optional due date, straight to a new card with no editor modal in
    the way. `bucket_id` omitted (or not on this project) falls back to the
    board's first bucket, same "Backlog, usually" default ItemIn's own
    docstring gives the API's create_item_api. Re-renders the whole board
    (not just the strip that changed) so the new card's own highlight
    (projects.js's own quick-add wiring) has something freshly swapped-in to
    animate."""
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    bucket = session.get(Bucket, bucket_id) if bucket_id else None
    if bucket is None or bucket.project_id != project.id:
        buckets = list(session.scalars(
            select(Bucket).where(Bucket.project_id == project.id).order_by(Bucket.position)
        ).all())
        if not buckets:
            raise HTTPException(422, "project has no buckets")
        bucket = buckets[0]
    parsed_due = date.fromisoformat(due_date) if due_date else None
    item = projects_svc.create_item(session, project, bucket, title=title, due_date=parsed_due)
    session.commit()
    response = _projects_response(request, session, project_id=project_id, view=view)
    # A hint for projects.js's own quick-add wiring (never read by the
    # server again) -- it flashes whichever `.board-card[data-item-id]`
    # carries this id right after the swap, the same "show me what just
    # happened" courtesy the notes wall's own instant-create gives a fresh
    # card there.
    response.headers["HX-Trigger"] = json.dumps({"projects:quick-added": item.id})
    return response


@router.post("/ui/projects/items/bulk")
def ui_bulk_update_items(
    request: Request, ids: str = Form(...), action: str = Form(...), value: str = Form(""),
    project: int = Form(...), view: str = Form("board"),
    session: Session = Depends(get_session),
):
    """The floating action bar's own route (slice 9A) -- `ids` is
    comma-separated (projects.js's own selection Set, joined once rather than
    one form field per card), scoped to `project` the same defensive way the
    API's own bulk_update_items_api is: an id from a DIFFERENT board (or a
    stray non-digit) is silently skipped, never a 404 for the whole batch."""
    item_ids: list[int] = []
    for raw in ids.split(","):
        raw = raw.strip()
        if raw.isdigit():
            item_ids.append(int(raw))
    items = [
        item for item in (session.get(ProjectItem, i) for i in item_ids)
        if item is not None and item.project_id == project
    ]
    try:
        projects_svc.bulk_update(session, items, action, value)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    session.commit()
    return _projects_response(request, session, project_id=project, view=view)


@router.post("/ui/projects/items/{item_id}/deps")
def ui_add_item_dependency(
    item_id: int, request: Request, blocker_id: int = Form(...),
    # Present (and non-empty) only from the Gantt header's own "Add
    # dependency" form (partials/projects_gantt.html) -- the strip's picker
    # never sends them, same switch ui_set_item_field already makes between
    # its bare-fragment and whole-board answers, for the same reason: a new
    # edge can move a dependency arrow anywhere on the chart, not just
    # inside whichever card's editor happened to be open.
    project: int = Form(None), view: str = Form(""),
    session: Session = Depends(get_session),
):
    """`blocker_id` must finish before `item_id` starts -- see
    add_dependency()'s own from/to naming in services/projects.py, flipped
    here into "blocked by" language because that's the one direction either
    picker offers (the strip's own blocked_by select, or the Gantt header's
    from/to pair built the same way -- see _projects_context's own
    `gantt_items`); nothing in this slice builds the other side's picker,
    same "one direction is enough for a first cut" call the brief leaves
    open for 3C)."""
    item = session.get(ProjectItem, item_id)
    blocker = session.get(ProjectItem, blocker_id)
    if item is None or blocker is None or item.project_id != blocker.project_id:
        raise HTTPException(404, "item not found")
    try:
        projects_svc.add_dependency(session, blocker, item)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    session.commit()
    if project:
        return _projects_response(request, session, project_id=project, view=view or "gantt")
    return templates.TemplateResponse(request, "partials/item_strip.html", _item_strip_ctx(session, item))


@router.post("/ui/projects/items/{item_id}/deps/{blocker_id}/delete")
def ui_remove_item_dependency(
    item_id: int, blocker_id: int, request: Request,
    project: int = Form(None), view: str = Form(""),
    session: Session = Depends(get_session),
):
    item = session.get(ProjectItem, item_id)
    blocker = session.get(ProjectItem, blocker_id)
    if item is None or blocker is None:
        raise HTTPException(404, "item not found")
    projects_svc.remove_dependency(session, blocker, item)
    session.commit()
    if project:
        return _projects_response(request, session, project_id=project, view=view or "gantt")
    return templates.TemplateResponse(request, "partials/item_strip.html", _item_strip_ctx(session, item))


@router.get("/ui/projects/{project_id}/body")
def ui_projects_body(
    project_id: int, request: Request, view: str = "board",
    sort: str = "position", dir: str = "asc", month: str | None = None,
    session: Session = Depends(get_session),
):
    """pulse.js's own `data-pulse-refresh` target -- the same fragment
    _projects_response renders after a write, reachable as a plain GET so a
    poll that noticed the board moved can ask for the current state again
    with whatever view (and, for List, sort; for Calendar, month) this tab
    has open. Also the Calendar view's own prev/next/today navigation --
    those are plain hx-get links carrying `?month=YYYY-MM` into this same
    route, no separate handler needed."""
    return _projects_response(
        request, session, project_id=project_id, view=view, sort=sort, direction=dir, month=month,
    )


@router.get("/ui/projects/{project_id}/pulse")
def ui_projects_pulse(
    project_id: int, request: Request, session: Session = Depends(get_session),
):
    """The same three-number shape /ui/notes/pulse and /ui/posts/pulse both
    answer with (see either's own docstring for why count/latest_id/
    latest_updated_at rather than one opaque stamp) -- scoped to one board's
    own live items, hidden-tags aware like every other reader in
    services/projects.py. Also carries `editing`, same shape and same
    "left out entirely when empty" rule as /ui/notes/pulse's own -- pulse.js's
    generic paintEditing (see data-pulse-editing on #projects-body) paints it
    onto whichever `[data-note-id]` board card it names."""
    hidden = _device_view(request)["hidden_note_tags"]
    note_ids = list(session.scalars(
        select(ProjectItem.note_id).where(ProjectItem.project_id == project_id)
    ).all())
    stmt = (
        select(func.max(ProjectItem.updated_at), func.count(ProjectItem.id), func.max(ProjectItem.id))
        .join(ProjectItem.note)
        .where(ProjectItem.project_id == project_id, Note.archived.is_(False))
    )
    for raw in hidden:
        cleaned = notes_svc.clean_tag(raw)
        if cleaned:
            stmt = stmt.where(~Note.tags.cast(String).like(f'%"{cleaned}"%'))
    newest, count, latest_id = session.execute(stmt).one()
    payload: dict[str, Any] = {
        "count": count or 0,
        "latest_id": latest_id,
        "latest_updated_at": ensure_utc(newest).isoformat() if newest else None,
    }
    # The project's own settings (column width, name, colour) live on the row,
    # not on an item: folded into pulse.js's fingerprint via the same
    # `board_updated_at` slot Lists uses, so a settings save reaches other devices.
    proj = session.get(Project, project_id)
    if proj is not None and proj.updated_at:
        payload["board_updated_at"] = ensure_utc(proj.updated_at).isoformat()
    editing = collab_svc.presence(note_ids) if note_ids else {}
    if editing:
        payload["editing"] = {str(note_id): names for note_id, names in editing.items()}
    return JSONResponse(payload, headers=_PULSE_HEADERS)


# ------------------------------------------------------------------- bookmarks


def _bookmarks_context(session: Session, section: Section) -> dict[str, Any]:
    return {
        "section": section,
        "categories": bookmarks_svc.list_grouped(session),
        # The "Recently added" chip's count. The chip filters tiles already in
        # the DOM (see bookmarks.js), so this is the only server round trip it
        # needs -- a number, not a list.
        "recent_count": bookmarks_svc.count_recent(session),
        "recent_days": bookmarks_svc.RECENT_DAYS,
    }


@router.post("/ui/bookmarks/save")
async def ui_save_bookmarks(request: Request, session: Session = Depends(get_session)):
    """The whole page, in one write.

    JSON rather than form fields because what is being sent is a tree, and
    flattening a tree into `cat[0][bookmarks][2][url]` is a parser nobody should
    have to write twice. Sent by fetch() from bookmarks.js.

    A 400 comes back as the sentence to show under the Save button: the editor
    stays open holding everything the user typed, and a status code the client
    has to guess about would mean throwing that away.
    """
    _files_guard(request)   # same cross-origin refusal every write here uses
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return HTMLResponse("that wasn't valid JSON", status_code=400)

    try:
        bookmarks_svc.save_all(session, payload)
        session.commit()
    except ValueError as exc:
        session.rollback()
        return HTMLResponse(escape(str(exc)), status_code=400)

    section = session.scalar(select(Section).where(Section.kind == "bookmarks"))
    return templates.TemplateResponse(
        request, "partials/bookmarks_saved.html", _bookmarks_context(session, section),
    )


@router.post("/ui/bookmarks/{bookmark_id}/star")
def ui_star_bookmark(
    bookmark_id: int, request: Request, session: Session = Depends(get_session),
):
    if bookmarks_svc.set_starred(session, bookmark_id) is None:
        raise HTTPException(404, "bookmark not found")
    session.commit()
    section = session.scalar(select(Section).where(Section.kind == "bookmarks"))
    return templates.TemplateResponse(
        request, "partials/bookmarks_body.html", _bookmarks_context(session, section),
    )


# --------------------------------------------------------------- import
#
# A browser bookmarks export, previewed then confirmed. Both steps take the
# same upload rather than the preview handing rows to the confirm step over
# JSON: the file is a few hundred KB of HTML at most (see MAX_IMPORT_BYTES),
# parsing it twice is cheaper than either inventing somewhere to hold parsed
# rows between two requests or round-tripping every one of them through a
# hidden field.


@router.post("/ui/bookmarks/import/preview")
async def ui_bookmarks_import_preview(
    request: Request, file: UploadFile = File(...), session: Session = Depends(get_session),
):
    _files_guard(request)
    try:
        data = await bookmarks_svc.read_capped_upload(file)
    except bookmarks_svc.ImportTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("utf-8", errors="replace")
    parsed = bookmarks_svc.parse_netscape(text)
    preview = bookmarks_svc.preview_import(session, parsed.rows)
    return templates.TemplateResponse(
        request, "partials/bookmarks_import_preview.html",
        {"preview": preview, "dropped": parsed.dropped},
    )


@router.post("/ui/bookmarks/import/confirm")
async def ui_bookmarks_import_confirm(
    request: Request, file: UploadFile = File(...),
    # Unchecked sends nothing at all -- same convention as the editor's own
    # "Value" checkbox and the Settings page's Show checkboxes.
    include_duplicates: str = Form(""), session: Session = Depends(get_session),
):
    _files_guard(request)
    try:
        data = await bookmarks_svc.read_capped_upload(file)
    except bookmarks_svc.ImportTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc

    parsed = bookmarks_svc.parse_netscape(data.decode("utf-8", errors="replace"))
    bookmarks_svc.import_rows(session, parsed.rows, skip_duplicates=not bool(include_duplicates))
    session.commit()

    section = session.scalar(select(Section).where(Section.kind == "bookmarks"))
    return templates.TemplateResponse(
        request, "partials/bookmarks_saved.html", _bookmarks_context(session, section),
    )


@router.get("/bookmark-icon/{filename}")
def serve_bookmark_icon(filename: str):
    """A cached favicon. Its own directory and its own route, same shape as
    /preview-image/{filename} -- these are not note assets and not the same
    files link_preview.py caches, even though both live under link_previews/
    on disk."""
    path = bookmarks_svc.icon_path(filename)
    if path is None:
        raise HTTPException(404, "not found")
    return FileResponse(
        path,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ----------------------------------------------------------------------- lists
#
# Many named lists, two kinds (shopping/todo). Every write returns the board
# fragment plus an OOB counts tail (see list_counts_oob.html) so the tile grid
# and homepage stay current without a second round trip -- same shape as
# posts_body's own OOB badge. /lists with no ?board= is the grid; /lists?board=N
# opens one board. See LISTS_INTERFACE.md for the service this calls into
# (app/services/lists.py -- 17F's stub here, 17E's real thing at merge).

LIST_CATEGORIES = list_categories.CATEGORIES


def _lists_context(
    session: Session, section: Section, *, board_id: int | None, archived: bool,
    trashed: bool = False,
) -> dict[str, Any]:
    if board_id:
        board = lists_svc.get_board(session, board_id)
    else:
        board = None
    if board is None:
        # `trashed` wins over `archived` the same way lists_svc.list_boards
        # itself documents -- the tile grid is never both views at once.
        boards = lists_svc.list_boards(session, archived=archived, trashed=trashed)
        tiles = []
        for b in boards:
            open_count, total_count = lists_svc.counts(session, b)
            tiles.append({"board": b, "open_count": open_count, "total_count": total_count})
        return {
            "section": section, "board": None, "tiles": tiles,
            "archived": archived, "trashed": trashed,
            "trashed_count": lists_svc.count_trashed(session),
            "retention_days": notes_svc.retention_days(session),
        }

    view = lists_svc.board_view(session, board)
    open_count, total_count = lists_svc.counts(session, board)
    sections = lists_svc.list_sections(session, board) if board.kind == "todo" else []
    return {
        "section": section, "board": board, "view": view,
        "open_count": open_count, "total_count": total_count,
        "sections": sections, "categories": LIST_CATEGORIES, "archived": archived,
        "trashed": trashed,
    }


def _lists_board_response(
    request: Request, session: Session, *, board_id: int, archived: bool = False,
) -> Any:
    """The board fragment plus its OOB counts tail -- what every write route
    below returns, and what GET /ui/lists/{id}/board (pulse.js's own
    data-pulse-refresh target) answers with too, so a poll that noticed
    another device changed this board re-renders exactly the same markup a
    click on it would have."""
    ctx = _lists_context(session, _lists_section(session), board_id=board_id, archived=archived)
    body = templates.TemplateResponse(request, "partials/list_board.html", ctx)
    # OOB tail appended by hand, same pattern _posts_body_response uses for
    # its own sidebar badge (posts_badge_oob.html) -- NOT a plain
    # {% include %} inside list_board.html, which would also render on a
    # bare page load (section_lists.html's own board branch) and print a
    # second, orphaned tile under the board itself since nothing on a plain
    # GET ever processes hx-swap-oob.
    oob = templates.TemplateResponse(request, "partials/list_counts_oob.html", ctx)
    body.body += oob.body
    body.headers["content-length"] = str(len(body.body))
    return body


def _lists_section(session: Session) -> Section:
    section = session.scalar(select(Section).where(Section.kind == "lists"))
    if section is None:
        raise HTTPException(404, "lists section not found")
    return section


def _get_board_or_404(session: Session, board_id: int) -> ListBoard:
    board = lists_svc.get_board(session, board_id)
    if board is None:
        raise HTTPException(404, "list not found")
    return board


def _get_live_board_or_404(session: Session, board_id: int) -> ListBoard:
    """A board in Trash is read-only to every write route below (restore and
    delete-forever keep using the plain getter)."""
    board = _get_board_or_404(session, board_id)
    if board.trashed_at is not None:
        raise HTTPException(409, "list is in Trash")
    return board


def _get_item_or_404(session: Session, item_id: int) -> ListItem:
    item = session.get(ListItem, item_id)
    if item is None:
        raise HTTPException(404, "list item not found")
    _get_live_board_or_404(session, item.board_id)
    return item


def _get_section_or_404(session: Session, section_id: int) -> ListSection:
    section = session.get(ListSection, section_id)
    if section is None:
        raise HTTPException(404, "list section not found")
    _get_live_board_or_404(session, section.board_id)
    return section


@router.post("/ui/lists")
def ui_create_list(
    request: Request, name: str = Form(...), kind: str = Form("todo"),
    session: Session = Depends(get_session),
):
    board = lists_svc.create_board(session, name=name, kind=kind if kind in lists_svc.KINDS else "todo")
    session.commit()
    return _post_redirect(request, f"/lists?board={board.id}")


@router.post("/ui/lists/{board_id}/rename")
def ui_rename_list(
    board_id: int, request: Request, name: str = Form(...),
    session: Session = Depends(get_session),
):
    board = _get_live_board_or_404(session, board_id)
    lists_svc.rename_board(session, board, name)
    session.commit()
    return _lists_board_response(request, session, board_id=board_id)


@router.post("/ui/lists/{board_id}/settings")
def ui_list_settings(
    board_id: int, request: Request,
    kind: str = Form(""), completed_action: str = Form(""), color: str = Form(""),
    session: Session = Depends(get_session),
):
    board = _get_live_board_or_404(session, board_id)
    # Each control in the popover posts only its OWN field (a radio's
    # hx-trigger="change" sends nothing else) -- an empty string here means
    # "this field wasn't touched", not "clear it". The one control that DOES
    # mean "clear" is the "no colour" swatch, which sends the sentinel
    # "__none__" rather than "" for exactly that reason.
    try:
        lists_svc.update_settings(
            session, board,
            kind=kind or None, completed_action=completed_action or None,
            color=(None if color == "__none__" else (color or lists_svc._UNSET)),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return _lists_board_response(request, session, board_id=board_id)


@router.post("/ui/lists/{board_id}/archive")
def ui_archive_list(board_id: int, request: Request, session: Session = Depends(get_session)):
    board = _get_board_or_404(session, board_id)
    lists_svc.archive_board(session, board)
    session.commit()
    return _post_redirect(request, "/lists")


@router.post("/ui/lists/{board_id}/restore")
def ui_restore_list(board_id: int, request: Request, session: Session = Depends(get_session)):
    board = _get_board_or_404(session, board_id)
    lists_svc.restore_board(session, board)
    session.commit()
    return _post_redirect(request, f"/lists?board={board.id}")


@router.post("/ui/lists/{board_id}/delete")
def ui_delete_list(board_id: int, request: Request, session: Session = Depends(get_session)):
    """The settings popover's "Delete" -- the owner's own ask (2026-09-27): soft
    now, not a `window.confirm`'d hard delete. Redirects with `undo_trash=`
    so lists.js can show the toast-with-Undo on the page it lands on; a
    plain reload of that URL is harmless (no query param, nothing to undo
    twice) since the flag is stripped from history the moment the toast
    shows (see lists.js's own wireTrashUndo)."""
    board = _get_board_or_404(session, board_id)
    lists_svc.trash_board(session, board)
    session.commit()
    return _post_redirect(
        request, f"/lists?undo_trash={board.id}&undo_trash_name={quote(board.name)}",
    )


@router.post("/ui/lists/{board_id}/untrash")
def ui_untrash_list(board_id: int, request: Request, session: Session = Depends(get_session)):
    board = _get_board_or_404(session, board_id)
    lists_svc.restore_from_trash(session, board)
    session.commit()
    return _post_redirect(request, f"/lists?board={board.id}")


@router.post("/ui/lists/{board_id}/forget")
def ui_forget_list(board_id: int, request: Request, session: Session = Depends(get_session)):
    """Trash's own "Delete forever" -- the real, irreversible delete. Refused
    on a board that isn't trashed: this is Trash's own last word, not a back
    door around the settings popover's Delete-moves-to-Trash rule above."""
    board = _get_board_or_404(session, board_id)
    if board.trashed_at is None:
        raise HTTPException(422, "list is not in Trash")
    lists_svc.delete_board(session, board)
    session.commit()
    return _post_redirect(request, "/lists?trashed=1")


@router.post("/ui/lists/{board_id}/sections")
def ui_add_list_section(
    board_id: int, request: Request, name: str = Form(...),
    session: Session = Depends(get_session),
):
    board = _get_live_board_or_404(session, board_id)
    try:
        lists_svc.create_section(session, board, name=name)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return _lists_board_response(request, session, board_id=board_id)


@router.post("/ui/lists/sections/{section_id}/rename")
def ui_rename_list_section(
    section_id: int, request: Request, name: str = Form(...),
    session: Session = Depends(get_session),
):
    section = _get_section_or_404(session, section_id)
    lists_svc.rename_section(session, section, name)
    session.commit()
    return _lists_board_response(request, session, board_id=section.board_id)


@router.post("/ui/lists/sections/{section_id}/delete")
def ui_delete_list_section(
    section_id: int, request: Request, move_to: str = Form(""),
    session: Session = Depends(get_session),
):
    section = _get_section_or_404(session, section_id)
    board_id = section.board_id
    try:
        lists_svc.delete_section(session, section, move_items_to=_int_or(move_to, 0) or None)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return _lists_board_response(request, session, board_id=board_id)


@router.post("/ui/lists/{board_id}/items")
def ui_add_list_item(
    board_id: int, request: Request, name: str = Form(...),
    section_id: str = Form(""), parent_id: str = Form(""), after_id: str = Form(""),
    session: Session = Depends(get_session),
):
    board = _get_live_board_or_404(session, board_id)
    try:
        lists_svc.add_item(
            session, board, name=name,
            section_id=_int_or(section_id, 0) or None,
            parent_id=_int_or(parent_id, 0) or None,
            after_id=_int_or(after_id, 0) or None,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return _lists_board_response(request, session, board_id=board_id)


@router.post("/ui/lists/items/{item_id}/check")
def ui_check_list_item(
    item_id: int, request: Request, checked: str = Form(""),
    session: Session = Depends(get_session),
):
    item = _get_item_or_404(session, item_id)
    board_id = item.board_id
    lists_svc.toggle_check(session, item, checked in ("1", "true", "on"))
    session.commit()
    return _lists_board_response(request, session, board_id=board_id)


def _list_drop_position(
    session: Session, item: ListItem, *,
    board_id: int, section_id: int | None, parent_id: int | None, before_id: str,
) -> int:
    """lists.js's drag handler names the neighbour a drop should land BEFORE
    (or "" for the end of the list) rather than a bare index -- an index is
    meaningless to lists_svc.move_item, whose own `position` is the same
    gap-integer space every existing row's position already lives in (see
    that module's own docstring on the checked/unchecked band split).

    Naming an existing neighbour's OWN position is enough: move_item's
    collision handling (any position that ties with a sibling's) renumbers
    the whole band and inserts the moved item right before that neighbour,
    which is exactly "drop it here". Only dropping at the very END of a list
    -- no neighbour to collide with -- needs a position computed here, one
    gap past the last item already in that same checked/unchecked band.
    """
    before = session.get(ListItem, int(before_id)) if before_id.strip().isdigit() else None
    # A neighbour in the other band (checked vs unchecked) can't be borrowed
    # as-is: its position would drag the item across the band split. Fall
    # through to "end of my own band".
    if before is not None and (before.position >= lists_svc._CHECKED_BAND) == (
        item.position >= lists_svc._CHECKED_BAND
    ):
        return before.position

    band_floor = lists_svc._CHECKED_BAND if item.checked else 0
    stmt = select(ListItem).where(ListItem.board_id == board_id, ListItem.id != item.id)
    stmt = stmt.where(ListItem.parent_id == parent_id) if parent_id is not None \
        else stmt.where(ListItem.parent_id.is_(None))
    if parent_id is None:
        stmt = stmt.where(ListItem.section_id == section_id) if section_id is not None \
            else stmt.where(ListItem.section_id.is_(None))
    same_band = [
        i for i in session.scalars(stmt).all()
        if (i.position >= lists_svc._CHECKED_BAND) == (band_floor == lists_svc._CHECKED_BAND)
    ]
    top = max((i.position for i in same_band), default=band_floor)
    return top + lists_svc.REORDER_GAP


@router.post("/ui/lists/items/{item_id}/move")
def ui_move_list_item(
    item_id: int, request: Request, before_id: str = Form(""),
    section_id: str = Form(""), parent_id: str = Form(""),
    has_section: str = Form(""), has_parent: str = Form(""),
    session: Session = Depends(get_session),
):
    """`has_section`/`has_parent` distinguish "this field was on the request
    but empty" (clear it -> None) from "not on the request at all" (leave it
    alone) -- lists.js always sends both flags, so a card dropped back into
    the scope it started in doesn't get its section/parent silently cleared."""
    item = _get_item_or_404(session, item_id)
    board_id = item.board_id
    kwargs: dict[str, Any] = {}
    if has_section in ("1", "true", "on"):
        kwargs["section_id"] = _int_or(section_id, 0) or None
    if has_parent in ("1", "true", "on"):
        kwargs["parent_id"] = _int_or(parent_id, 0) or None
    dest_section_id = kwargs.get("section_id", item.section_id)
    dest_parent_id = kwargs.get("parent_id", item.parent_id)
    kwargs["position"] = _list_drop_position(
        session, item, board_id=board_id, section_id=dest_section_id,
        parent_id=dest_parent_id, before_id=before_id,
    )
    try:
        lists_svc.move_item(session, item, **kwargs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return _lists_board_response(request, session, board_id=board_id)


@router.post("/ui/lists/items/{item_id}/category")
def ui_set_list_item_category(
    item_id: int, request: Request, category: str = Form(...),
    session: Session = Depends(get_session),
):
    item = _get_item_or_404(session, item_id)
    board_id = item.board_id
    lists_svc.set_category(session, item, category)
    session.commit()
    return _lists_board_response(request, session, board_id=board_id)


@router.post("/ui/lists/items/{item_id}/rename")
def ui_rename_list_item(
    item_id: int, request: Request, name: str = Form(...),
    session: Session = Depends(get_session),
):
    item = _get_item_or_404(session, item_id)
    board_id = item.board_id
    lists_svc.rename_item(session, item, name)
    session.commit()
    return _lists_board_response(request, session, board_id=board_id)


@router.post("/ui/lists/items/{item_id}/delete")
def ui_delete_list_item(item_id: int, request: Request, session: Session = Depends(get_session)):
    item = _get_item_or_404(session, item_id)
    board_id = item.board_id
    lists_svc.delete_item(session, item)
    session.commit()
    return _lists_board_response(request, session, board_id=board_id)


@router.get("/ui/lists/suggest")
def ui_lists_suggest(kind: str = "", q: str = "", limit: str = "", session: Session = Depends(get_session)):
    if kind not in lists_svc.KINDS:
        return JSONResponse([])
    names = lists_svc.suggest(session, kind, q, limit=_int_or(limit, 8))
    return JSONResponse(names)


@router.get("/ui/lists/{board_id}/board")
def ui_lists_board_fragment(
    board_id: int, request: Request, archived: str = "", session: Session = Depends(get_session),
):
    _get_board_or_404(session, board_id)
    return _lists_board_response(
        request, session, board_id=board_id, archived=archived in ("1", "true", "on"),
    )


@router.get("/ui/lists/{board_id}/pulse")
def ui_lists_pulse(board_id: int, session: Session = Depends(get_session)):
    """The same three-number shape every other pulse.js source answers with
    (see ui_projects_pulse's own docstring) -- scoped to one board's own
    items."""
    items = list(session.scalars(
        select(ListItem).where(ListItem.board_id == board_id)
    ).all())
    latest = max((i.updated_at for i in items), default=None)
    latest_id = max((i.id for i in items), default=None)
    # Board metadata (rename/colour/kind/section edits all bump
    # board.updated_at) and a section stamp ride along so those changes
    # refresh other devices too, not just item edits.
    board = session.get(ListBoard, board_id)
    sections = list(session.scalars(
        select(ListSection).where(ListSection.board_id == board_id)
    ).all())
    return JSONResponse({
        "count": len(items),
        "latest_id": latest_id,
        "latest_updated_at": ensure_utc(latest).isoformat() if latest else None,
        "board_updated_at": ensure_utc(board.updated_at).isoformat() if board is not None else None,
        "sections": f"{len(sections)}:{max((x.id for x in sections), default=0)}:"
                    f"{sum(x.position for x in sections)}",
    }, headers=_PULSE_HEADERS)


# ----------------------------------------------------------------------- files
#
# The NAS browser. Every route here starts by pointing the nas module at the
# stored config and ends by catching NasError -- the page renders an error pane
# at HTTP 200 rather than 500ing, same contract the weather service works to.
#
# Note what is NOT here: nothing in _sidebar_context touches the NAS. That
# function runs on every page in the app, and an unreachable NAS must not slow
# down, let alone break, the Weather page.


# How many ancestor folders render as their own column beside the current one.
# Three total is what fits at 1280px without any of them being too narrow to
# read a filename in; deeper than that the leftmost column is scrolled off
# anyway and listing it is a wasted SMB round trip.
FILES_COLUMNS = 3

# A folder with more entries than this is listed truncated rather than slowly.
# 604 is a real folder on the real NAS and renders fine; five figures would ship
# megabytes of HTML per navigation for a list nobody can read.
FILES_MAX_ENTRIES = 3000


def _parse_sort_cookie(raw: str | None) -> tuple[str, str]:
    if raw:
        key, _, direction = raw.partition(",")
        if key in FILES_SORT_KEYS and direction in FILES_SORT_DIRS:
            return key, direction
    return "name", "asc"


def _resolve_sort(
    request: Request, sort: str | None, direction: str | None,
) -> tuple[str, str]:
    """An explicit `sort`+`dir` (a chip click, or a pasted deep link) wins;
    otherwise fall back to the cookie files.js wrote last, then to plain
    name/asc. Mirrors FILES_VIEW_COOKIE's split exactly: the server reads the
    cookie for a render nobody asked to change, and a click that DOES change
    it always carries its own params -- so a re-render from anywhere else
    (navigation, mkdir, rename, move, an upload's post-refresh) inherits
    whatever was last chosen instead of resetting to the default.
    """
    if sort in FILES_SORT_KEYS:
        if direction not in FILES_SORT_DIRS:
            direction = FILES_SORT_DEFAULT_DIR[sort]
        return sort, direction
    return _parse_sort_cookie(request.cookies.get(FILES_SORT_COOKIE) if request else None)


def _sort_chip_options(sort: str, direction: str) -> list[dict[str, Any]]:
    """One row per sort key, telling the template what a click on each one
    means right now: whether it's the active key, which way it currently
    points, and -- since a chip is a plain hx-get link, not a bit of client
    logic -- what `dir` that click should ask for next. A second click on the
    active key flips it; a first click on any other key opens in that key's
    own default direction rather than whatever the last key happened to be on.
    """
    options = []
    for key in FILES_SORT_KEYS:
        active = key == sort
        next_dir = (("desc" if direction == "asc" else "asc") if active
                    else FILES_SORT_DEFAULT_DIR[key])
        options.append({
            "key": key, "label": FILES_SORT_LABELS[key], "active": active,
            "dir": direction if active else "", "next_dir": next_dir,
        })
    return options


def _files_context(
    request: Request, session: Session, section: Section, *,
    path: str | None = None, host: str | None = None,
    sort: str | None = None, direction: str | None = None,
) -> dict[str, Any]:
    view = request.cookies.get(FILES_VIEW_COOKIE)
    sort_key, sort_dir = _resolve_sort(request, sort, direction)
    ctx: dict[str, Any] = {
        "section": section,
        "view": view if view in ("grid", "list") else "list",
        "shortcuts": files_svc.shortcuts(session),
        "columns": [],
        "crumbs": [{"label": "NAS", "path": ""}],
        "path": "",
        "parent": None,
        "error": None,
        "configured": False,
        "pinned": False,
        "host": "",
        "hosts": (),
        "sort": sort_key,
        "sort_dir": sort_dir,
        "sort_options": _sort_chip_options(sort_key, sort_dir),
        # Only ever True once the NAS has actually refused a write -- see
        # nas.read_only. The page never guesses, because a browser that hides
        # the buttons on a share you CAN write to is worse than one that
        # offers a button that fails with a clear reason.
        "read_only": False,
    }

    cfgs = files_svc.apply_config(session)
    ctx["configured"] = bool(cfgs)
    if not cfgs:
        return ctx

    # Cheap and opportunistic: this app runs no cron, so a 30-day-old deletion
    # is purged for good the next time anyone opens Files -- the same rule the
    # note archive follows. Never worth failing the page over.
    try:
        nas.purge_trash(notes_svc.retention_days(session))
    except Exception:  # noqa: BLE001
        pass
    # Same idea for the thumbnail cache -- a purely local disk sweep, so it
    # runs even when the NAS itself is unreachable and the try/except above
    # never gets that far.
    try:
        files_svc.purge_old_thumbnails()
    except Exception:  # noqa: BLE001
        pass

    ctx["hosts"] = cfgs
    try:
        # Named first, because everything below it -- the listing, the
        # breadcrumb, the ancestor columns -- is relative to one NAS.
        ctx["host"] = files_svc.apply_host(session, host) or cfgs[0].entry_id
        # No path asked for means that host's configured default, not its share
        # root: the point of the setting is that the page opens where you work.
        rel = nas.normalize_rel(path) if path is not None else files_svc.default_path(session)
        ctx["path"] = rel
        ctx["crumbs"] = nas.breadcrumb(rel)
        ctx["parent"] = nas.parent_of(rel) if rel else None
        ctx["pinned"] = any(
            s["path"] == rel and s.get("host", "") == ctx["host"] for s in ctx["shortcuts"]
        )

        # The column stack is derived from the path rather than accumulated in
        # the client, which is what keeps a deep link, the back button and an
        # htmx swap all producing the same screen. Ancestors are listed too so
        # the columns to the left are real and clickable.
        wanted = [c["path"] for c in ctx["crumbs"]][-FILES_COLUMNS:]
        columns = []
        for i, col_path in enumerate(wanted):
            entries = nas.list_dir(col_path, sort=sort_key, direction=sort_dir)
            shown = entries[:FILES_MAX_ENTRIES]
            columns.append({
                "path": col_path,
                "label": (col_path.rsplit("/", 1)[-1] or "NAS"),
                "entries": shown,
                "total": len(entries),
                "hidden_count": sum(1 for e in entries if e.is_hidden),
                "truncated": len(entries) - len(shown),
                # Only the last one takes the filter, the keyboard and the drop.
                "is_active": i == len(wanted) - 1,
                # Which child is open, so the ancestor columns can mark it.
                "open_child": wanted[i + 1] if i + 1 < len(wanted) else None,
            })
        ctx["columns"] = columns
        ctx["read_only"] = nas.read_only()
    except nas.NasError as exc:
        ctx["error"] = str(exc)
        ctx["read_only"] = nas.read_only()
    return ctx


def _files_recent_context(
    request: Request, session: Session, section: Section, *,
    path: str | None = None, host: str | None = None,
) -> dict[str, Any]:
    """Same shell shape as _files_context (configured/host/hosts/crumbs/error)
    so the template can share its toolbar markup, but the body is a bounded
    walk (nas.find_recent) instead of one folder's listing.
    """
    ctx: dict[str, Any] = {
        "section": section,
        "crumbs": [{"label": "NAS", "path": ""}],
        "path": "",
        "error": None,
        "configured": False,
        "host": "",
        "hosts": (),
        "rows": [],
        "truncated": False,
        "examined": 0,
    }
    cfgs = files_svc.apply_config(session)
    ctx["configured"] = bool(cfgs)
    if not cfgs:
        return ctx

    ctx["hosts"] = cfgs
    try:
        ctx["host"] = files_svc.apply_host(session, host) or cfgs[0].entry_id
        rel = nas.normalize_rel(path) if path is not None else files_svc.default_path(session)
        ctx["path"] = rel
        ctx["crumbs"] = nas.breadcrumb(rel)
        # The three module constants read fresh here, rather than relied on as
        # find_recent's own bound defaults, so a test (or an ops override) can
        # monkeypatch nas.RECENT_ENTRY_BUDGET etc. and have THIS call actually
        # see it -- a Python default argument is bound once, at def time, and
        # would otherwise ignore a patch applied after import.
        result = nas.find_recent(
            rel, limit=nas.RECENT_LIMIT, entry_budget=nas.RECENT_ENTRY_BUDGET,
            time_budget_s=nas.RECENT_TIME_BUDGET_S,
        )
        rows = []
        for entry in result["entries"]:
            parent = nas.parent_of(entry.rel_path)
            rows.append({"entry": entry, "parent": parent, "parent_label": parent or "NAS"})
        ctx["rows"] = rows
        ctx["truncated"] = result["truncated"]
        ctx["examined"] = result["examined"]
    except nas.NasError as exc:
        ctx["error"] = str(exc)
    return ctx


def _files_pane(
    request: Request, session: Session, *, path: str | None, host: str | None = None,
    sort: str | None = None, direction: str | None = None,
) -> Any:
    section = session.scalar(select(Section).where(Section.kind == "files"))
    return templates.TemplateResponse(
        request, "partials/files_pane.html",
        _files_context(request, session, section, path=path, host=host,
                       sort=sort, direction=direction),
    )


def _files_guard(request: Request) -> None:
    """Refuse a cross-origin write.

    The app has no authentication, so any page the browser happens to load can
    POST to it and the request goes through -- same-origin policy stops the
    attacker READING the response, not the side effect. That was already true
    for notes; it matters much more now that a POST can delete something on the
    NAS. htmx sets HX-Request, which is a custom header and therefore cannot be
    set cross-origin without a CORS preflight this app never answers.
    """
    if request.headers.get("HX-Request") == "true":
        return
    if request.headers.get("Sec-Fetch-Site") in ("same-origin", "none"):
        return
    raise HTTPException(403, "cross-origin writes aren't allowed")


@router.get("/ui/files/list")
def ui_files_list(request: Request, path: str = "", host: str = "", share: str = "",
                  sort: str = "", dir: str = "", session: Session = Depends(get_session)):
    return _files_pane(request, session, host=host or share, path=path,
                       sort=sort, direction=dir)


@router.get("/ui/files/recent")
def ui_files_recent(request: Request, path: str = "", host: str = "", share: str = "",
                    session: Session = Depends(get_session)):
    """The last ~20 modified files under this folder's subtree, newest first.

    A read, like /ui/files/list -- no guard needed, nothing here writes. An
    unknown host raises out of apply_host same as every other files route and
    lands in the same error-pane branch a NasError from the walk itself would.
    """
    section = session.scalar(select(Section).where(Section.kind == "files"))
    return templates.TemplateResponse(
        request, "partials/files_recent.html",
        _files_recent_context(request, session, section, path=path, host=host or share),
    )


@router.post("/ui/files/mkdir")
def ui_files_mkdir(
    request: Request, path: str = Form(""), name: str = Form(...), host: str = Form(""), share: str = Form(""),
    session: Session = Depends(get_session),
):
    _files_guard(request)
    files_svc.apply_config(session)
    try:
        files_svc.apply_host(session, host or share)
        nas.mkdir(path, name.strip())
    except nas.NasError as exc:
        return _files_pane_with_error(request, session, host or share, path, str(exc))
    return _files_pane(request, session, host=host or share, path=path)


@router.post("/ui/files/newfile")
def ui_files_newfile(
    request: Request, path: str = Form(""), name: str = Form(""), host: str = Form(""), share: str = Form(""),
    session: Session = Depends(get_session),
):
    _files_guard(request)
    files_svc.apply_config(session)
    try:
        files_svc.apply_host(session, host or share)
        nas.new_file(path, name)
    except nas.NasError as exc:
        return _files_pane_with_error(request, session, host or share, path, str(exc))
    return _files_pane(request, session, host=host or share, path=path)


@router.post("/ui/files/rename")
def ui_files_rename(
    # Form("") rather than Form(...) on purpose: FastAPI answers an empty
    # required form field with a raw 422, which skips this module's own
    # validation and the error pane it renders. Better to accept the empty
    # string and let normalize_rel/nas say why it isn't allowed.
    request: Request, path: str = Form(""), name: str = Form(""), host: str = Form(""), share: str = Form(""),
    session: Session = Depends(get_session),
):
    _files_guard(request)
    files_svc.apply_config(session)
    parent = ""
    try:
        files_svc.apply_host(session, host or share)
        parent = nas.parent_of(path)
        nas.rename(path, name.strip())
    except nas.NasError as exc:
        return _files_pane_with_error(request, session, host or share, parent, str(exc))
    return _files_pane(request, session, host=host or share, path=parent)


def _display_name(rel: str) -> str:
    """A label for one item in a batch failure message.

    normalize_rel can itself be the thing that fails (a traversal string
    inside an otherwise-fine batch) and the label still has to name
    something in that case, so this never raises -- it falls back to the raw,
    unvalidated text rather than blowing up the very message that was about
    to explain what went wrong with it.
    """
    try:
        norm = nas.normalize_rel(rel)
    except nas.NasError:
        return rel or "(empty path)"
    return norm.rsplit("/", 1)[-1] or "(root)"


def _batch_failures_message(verb: str, failures: list[str], total: int) -> str:
    """One line naming every failure in a batch op -- the per-item cousin of
    the plain str(exc) a single-item request reports. 'Move what can be
    moved' (or deleted) means a partial batch is not an error to hide behind
    a generic count; every failed item is named, the way the inline error
    pane already names the one thing a single write can fail on.
    """
    plural = "s" if total != 1 else ""
    return (
        f"{len(failures)} of {total} item{plural} couldn't be {verb}: "
        + "; ".join(failures)
    )


@router.post("/ui/files/move")
def ui_files_move(
    # Same Form("") reasoning as rename above: an empty required field would
    # 422 before normalize_rel/nas ever got to say why, which skips the error
    # pane every sibling route renders instead. Form([]) is the list version
    # of that: a request naming no `path` at all still reaches here as one
    # empty path rather than a raw 422.
    request: Request, path: list[str] = Form([]), dest: str = Form(""), host: str = Form(""), share: str = Form(""),
    session: Session = Depends(get_session),
):
    """Drag-and-drop move: `path` is the thing (or things) being moved, `dest`
    is the DIRECTORY they're being moved into -- never a full destination
    path. nas.move composes destination-dir + source-basename itself; this
    route hands it two separately-normalized inputs and nothing else.

    `path` repeats for a batch drag -- files.js carries every selected path
    when the row that started the drag is part of the current selection.
    A single path takes the exact pre-batch branch below: same call, same
    error, no per-item wrapping, because that is the shape every existing
    caller (the plain single-row drag, the tests written before batching
    existed) sends. Two or more move what CAN be moved: a collision or a
    missing source on one item does not roll back the ones that already
    succeeded, it is named alongside them in one error message
    (_batch_failures_message) rather than losing the whole drop over one bad
    item.
    """
    _files_guard(request)
    files_svc.apply_config(session)
    paths = path or [""]
    parent = ""
    try:
        files_svc.apply_host(session, host or share)
        if len(paths) == 1:
            parent = nas.parent_of(paths[0])
            nas.move(paths[0], dest)
            return _files_pane(request, session, host=host or share, path=parent)
        failures: list[str] = []
        for p in paths:
            try:
                item_parent = nas.parent_of(p)
                nas.move(p, dest)
                parent = item_parent
            except nas.NasError as exc:
                failures.append(f"{_display_name(p)}: {exc}")
    except nas.NasError as exc:
        return _files_pane_with_error(request, session, host or share, parent, str(exc))
    if failures:
        return _files_pane_with_error(
            request, session, host or share, parent,
            _batch_failures_message("moved", failures, len(paths)),
        )
    return _files_pane(request, session, host=host or share, path=parent)


@router.post("/ui/files/delete")
def ui_files_delete(
    # Same Form([]) reasoning as move above.
    request: Request, path: list[str] = Form([]), host: str = Form(""), share: str = Form(""),
    session: Session = Depends(get_session),
):
    """Move to the trash. `path` repeats for a batch delete -- the confirm
    dialog's "Move N files to trash?" button posts every currently selected
    path at once. Same single-vs-batch split as ui_files_move: one path is
    byte-compatible with the route before batching, several move what CAN be
    moved and name every failure in one message.
    """
    _files_guard(request)
    files_svc.apply_config(session)
    paths = path or [""]
    parent = ""
    try:
        files_svc.apply_host(session, host or share)
        if len(paths) == 1:
            parent = nas.parent_of(paths[0])
            nas.delete(paths[0])
            return _files_pane(request, session, host=host or share, path=parent)
        failures: list[str] = []
        for p in paths:
            try:
                item_parent = nas.parent_of(p)
                nas.delete(p)
                parent = item_parent
            except nas.NasError as exc:
                failures.append(f"{_display_name(p)}: {exc}")
    except nas.NasError as exc:
        return _files_pane_with_error(request, session, host or share, parent, str(exc))
    if failures:
        return _files_pane_with_error(
            request, session, host or share, parent,
            _batch_failures_message("moved to trash", failures, len(paths)),
        )
    return _files_pane(request, session, host=host or share, path=parent)


@router.post("/ui/files/restore")
def ui_files_restore(
    request: Request, path: str = Form(""), host: str = Form(""), share: str = Form(""),
    session: Session = Depends(get_session),
):
    """Put something back where it came from.

    The original path is encoded in the trash name, which is the whole reason
    it is encoded there -- a trash you cannot restore from is a slower delete.
    """
    _files_guard(request)
    files_svc.apply_config(session)
    try:
        files_svc.apply_host(session, host or share)
        original = nas.restore_from_trash(path)
    except nas.NasError as exc:
        return _files_pane_with_error(request, session, host or share, nas.TRASH_DIR, str(exc))
    return _files_pane(request, session, host=host or share, path=nas.parent_of(original))


@router.post("/ui/files/unzip")
def ui_files_unzip(
    request: Request, path: str = Form(""), host: str = Form(""), share: str = Form(""),
    session: Session = Depends(get_session),
):
    _files_guard(request)
    files_svc.apply_config(session)
    parent = ""
    try:
        files_svc.apply_host(session, host or share)
        parent = nas.parent_of(path)
        unzip_svc.extract(path)
    except nas.NasError as exc:
        return _files_pane_with_error(request, session, host or share, parent, str(exc))
    return _files_pane(request, session, host=host or share, path=parent)


@router.post("/ui/files/shortcut")
def ui_files_pin(
    request: Request, path: str = Form(""), label: str = Form(""),
    name: str = Form(""), remove: str = Form(""), host: str = Form(""), share: str = Form(""),
    session: Session = Depends(get_session),
):
    # The shared prompt template posts its input as `name`; this route has
    # always called it `label`. Accept both rather than special-casing the
    # template, which is used by rename and mkdir too.
    label = label or name
    _files_guard(request)
    files_svc.apply_config(session)
    try:
        entry_id = files_svc.apply_host(session, host or share) or nas.default_entry_id() or ""
        rel = nas.normalize_rel(path)
        if remove:
            files_svc.remove_shortcut(session, path, host=entry_id)
        elif any(
            s["path"] == rel and s.get("host", "") == entry_id
            for s in files_svc.shortcuts(session)
        ):
            # Already pinned, so this is a rename rather than a second pin.
            files_svc.rename_shortcut(session, path=path, label=label, host=entry_id)
        else:
            files_svc.add_shortcut(session, path=path, label=label, host=entry_id)
        session.commit()
    except (nas.NasError, ValueError) as exc:
        session.rollback()
        return _files_pane_with_error(request, session, host or share, path, str(exc))
    return _files_pane(request, session, host=host or share, path=path)


def _files_pane_with_error(
    request: Request, session: Session, host: str | None, path: str, message: str,
) -> Any:
    """Re-render the pane the caller was looking at, carrying the failure.

    The listing still renders: a rename that collided is not a reason to lose
    the folder you were in.
    """
    section = session.scalar(select(Section).where(Section.kind == "files"))
    try:
        ctx = _files_context(request, session, section, path=path, host=host)
    except nas.NasError:
        ctx = _files_context(request, session, section, path="", host=host)
    ctx["error"] = message
    return templates.TemplateResponse(request, "partials/files_pane.html", ctx)


@router.get("/ui/files/prompt")
def ui_files_prompt(
    request: Request, action: str, path: str = "", name: str = "",
    is_dir: str = "", host: str = "", share: str = "", count: str = "",
    session: Session = Depends(get_session),
):
    """The rename / new-folder / confirm-delete dialog.

    Server-rendered rather than built in JS so the markup lives with every other
    piece of markup, and so hx-vals carries an escaped path rather than the JS
    having to re-quote one.
    """
    import json

    share = share or None
    if action == "mkdir":
        ctx = {
            "kind": "mkdir", "title": "New folder", "submit": "Create",
            "action": "/ui/files/mkdir", "value": "",
            "vals": json.dumps({"path": nas.normalize_rel(path), "host": host or share or ""}),
        }
    elif action == "newfile":
        ctx = {
            "kind": "newfile", "title": "New text file", "submit": "Create",
            "action": "/ui/files/newfile", "value": "",
            "vals": json.dumps({"path": nas.normalize_rel(path), "host": host or share or ""}),
        }
    elif action == "rename":
        ctx = {
            "kind": "rename", "title": f"Rename {name}", "submit": "Rename",
            "action": "/ui/files/rename", "value": name,
            "vals": json.dumps({"path": nas.normalize_rel(path), "host": host or share or ""}),
        }
    elif action == "pin":
        ctx = {
            "kind": "pin", "title": "Name this shortcut", "submit": "Pin",
            "action": "/ui/files/shortcut",
            # Pre-filled with the folder's own name: most of the time that is
            # the right label, and the point is being ABLE to change it.
            "value": name or (nas.normalize_rel(path).rsplit("/", 1)[-1] or "NAS"),
            "vals": json.dumps({"path": nas.normalize_rel(path), "host": host or share or ""}),
        }
    elif action == "delete" and count:
        # A batch delete: the paths being confirmed are the client's current
        # selection, which this server-rendered dialog has no way to see (the
        # selection is transient, JS-only state -- see files.js). So unlike
        # every other prompt here, `vals` carries only the host: the submit
        # button is not a plain hx-post with a baked-in hx-vals, it is wired
        # by files.js to read the live selection at click time (see
        # data-files-batch-delete-submit).
        try:
            n = max(int(count), 0)
        except ValueError:
            n = 0
        ctx = {
            "kind": "delete", "title": f"Delete {n} file{'s' if n != 1 else ''}",
            "submit": "Delete", "action": "/ui/files/delete", "value": "",
            "name": "", "is_dir": False, "is_batch": True, "count": n,
            "vals": json.dumps({"host": host or share or ""}),
        }
    elif action == "delete":
        ctx = {
            "kind": "delete", "title": "Delete", "submit": "Delete",
            "action": "/ui/files/delete", "value": "", "name": name,
            "is_dir": is_dir == "1", "is_batch": False,
            "vals": json.dumps({"path": nas.normalize_rel(path), "host": host or share or ""}),
        }
    else:
        raise HTTPException(422, "unknown prompt")
    return templates.TemplateResponse(request, "partials/files_prompt.html", ctx)


@router.post("/ui/files/upload")
async def ui_files_upload(
    request: Request, path: str = Form(""), relative_path: str = Form(""), host: str = Form(""), share: str = Form(""),
    file: UploadFile = File(...), session: Session = Depends(get_session),
):
    """One file per request, streamed straight through to SMB.

    Deliberately NOT shaped like /ui/notes/upload, which reads the whole thing
    into memory: that is fine under a 12MB image cap and completely wrong here,
    where one dropped file can be a disk image. Nothing on either side of this
    route ever holds more than a chunk.

    One request per file rather than one per folder, because that is what makes
    the progress bar honest and a single failure recoverable -- a 50-file drop
    that dies on file 37 leaves 36 files on the NAS and one clear error, not a
    rolled-back nothing.

    Errors come back as 200 with ok=false: the uploader is a JS queue driving
    dozens of requests, a per-file failure is data, and using status codes for
    it would mean the client has to parse two different failure shapes.
    """
    if not files_svc.apply_config(session):
        return {"ok": False, "error": "no NAS is set up yet"}
    try:
        _files_guard(request)
    except HTTPException:
        return {"ok": False, "error": "cross-origin writes aren't allowed"}

    try:
        # Before any path work: an upload names its share the same way a
        # listing does, or a drop onto the second share would land in the first.
        files_svc.apply_host(session, host or share)
        dest_dir = nas.normalize_rel(path)
        inside = nas.normalize_rel(relative_path or (file.filename or ""))
        if not inside:
            return {"ok": False, "error": "no filename"}
        target = nas.normalize_rel(f"{dest_dir}/{inside}" if dest_dir else inside)
    except nas.NasError as exc:
        return {"ok": False, "error": str(exc)}

    parent = nas.parent_of(target)
    handle = None
    written = 0
    try:
        if parent:
            await run_in_threadpool(nas.ensure_dir, parent)
        handle = await run_in_threadpool(nas.open_write, target, overwrite=False)
        while True:
            chunk = await file.read(UPLOAD_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > MAX_NAS_UPLOAD_BYTES:
                raise nas.NasError(
                    f"that file is larger than {MAX_NAS_UPLOAD_BYTES // (1024**3)}GB"
                )
            await run_in_threadpool(handle.write, chunk)
    except nas.NasError as exc:
        await _abandon_upload(handle, target)
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        await _abandon_upload(handle, target)
        log.warning("upload of %s failed: %s", target, exc)
        return {"ok": False, "error": "the NAS rejected that file"}
    else:
        await run_in_threadpool(_close_quietly, handle)

    return {"ok": True, "path": target, "bytes": written}


def _close_quietly(handle) -> None:  # noqa: ANN001
    if handle is None:
        return
    try:
        handle.close()
    except Exception:  # noqa: BLE001
        pass


async def _abandon_upload(handle, target: str) -> None:  # noqa: ANN001
    """A half-written file that looks complete in a listing is worse than no
    file at all, so an aborted upload takes its own bytes with it."""
    await run_in_threadpool(_close_quietly, handle)
    if handle is None:
        return
    try:
        await run_in_threadpool(nas.delete, target)
    except Exception:  # noqa: BLE001
        pass


@router.get("/ui/files/download")
def ui_files_download(path: str, host: str = "", share: str = "", session: Session = Depends(get_session)):
    if not files_svc.apply_config(session):
        raise HTTPException(404, "no NAS is set up")
    try:
        files_svc.apply_host(session, host or share)
        entry = nas.stat(path)
    except nas.NasNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except nas.NasError as exc:
        raise HTTPException(422, str(exc)) from exc
    if entry.is_dir or entry.is_link:
        raise HTTPException(422, "that isn't a downloadable file")

    # A filename off the NAS can contain a newline, and a newline inside a
    # response header is a second header. util.content_disposition is where
    # that is dealt with, once, for this and for /media -- the two places in
    # the app that name a file to a browser.
    #
    # attachment, not inline: nothing on a NAS is rendered by this app, and
    # a .html sitting on a share must never open as a page from this origin.
    headers = {
        "Content-Disposition":
            content_disposition(entry.name, inline=False, fallback="download"),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    if entry.size is not None:
        headers["Content-Length"] = str(entry.size)

    return StreamingResponse(
        nas.iter_read(entry.rel_path),
        # ALWAYS octet-stream, ALWAYS an attachment. Guessing a type from the
        # extension would serve an .html or .svg sitting on the NAS as active
        # content from this app's own origin -- which, on a dashboard with no
        # login and a Notes section holding real text, is stored XSS with extra
        # steps.
        media_type="application/octet-stream",
        headers=headers,
    )


# Only two sizes anything on the page actually asks for (the 24px list-view
# icon and a grid tile), but bounded rather than fixed to those two: a stale
# link, or a future caller, that asked for something absurd would otherwise
# be free to make this route decode and re-encode a 4000px JPEG.
_THUMB_MIN_SIZE = 16
_THUMB_MAX_SIZE = 512


@router.get("/ui/files/thumb")
def ui_files_thumb(path: str = "", host: str = "", share: str = "", size: str = "",
                   v: str = "", session: Session = Depends(get_session)):
    """A downscaled JPEG for one image on the NAS, or 204 for anything that
    isn't one -- never a 404 or 422 for "not an image", because the caller is
    always an `<img>` tag whose `onerror` swaps back to the generic file icon
    already sitting in the DOM (see files_row.html); a status an <img> treats
    as a load failure is the entire contract that fallback depends on. A real
    problem finding the NAS or the path is exactly that kind of failure too,
    from the image tag's point of view, so it takes the same 204 rather than
    surfacing a broken-image icon or a console error nobody watching the page
    would see.

    `v` is never read below -- it exists so the URL itself changes the moment
    the file does (files_row.html sets it to the entry's own mtime), which is
    what makes the 24h Cache-Control on a 200 safe: a browser cache keyed on
    an unchanging URL would keep showing yesterday's thumbnail for a full day
    after the file underneath it changed, private/short-lived or not.
    """
    size = _int_or(size, 160)
    size = max(_THUMB_MIN_SIZE, min(size, _THUMB_MAX_SIZE))
    if not files_svc.apply_config(session):
        return Response(status_code=204)
    try:
        files_svc.apply_host(session, host or share)
        host_id = nas.active_entry_id() or ""
        data = files_svc.make_thumbnail(host_id, path, size=size)
    except nas.NasError:
        return Response(status_code=204)
    if data is None:
        return Response(status_code=204)
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={
            # Keyed by the file's own mtime+size (see make_thumbnail's cache
            # name) via the query string this URL already carries in `path` --
            # a changed file gets a NEW thumbnail at a URL nothing has cached
            # yet, so a private, short-lived cache here costs nothing and
            # saves re-decoding the same image on every render of this folder.
            "Cache-Control": "private, max-age=86400",
        },
    )


@router.get("/ui/files/preview")
def ui_files_preview(path: str = "", host: str = "", share: str = "",
                      session: Session = Depends(get_session)):
    """The NAS-side twin of /ui/media/{filename}/preview: same fragment
    shape (markdown through md_svc.render, everything else an escaped
    <pre><code>), same text-extension allowlist, same size cap. A NAS .md is
    user content exactly like a note attachment is -- it gets the same
    rendering, not a second, weaker path.

    Unlike /media, a NAS file is not served from an immutable-forever URL --
    its bytes can change under the same path at any moment, from this app or
    from someone touching the share directly -- so there is nothing here for
    a browser to cache past this one response, and the edit route below
    writes IN PLACE rather than minting a new name the way /ui/media's edit
    route has to.
    """
    if not files_svc.apply_config(session):
        raise HTTPException(404, "no NAS is set up")
    try:
        files_svc.apply_host(session, host or share)
        entry = nas.stat(path)
    except nas.NasNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except nas.NasError as exc:
        raise HTTPException(422, str(exc)) from exc
    if entry.is_dir or entry.is_link:
        raise HTTPException(422, "that isn't a previewable file")

    ext = _text_attachment_extension(entry.name)
    if ext is None:
        raise HTTPException(404, "not a previewable file")

    if entry.size is not None and entry.size > notes_svc.MAX_TEXT_EDIT_BYTES:
        return PlainTextResponse(
            '<p class="file-viewer-note">'
            "This file is too large to preview here -- use Download instead."
            "</p>"
        )

    # entry.size is what the NAS reported at stat() time, a moment ago -- read
    # with a hard stop of our own rather than trust it still matches by the
    # time the bytes actually arrive.
    chunks: list[bytes] = []
    total = 0
    for chunk in nas.iter_read(entry.rel_path):
        total += len(chunk)
        if total > notes_svc.MAX_TEXT_EDIT_BYTES:
            return PlainTextResponse(
                '<p class="file-viewer-note">'
                "This file is too large to preview here -- use Download instead."
                "</p>"
            )
        chunks.append(chunk)
    text = b"".join(chunks).decode("utf-8", errors="replace")

    if ext in ("md", "markdown"):
        return PlainTextResponse(md_svc.render(text))
    return PlainTextResponse(f'<pre class="lang-{ext}" data-lang="{ext}">'
                              f'<code>{escape(text)}</code></pre>')


@router.post("/ui/files/preview")
def ui_files_preview_save(
    request: Request, path: str = Form(""), content: str = Form(""),
    host: str = Form(""), share: str = Form(""), session: Session = Depends(get_session),
):
    """Save an edited NAS text file IN PLACE.

    The direct opposite of /ui/media/{filename}/edit's "never touch the old
    file" rule -- and rightly so, because the reason that rule exists (a
    year-long immutable Cache-Control on the URL) does not apply here at all.
    /ui/files/download above is always `Cache-Control: no-store`, so nothing
    has ever been told it may cache these bytes; rewriting the same path is
    the correct move, not a shortcut.
    """
    _files_guard(request)
    if not files_svc.apply_config(session):
        raise HTTPException(404, "no NAS is set up")
    try:
        files_svc.apply_host(session, host or share)
        entry = nas.stat(path)
    except nas.NasNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except nas.NasError as exc:
        raise HTTPException(422, str(exc)) from exc
    if entry.is_dir:
        raise HTTPException(422, "that isn't a file")

    ext = _text_attachment_extension(entry.name)
    if ext is None:
        raise HTTPException(422, "not an editable file")
    data = content.encode("utf-8")
    if len(data) > notes_svc.MAX_TEXT_EDIT_BYTES:
        raise HTTPException(413, "that file is too large to save here")

    try:
        nas.write_stream(entry.rel_path, [data], overwrite=True)
    except nas.NasDenied as exc:
        # NasReadOnly (a whole share refusing every write) is a SUBCLASS of
        # NasDenied (this login refusing this one write) -- catching the
        # parent here answers both the same way, since either one means
        # "nothing here can be changed," which is what a 403 says.
        raise HTTPException(403, str(exc)) from exc
    except nas.NasError as exc:
        raise HTTPException(422, str(exc)) from exc
    return JSONResponse({"ok": True})


class _ZipStream:
    """Where zipfile.ZipFile writes when there is no temp file to write into.

    `write()` only ever appends -- there is deliberately no working `tell()`.
    zipfile.ZipFile.__init__ calls `self.fp.tell()` to decide whether it can
    seek back later and patch a local file header with the real compressed
    size; that call raising AttributeError (there is no such method here) is
    what makes it fall back to writing zip64 data descriptors AFTER each
    entry's data instead -- the wire format a non-seekable stream has taken
    since Python 3.6, and exactly what turns "build the whole archive, then
    send it" into "send each compressed chunk as it's produced". `drain()` is
    the other half: it hands back everything written since the last drain, so
    the route below can `yield` real bytes to the browser as the NAS gives
    them up, never holding more than one file's compression buffer at a time.
    """

    def __init__(self) -> None:
        self._chunks: list[bytes] = []

    def write(self, data: bytes) -> int:
        self._chunks.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass

    def drain(self) -> bytes:
        out = b"".join(self._chunks)
        self._chunks.clear()
        return out


def _stream_zip_entries(entries: list[nas.NasEntry]) -> Iterator[bytes]:
    """The bytes of a zip containing `entries`, produced as they're written.

    Entry names are each file's full rel_path, not a name trimmed relative to
    wherever the pane happened to be browsing. That is the one rule that can
    never collide no matter what ends up selected -- two files that share a
    name in different folders keep their own path inside the archive -- and
    it costs nothing since rel_path already IS "the folder structure the
    selection sits in".

    Read side mirrors /ui/files/download exactly: nas.iter_read in fixed
    chunks, nothing ever holding more than one chunk of one file -- the NAS
    side of this was never the problem the temp file solved; see
    _ZipStream's docstring for the half that was.
    """
    stream = _ZipStream()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for entry in entries:
            with zf.open(entry.rel_path, "w") as dest:
                for chunk in nas.iter_read(entry.rel_path):
                    dest.write(chunk)
                    out = stream.drain()
                    if out:
                        yield out
            out = stream.drain()
            if out:
                yield out
    # zf's own __exit__ writes the central directory -- drained same as
    # every entry's bytes were, not a separate case.
    out = stream.drain()
    if out:
        yield out


@router.get("/ui/files/zip")
def ui_files_zip(
    path: list[str] = Query(default=[]), host: str = "", share: str = "",
    session: Session = Depends(get_session),
):
    """Stream a zip of the selected FILES, as it's built, never as a whole.

    Folders are refused outright rather than expanded one level deep: the
    selection this serves is always a flat folder listing (files.js scopes
    batch selection to one column -- see its own comment on why), so a
    directory in the selection is either a mis-click or a stale checkbox from
    before a refresh, and silently reinterpreting "this folder" as "its
    contents" would surprise a person who selected a folder expecting it to
    behave like every other download here does not.

    Nothing here writes to this app's own disk -- see _ZipStream's docstring
    for how zipfile.ZipFile is made to write to a stream instead of a seekable
    file, which is what let the old 4GB cap (chosen to keep a temp file off a
    small container disk) go away with the temp file. No Content-Length for
    the same reason: the archive's exact size isn't known until the last byte
    of it has been produced.
    """
    if not files_svc.apply_config(session):
        raise HTTPException(404, "no NAS is set up")

    paths = [p for p in path if p]
    if not paths:
        raise HTTPException(422, "nothing was selected to zip")

    try:
        files_svc.apply_host(session, host or share)
        entries = []
        total = 0
        for p in paths:
            entry = nas.stat(p)
            if entry.is_dir:
                raise HTTPException(
                    422, f"'{entry.name}' is a folder -- zip download only takes files"
                )
            total += entry.size or 0
            entries.append(entry)
    except nas.NasNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except nas.NasError as exc:
        raise HTTPException(422, str(exc)) from exc

    if total > MAX_ZIP_SELECTION_BYTES:
        raise HTTPException(
            422,
            f"that selection is larger than {MAX_ZIP_SELECTION_BYTES // (1024 ** 3)}GB "
            "-- zip fewer files at once",
        )

    zip_name = f"lifedash-files-{date.today().isoformat()}.zip"
    return StreamingResponse(
        _stream_zip_entries(entries),
        media_type="application/zip",
        headers={
            "Content-Disposition": content_disposition(zip_name, inline=False),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/ui/link-preview")
def ui_link_preview(request: Request, u: str = "", session: Session = Depends(get_session)):
    """The card for one link, fetched on first sight and cached after.

    Loaded by the placeholder markdown.py leaves behind (hx-trigger="load"), so
    the wall renders instantly and the cards fill in -- rather than a note's
    save waiting on somebody else's web server.

    The URL arrives from the page, which means it arrives from a note body,
    which means it is not to be trusted: link_preview.check_url is the boundary
    and it refuses anything that is not public http(s). A refusal renders the
    plain link, the same thing that was there before.
    """
    preview = None
    try:
        preview = link_preview.get_or_fetch(session, u)
    except link_preview.PreviewRefused as exc:
        log.info("link preview refused for %r: %s", u[:200], exc)
    except Exception:                                  # noqa: BLE001
        # A card is decoration. Whatever went wrong fetching one, the note it
        # belongs to still has to render.
        log.exception("link preview failed for %r", u[:200])
    return templates.TemplateResponse(
        request, "partials/link_card.html", {"preview": preview, "url": u},
    )


@router.post("/ui/link-preview/style")
def ui_link_preview_style(
    request: Request, u: str = Form(""), style: str = Form(""),
    session: Session = Depends(get_session),
):
    """Remember whether this link is drawn as a card or left as a URL.

    Answers with the link in its new form, so the one that was right-clicked
    swaps in place -- no reload, and nothing else on the wall moves.
    """
    preview = None
    try:
        preview = link_preview.set_style(session, u, card=(style == "card"))
    except link_preview.PreviewRefused as exc:
        log.info("link style refused for %r: %s", u[:200], exc)
    return templates.TemplateResponse(
        request, "partials/link_card.html", {"preview": preview, "url": u},
    )


@router.get("/preview-image/{filename}")
def serve_preview_image(filename: str):
    """A cached preview picture. Its own directory and its own route, because
    these are not note assets -- see models.LinkPreview."""
    path = link_preview.image_path(filename)
    if path is None:
        raise HTTPException(404, "not found")
    return FileResponse(
        path,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _text_attachment_extension(filename: str) -> str | None:
    """The lowercase extension (no dot) if it's one of TEXT_EDITABLE_EXTENSIONS,
    else None. Checked against the FILENAME on the URL, not the database --
    the stored name already carries the real extension (store_upload named
    it), so this needs no session at all for the read side."""
    _, ext = os.path.splitext(filename)
    ext = ext.lstrip(".").lower()
    return ext if ext in notes_svc.TEXT_EDITABLE_EXTENSIONS else None


@router.get("/ui/media/{filename}/preview")
def ui_media_preview(filename: str):
    """A read-only fragment for the file-viewer overlay: markdown through the
    same renderer a note body gets, everything else an escaped <pre><code>.

    Never innerHTML'd from raw bytes on the client -- this route does the one
    piece of trust-sensitive work (deciding what markup exists) and hands
    back something already safe to inject, the same contract
    /ui/notes/render makes with the editor.
    """
    ext = _text_attachment_extension(filename)
    if ext is None:
        raise HTTPException(404, "not a previewable attachment")
    path = notes_svc.asset_path(filename)
    if path is None:
        raise HTTPException(404, "not found")

    if os.path.getsize(path) > notes_svc.MAX_TEXT_EDIT_BYTES:
        return PlainTextResponse(
            '<p class="file-viewer-note">'
            "This file is too large to preview here -- use Download instead."
            "</p>"
        )

    with open(path, "rb") as fh:
        text = fh.read().decode("utf-8", errors="replace")

    if ext in ("md", "markdown"):
        return PlainTextResponse(md_svc.render(text))
    # class="lang-{ext}" is the same convention render()'s own fenced code
    # blocks use (see markdown.py's _table_html neighbour, the fence branch) --
    # highlight.js's fragmentFor() reads a block's language off exactly this
    # pattern, so a block built here gets the same colouring pass in the
    # viewer that a code block gets inside a rendered note.
    return PlainTextResponse(f'<pre class="lang-{ext}" data-lang="{ext}">'
                              f'<code>{escape(text)}</code></pre>')


@router.post("/ui/media/{filename}/edit")
def ui_media_edit(
    filename: str, content: str = Form(...), session: Session = Depends(get_session),
):
    """Save an edited attachment as a NEW asset and hand back its URL.

    /media is served `Cache-Control: immutable` for a year (see serve_media
    below) -- rewriting the file IN PLACE would be invisible to any browser
    or tab that already has the old bytes cached under that filename. So this
    never touches the old file: it stores a fresh one (store_upload's usual
    random name, same original_name and extension) and the CLIENT repoints
    this note's chip at it. Any other note still linking the old filename
    keeps seeing the old contents -- an asymmetry that falls straight out of
    the immutable-cache design, not a bug in this route.
    """
    ext = _text_attachment_extension(filename)
    if ext is None:
        raise HTTPException(422, "not an editable attachment")
    data = content.encode("utf-8")
    if len(data) > notes_svc.MAX_TEXT_EDIT_BYTES:
        raise HTTPException(413, "that file is too large to save here")

    old = session.scalar(
        select(NoteAsset).where(NoteAsset.filename == filename, NoteAsset.trashed_at.is_(None))
    )
    if old is None:
        raise HTTPException(404, "not found")

    asset = notes_svc.store_upload(
        session, data=data, content_type=old.content_type, original_name=old.original_name,
    )
    session.commit()
    return JSONResponse({"url": f"/media/{asset.filename}"})


@router.get("/media/{filename}")
def serve_media(filename: str, session: Session = Depends(get_session)):
    """Serve an uploaded image off the data volume.

    Not a StaticFiles mount: the media directory is created at runtime next to
    the database, and mounting a directory that may not exist at import time is
    how you get a boot failure on a fresh volume. The filename is matched
    against the shape store_upload() generates, so a traversal attempt is a 404
    rather than a sanitisation problem.
    """
    # Live first, then the archive: a removed attachment stays downloadable
    # for its grace period, which is the difference between an archive and a
    # delay before deletion.
    path = notes_svc.asset_path(filename) or notes_svc.trashed_asset_path(filename)
    if path is None:
        raise HTTPException(404, "not found")

    # The name on disk is random by design -- two phone screenshots are both
    # IMG_0001 -- so the real one lives only in the database, and until this
    # header existed nothing ever put it on the wire. A saved attachment called
    # "qv3OZWL3xwVEeiuoePlpJw.pdf" is what that looked like from the outside.
    #
    # `inline`, not `attachment`: this route also serves the pictures a note
    # renders, and those have to keep drawing in the page. Inline still names
    # the file for a Save As, which is the whole point.
    asset = session.scalar(select(NoteAsset).where(NoteAsset.filename == filename))
    disposition = content_disposition(asset.original_name if asset else None)
    # nosniff belt-and-braces: the extension is always one this app chose from
    # its own allowlist, so the Content-Type is already an image -- but these
    # bytes came from outside, and a browser that decides for itself what they
    # are is the one thing that could turn an upload into a document.
    headers = {
        "Cache-Control": "public, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    if disposition:
        headers["Content-Disposition"] = disposition
    return FileResponse(path, headers=headers)


# The icon set, served from ROOT paths as well as /static.
#
# Root matters because plenty of consumers never parse the HTML: a browser
# probing /favicon.ico, iOS looking for /apple-touch-icon.png when adding to the
# home screen, feed readers, link unfurlers. Anything that only exists under
# /static is invisible to all of them.
#
# Content types are stated explicitly rather than guessed from the extension.
# FileResponse guesses via mimetypes, and on a stripped container image that
# table has been known to answer application/octet-stream for .ico -- which a
# browser will not render as an icon.
_ICON_FILES = {
    "favicon.ico": "image/x-icon",
    "favicon.svg": "image/svg+xml",
    "favicon-32.png": "image/png",
    "apple-touch-icon.png": "image/png",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
}


def _icon_response(name: str) -> FileResponse:
    app_dir = os.path.dirname(os.path.dirname(__file__))   # app/routers -> app
    return FileResponse(
        os.path.join(app_dir, "static", name),
        media_type=_ICON_FILES[name],
        headers={
            # A day, not a year: these are requested without a cache-busting
            # query string by everything that probes root, so a long max-age is
            # how a stale icon outlives three redeploys.
            "Cache-Control": "public, max-age=86400",
        },
    )


@router.get("/favicon.ico")
def favicon():
    return _icon_response("favicon.ico")


@router.get("/favicon.svg")
def favicon_svg():
    return _icon_response("favicon.svg")


@router.get("/apple-touch-icon.png")
def apple_touch_icon():
    return _icon_response("apple-touch-icon.png")


@router.get("/apple-touch-icon-precomposed.png")
def apple_touch_icon_precomposed():
    """Older iOS asks for this exact name first and falls back to the one above.
    Same bytes; the suffix only ever meant "don't add your own gloss", which
    modern iOS doesn't do anyway."""
    return _icon_response("apple-touch-icon.png")


@router.get("/manifest.webmanifest")
def webmanifest():
    """What Android/Chrome reads when the dashboard is added to a home screen.
    Served from a route rather than a static file so the name and colours can't
    drift from the app's own."""
    return JSONResponse(
        {
            "name": "Life Dash",
            "short_name": "Life Dash",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0f1115",
            "theme_color": "#0f1115",
            "icons": [
                {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"},
                {
                    "src": "/static/icon-512.png", "sizes": "512x512",
                    "type": "image/png", "purpose": "maskable",
                },
            ],
        },
        media_type="application/manifest+json",
    )


# ----------------------------------------------------------------------- guide
#
# The human guide -- furniture, like /api-docs, not a Section row: nobody
# should have to seed a DB entry to get a page explaining the DB entries. It
# lives off the sidebar for the same reason /api-docs does (linked from
# Settings instead) and is declared here, ABOVE section_page, for the same
# routing reason every other literal path in this file is: a bare "/{slug}"
# registered first would swallow it. "guide" is in RESERVED_SLUGS (models.py)
# so a Section can never claim the slug out from under this route either.
@router.get("/guide")
def guide_page(request: Request, session: Session = Depends(get_session)):
    ctx = _sidebar_context(session, request)
    # Slice 9G: the four longest "Using it" partials (notes/posts/projects/
    # settings) now fold their full prose behind a <details> in the drawer,
    # where a short summary goes first -- but a dedicated guide page IS the
    # place for the whole thing at once, so it asks for it open by passing
    # this. Jinja's include shares the calling template's context by default,
    # so setting it once here reaches every "help/_using_*.html" this page
    # includes below; the partials that don't check `expanded` simply ignore
    # it.
    ctx["expanded"] = True
    # _render, not a bare TemplateResponse: it's what fills in `device_name`
    # (from `device_view`, itself already inside `ctx` via _sidebar_context)
    # for _sidebar.html's own device badge, and names an unnamed device on
    # first sight. Skipping it left the guide page's sidebar footer showing
    # the device icon with no name at all -- every section page goes through
    # _render already; this one just forgot to.
    return _render(request, session, "guide.html", ctx, sidebar_ctx=ctx)


# ------------------------------------------------------------------ help drawer
#
# One fragment per module (app/templates/help/{kind}.html), loaded lazily by
# the "?" button in every page header -- see the `?` button's own hx-get in
# each section_*.html and overview.html. Also declared here, ABOVE
# section_page, for the same routing reason /guide and /sw.js are: this path
# has two segments (/ui/help/<slug>) so it can never collide with the bare
# "/{slug}" catch-all below, but it is grouped with the other
# above-section_page routes anyway so nobody has to rediscover that reasoning
# a second time.
#
# Keyed off the SECTION'S KIND, not its slug -- a renamed-and-reordered
# Settings row (Menu options lets every section be renamed) is still a
# "settings" kind, and that is what picks the template, the same rule
# section_page's own dispatch above follows. "home" is not a Section row at
# all (see overview() and guide.html's own note on why Home isn't in the
# sidebar), so it is special-cased directly rather than looked up.
HELP_KINDS = frozenset({
    "weather", "bookmarks", "posts", "notes", "files", "projects", "settings",
    "lists",
})

# The drawer's own <h2> -- one word for every kind (Section.display_title can
# be a rename, e.g. Settings' menu-order box, and the drawer explains the
# MODULE, not whatever this device happens to call it).
HELP_TITLES = {
    "home": "Home", "weather": "Weather", "bookmarks": "Bookmarks",
    "posts": "Posts", "notes": "Notes", "files": "Files",
    "projects": "Projects", "settings": "Settings", "lists": "Lists",
}


@router.get("/ui/help/{slug}")
def help_drawer(slug: str, request: Request, session: Session = Depends(get_session)):
    if slug == "home":
        return templates.TemplateResponse(
            request, "help/home.html", {"slug": "home", "title": HELP_TITLES["home"]},
        )

    section = session.scalar(select(Section).where(Section.slug == slug))
    # A hidden section (Settings' per-device "hide from this device's menu",
    # or the GLOBAL Show checkbox) still gets help -- hiding it from the nav
    # doesn't mean the page it still opens has none. What DOES 404 is a slug
    # this app has no help partial for at all: an unbuilt stub kind, or a
    # "link" section that only ever redirects somewhere else.
    if section is None or section.kind not in HELP_KINDS:
        raise HTTPException(404, "no help for this page")
    return templates.TemplateResponse(
        request, f"help/{section.kind}.html",
        {"slug": slug, "section": section, "title": HELP_TITLES[section.kind]},
    )


# ----------------------------------------------------------------- offline sw
#
# A service worker's scope is the directory it's SERVED FROM, not wherever
# it's registered from -- registering "/static/sw.js" would only ever be able
# to control pages under /static/, which is nothing this app renders. Serving
# it at root, and here rather than as a plain StaticFiles hit, gets it two
# things a versioned /static/ asset can't: the Service-Worker-Allowed header
# (belt-and-suspenders for the same scope rule, for the one browser that
# checks it) and NO immutable cache header -- a service worker script that
# browsers cached for a year would mean a bugfixed worker never reaches a
# single phone. Declared here, ABOVE section_page, for the same routing
# reason every other literal path in this file is -- see the note on
# RESERVED_SLUGS there. "sw.js" is NOT in RESERVED_SLUGS (models.py) because
# this slice doesn't touch models.py; a Section slugged "sw.js" would shadow
# this route and should be added to that denylist in a follow-up.
@router.get("/sw.js")
def service_worker():
    app_dir = os.path.dirname(os.path.dirname(__file__))   # app/routers -> app
    return FileResponse(
        os.path.join(app_dir, "static", "sw.js"),
        media_type="application/javascript",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache",
        },
    )


# --------------------------------------------------------------------- section
#
# REGISTERED LAST, ON PURPOSE. Starlette matches routes in the order they were
# registered, first match wins, with no static-beats-dynamic precedence -- so a
# bare "/{slug}" declared above /favicon.ico or /media/{filename} silently
# swallows them, and the browser's default favicon request ends up looking up a
# section called "favicon.ico" and 404ing. Everything with a literal path has to
# be declared before this function. See RESERVED_SLUGS for the other half of the
# same problem.
@router.get("/{slug}")
def section_page(
    slug: str, request: Request,
    date: str | None = None, zip: str | None = None, q: str | None = None,
    tag: str | None = None, archived: str | None = None,
    # Notes-only: opens the Archive view  the same way `archived`
    # above opens Trash -- see _notes_context's own docstring for why the
    # two are never both true.
    shelf: str | None = None,
    path: str | None = None,
    # `share` is what this was called when a NAS was one host with several
    # shares. Still accepted so a bookmarked /files?share=... keeps meaning the
    # share it always meant -- files_svc.apply_host resolves a share name too.
    host: str | None = None, share: str | None = None,
    note: int | None = None,
    # Only the notes branch reads this -- notes_body.html's own "Date"/"My
    # order" chips carry it explicitly; a plain page load or reload omits it
    # and falls back to NOTE_ORDER_COOKIE, same shape as `sort`/`dir` below.
    order: str | None = None,
    # How many posts the feed shows. Only the posts branch reads it; it lives
    # here because section_page is the one route every page comes through.
    limit: int | None = None,
    # Posts-only, same reasoning as `limit` above. `post` is a thread's root
    # id -- its presence is what turns /posts into the thread view rather
    # than the feed. `author` is a handle chip (`?author=handle`); `mentions`
    # / `unread` are the two inbox-backed toggles, carried as "1"/"" rather
    # than bool so an absent query param and an explicit "0" both read false.
    post: int | None = None, author: str | None = None,
    mentions: str | None = None, unread: str | None = None,
    # Posts-only, from the help drawer's own "Report a bug" link
    # (`/posts?compose=1&tags=bug`): open the composer already expanded, with
    # `tags` (comma-separated) pre-applied. Any other page that wants to land
    # on Posts mid-compose can use the same two params.
    compose: str | None = None, tags: str | None = None,
    # Only the files branch reads these -- a sort chip's own hx-get carries
    # them explicitly; every other link to this page omits them and falls
    # back to the FILES_SORT_COOKIE default, same as `path` falls back to the
    # host's configured default when it's None.
    sort: str | None = None, dir: str | None = None,
    # Projects-only. `project` picks a board off the switcher (absent shows
    # the project grid); `view` is Board|List|Gantt|Calendar, falling back to
    # the `project_view` key of the lifedash_view cookie (see device.py) the
    # same way `order` falls back to NOTE_ORDER_COOKIE above; `item` deep-
    # links an item's own note into the editor modal; `month` is the
    # calendar view's own YYYY-MM (defaulting to the current month); `due`
    # is the Calendar's own "+N more" link, filtering the List view down to
    # one day (see _projects_context).
    project: int | None = None, view: str | None = None,
    item: int | None = None, month: str | None = None, due: str | None = None,
    # Slice 9A's filter bar: `assignee`/`priority`/`due_status` are chip
    # values, `tag`/`q` are shared with the feed's own params above (a plain
    # substring for `q`, a bare tag for `tag`) since Projects and Posts never
    # render from the same branch of this function. `due_status` is a
    # DIFFERENT query param from `due` above on purpose -- `due` already
    # means "this exact date" (the Calendar's own overflow link); the filter
    # bar's Due chip means "overdue / this week / no date" instead (see
    # services/projects.py's own DUE_FILTER_VALUES), which would silently
    # break that Calendar link if the two shared one name. None (not "")
    # for all five is what tells _resolve_board_filters this request carries
    # no filter bar at all, falling back to the per-project cookie instead of
    # reading as "every filter explicitly cleared."
    assignee: str | None = None, priority: str | None = None, due_status: str | None = None,
    # The board's own swimlane grouping and card-density toggle -- one value
    # per device (see device.py's own BOARD_GROUP_VALUES/DENSITY_VALUES),
    # not per project.
    group: str | None = None, density: str | None = None,
    # Lists-only: which board /lists is showing, absent for the tile grid.
    # `str`, not `int`, for the same reason `project`'s siblings above are
    # spelled out at length -- a tile's own back-link renders `?board=`
    # unconditionally on some paths, and an EMPTY value there must not 422
    # (see _int_or's own docstring and tests/test_phase167).
    board: str | None = None,
    # Lists-only: opens the Trash view (a list's own "Delete" moves it here
    # now, not a hard delete) -- same `str`, "empty must not 422" rule
    # `archived` above already follows for this page's Archived view; see
    # tests/test_phase167.
    trashed: str | None = None,
    session: Session = Depends(get_session),
):
    section = session.scalar(select(Section).where(Section.slug == slug))
    if section is None:
        raise HTTPException(404, "section not found")

    # Computed once and threaded through _render() so the weather branch below
    # doesn't trigger a second get_weather_assessment() call for the same request.
    sidebar_ctx = _sidebar_context(session, request)

    if section.kind == "weather":
        # `?zip=` peeks at somewhere that isn't home. That costs a second
        # get_weather_assessment call for this request (the sidebar's is for
        # home and still needed for the storm badge) -- only when peeking, and
        # both are cache-backed, so it's a DB read in the normal case.
        weather = sidebar_ctx["weather_assessment"]
        # Cheap and opportunistic, same rule as the notes archive: no cron, so
        # dead per-storm cache rows and last season's snapshots go on the way
        # into the page that made them.
        try:
            if weather_svc.purge_weather_history(session):
                session.commit()
        except Exception:  # noqa: BLE001
            session.rollback()
        viewing = None
        zip_error = None
        if zip:
            geocoded = location_svc.geocode_zip_cached(session, zip)
            session.commit()
            if geocoded is None:
                zip_error = f"Couldn't find ZIP {zip}."
            else:
                weather = weather_svc.get_weather_assessment(
                    session, coords=(geocoded["lat"], geocoded["lon"]), zip_for_pollen=zip
                )
                session.commit()
                viewing = {"zip": zip, "label": geocoded["display_name"]}

        return _render(
            request, session, "section_weather.html",
            {
                "section": section, "weather": weather,
                "viewing": viewing, "zip_error": zip_error,
                "home_zip": (session.get(KVSetting, "home_zip").value
                             if session.get(KVSetting, "home_zip") else ""),
            },
            sidebar_ctx=sidebar_ctx,
        )

    if section.kind == "bookmarks":
        return _render(
            request, session, "section_bookmarks.html",
            _bookmarks_context(session, section),
            sidebar_ctx=sidebar_ctx,
        )

    if section.kind == "files":
        return _render(
            request, session, "section_files.html",
            _files_context(request, session, section, path=path, host=host or share,
                           sort=sort, direction=dir),
            sidebar_ctx=sidebar_ctx,
        )

    if section.kind == "posts":
        # Whoever this device acts as -- still handed to the templates as
        # `owner` (post_card.html's "my post"/"my reaction" checks read that
        # name), and it IS the owner for any device nobody has assigned.
        owner = actors_svc.current(session, request)

        # /posts?post=<id> -- the thread view. Only a ROOT's own id is a
        # thread's URL (see models.py::Post's own note on why a root is not
        # its own root); a reply's id 404s rather than silently rendering
        # its own root's thread under a URL that names a different post.
        if post:
            root = session.get(Post, post)
            if root is None or root.root_id is not None:
                raise HTTPException(404, "post not found")
            if owner is not None:
                thread_ids = [p.id for p in posts_svc.thread(session, root)]
                if posts_svc.mark_seen(session, owner, post_ids=thread_ids):
                    session.commit()
                    # The sidebar badge just moved; a stale copy computed
                    # before mark_seen ran would show last request's count
                    # for the one page load that is supposed to prove it works.
                    sidebar_ctx = dict(sidebar_ctx)
                    sidebar_ctx["badges"] = _badges(
                        session, _device_view(request)["hidden_note_tags"], request,
                    )
            _touch_recent(session, request, "posts", root.id)
            return _render(
                request, session, "section_post_thread.html",
                {"section": section, **_post_card_ctx(
                    session, root, section, owner=owner, thread=True, request=request,
                )},
                sidebar_ctx=sidebar_ctx,
            )

        mentions_on = mentions in ("1", "true", "on")
        unread_on = unread in ("1", "true", "on")
        if owner is not None:
            marked = 0
            if mentions_on:
                marked += posts_svc.mark_seen(session, owner, kind="mention")
            if unread_on:
                marked += posts_svc.mark_seen(session, owner)
            if marked:
                session.commit()
                sidebar_ctx = dict(sidebar_ctx)
                sidebar_ctx["badges"] = _badges(
                    session, _device_view(request)["hidden_note_tags"], request,
                )

        response = _render(
            request, session, "section_posts.html",
            _posts_context(
                session, section, request, tag=tag, q=q, archived=bool(archived),
                limit=max(POSTS_PER_PAGE, min(limit or 0, 1000)),
                author=author, mentions=mentions_on, unread=unread_on, sort=sort,
                compose_open=compose in ("1", "true", "on"),
                compose_tags=[t for t in (tags or "").split(",") if t.strip()],
            ),
            sidebar_ctx=sidebar_ctx,
        )
        # Remember this device's chosen sort -- same "an explicit choice
        # updates the per-device default" rule the Projects view switcher
        # above follows, including the same "skip when this device has no
        # name cookie yet" guard (see that block's own comment).
        device_view = sidebar_ctx["device_view"]
        resolved_sort = _resolve_posts_sort(request, sort)
        if (sort in device_svc.POSTS_SORT_VALUES and sort != device_view.get("posts_sort", "new")
                and device_view.get("name")):
            response.set_cookie(
                device_svc.COOKIE_NAME,
                device_svc.serialize_view(device_view, posts_sort=resolved_sort),
                max_age=device_svc.COOKIE_MAX_AGE, path="/", samesite="lax",
            )
        return response

    if section.kind == "notes":
        # Cheap and opportunistic: this app runs no cron, so an expired
        # archive (Settings -> Trash retention) is purged for good the next time anyone opens Notes, not on
        # a schedule. Never worth failing the page over.
        try:
            notes_svc.purge_expired_archives(session)
            notes_svc.purge_trashed_assets(session)
            # Uploads nobody ever saved a note around. Binned rather than
            # deleted, so if this ever gets it wrong the file is sitting in
            # the archive below instead of gone.
            notes_svc.trash_orphaned_uploads(session)
            # The abandoned-tab backstop for /ui/notes/start: notes.js's own
            # close-time discard covers every graceful close, this covers the
            # phone that got locked mid-thought. See EMPTY_NOTE_SWEEP_HOURS.
            notes_svc.sweep_empty_notes(session)
            session.commit()
        except Exception:  # noqa: BLE001
            session.rollback()
        ctx = _notes_context(
            session, section, tag=tag, q=q, archived=bool(archived), shelf=bool(shelf),
            order=_resolve_note_order(request, order),
            hidden_tags=sidebar_ctx["device_view"]["hidden_note_tags"],
        )
        # ?note=<id> opens that note, rendered into the modal slot server-side.
        # It is what makes a note linkable at all -- from the homepage, from a
        # bookmark, from a message to yourself -- where before, opening one was
        # only ever a click on a tile that had to already be on screen.
        if note is not None:
            wanted = session.get(Note, note)
            # A note that IS an item lives on Projects now, not Notes -- see
            # /ui/notes/start and services/projects.py's module docstring for
            # why an item is a Note underneath. A stale `/notes?note=` link to
            # one (an old bookmark, a message to yourself from before it
            # moved) still has to land somewhere real rather than 404 or open
            # a card inside the wrong editor's chrome.
            if wanted is not None and wanted.kind == "item" and wanted.item is not None:
                return RedirectResponse(
                    url=f"/projects?project={wanted.item.project_id}&item={wanted.id}",
                    status_code=302,
                )
            # A note that is gone, or archived, is not an error: the link is
            # simply older than the note. The page it lives on is still the
            # right answer.
            if wanted is not None and wanted.archived_at is None:
                ctx["open_note"] = wanted
                ctx["note_colors"] = notes_svc.NOTE_COLORS
                _touch_recent(session, request, "notes", wanted.id)
        return _render(
            request, session, "section_notes.html", ctx, sidebar_ctx=sidebar_ctx,
        )

    if section.kind == "projects":
        device_view = sidebar_ctx["device_view"]
        resolved_view = view if view in device_svc.PROJECT_VIEWS else device_view.get("project_view", "board")
        filters_explicit = {
            "assignee": assignee, "priority": priority, "tag": tag, "due": due_status, "q": q,
        }
        resolved_filters = _resolve_board_filters(request, project, filters_explicit)
        resolved_group = group if group in device_svc.BOARD_GROUP_VALUES else device_view.get("board_group", "none")
        resolved_density = (
            density if density in device_svc.DENSITY_VALUES else device_view.get("board_density", "comfortable")
        )
        ctx = _projects_context(
            session, section, request, project_id=project, view=resolved_view, item_id=item,
            month=month, sort=sort or "position", direction=dir or "asc", due=due,
            archived=bool(archived), filters=resolved_filters, group=resolved_group,
            density=resolved_density,
        )
        if ctx.get("project") is not None:
            _touch_recent(session, request, "projects", ctx["project"].id)
        response = _render(
            request, session, "section_projects.html", ctx, sidebar_ctx=sidebar_ctx,
        )
        # Remember this device's last view/filters/group/density -- same "an
        # explicit choice updates the per-device default" rule NOTE_ORDER_COOKIE's
        # own chips follow. Skipped when this device has no name cookie yet:
        # _render is about to mint one and write its own Set-Cookie for
        # lifedash_view, and a second one here for the same cookie would only
        # race it -- the next navigation (now that a name exists) persists
        # whatever changed instead.
        filters_given = any(v is not None for k, v in filters_explicit.items())
        stored_filters = device_view.get("board_filters", {})
        new_stored_filters = dict(stored_filters)
        if filters_given and project:
            key = str(project)
            if resolved_filters:
                new_stored_filters[key] = resolved_filters
            else:
                new_stored_filters.pop(key, None)
        view_changed = view in device_svc.PROJECT_VIEWS and view != device_view.get("project_view", "board")
        filters_changed = filters_given and new_stored_filters != stored_filters
        group_changed = group is not None and resolved_group != device_view.get("board_group", "none")
        density_changed = density is not None and resolved_density != device_view.get("board_density", "comfortable")
        if device_view.get("name") and (view_changed or filters_changed or group_changed or density_changed):
            response.set_cookie(
                device_svc.COOKIE_NAME,
                device_svc.serialize_view(
                    device_view,
                    project_view=(
                        view if view in device_svc.PROJECT_VIEWS
                        else device_view.get("project_view", "board")
                    ),
                    board_filters=new_stored_filters,
                    board_group=resolved_group,
                    board_density=resolved_density,
                ),
                max_age=device_svc.COOKIE_MAX_AGE, path="/", samesite="lax",
            )
        return response

    if section.kind == "lists":
        # Cheap and opportunistic, the same "on the way into the page" rule
        # the notes branch above follows for its own Trash -- the hourly
        # housekeeping tick is the guarantee underneath this, not a
        # replacement for it (see notes_svc.housekeeping_tick).
        lists_svc.purge_expired_trashed_boards(session)
        wanted_board = lists_svc.get_board(session, _int_or(board or "", 0)) if board else None
        if wanted_board is not None and wanted_board.trashed_at is not None:
            return RedirectResponse(url="/lists?trashed=1", status_code=303)
        ctx = _lists_context(
            session, section, board_id=_int_or(board or "", 0) or None,
            # Parsed by value, not bool(): "Back to lists" used to link to
            # `?archived=0`, and bool("0") is True, so it never left the
            # Archived view.
            archived=archived in ("1", "true", "on"),
            trashed=trashed in ("1", "true", "on"),
        )
        if ctx.get("board") is not None:
            _touch_recent(session, request, "lists", ctx["board"].id)
        return _render(
            request, session, "section_lists.html", ctx, sidebar_ctx=sidebar_ctx,
        )

    if section.kind == "link":
        # The sidebar links straight out, so this only catches a typed or
        # bookmarked URL. Target comes from the row, never from user input.
        target = (section.config or {}).get("url")
        if not target:
            raise HTTPException(404, "link section has no url configured")
        return RedirectResponse(url=target, status_code=307)

    if section.kind == "settings":
        return _render(
            request, session, "settings.html",
            {"section": section, **_settings_context(request, session)},
            sidebar_ctx=sidebar_ctx,
        )

    if section.kind == "docs":
        # /api-docs is the canonical, memorable URL (promised in main.py's own
        # description and in CLAUDE.md) -- the sidebar link redirects there
        # rather than rendering a second copy of the same content.
        return RedirectResponse(url="/api-docs")

    # Anything else falls back to a stub so navigation never 404s.
    return _render(request, session, "section_stub.html", {"section": section})
