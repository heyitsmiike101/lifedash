"""Machine-facing API. Everything an AI agent needs lives under /api/v1.

Two things an agent can write: a post on the wall (POST /posts) and a note
(POST /notes). Everything else here is either read-only or a setting.

A dated research briefing is just a post, filed through POST /posts.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.auth import require_admin_write, require_any_read, require_scope
from app.config import settings
from app.db import get_session
from app.mcp.registry import PROMPT_NAMES as MCP_PROMPT_NAMES
from app.mcp.registry import RESOURCE_URIS as MCP_RESOURCE_URIS
from app.mcp.registry import TOOL_TABLE as MCP_TOOL_TABLE
from app.models import (
    Actor,
    ApiKey,
    Bucket,
    KVSetting,
    Link,
    Note,
    Post,
    Project,
    ProjectItem,
    Reaction,
    Section,
    utcnow,
)
from app.schemas import (
    ActorIn,
    ActorOut,
    BookmarkCategoryOut,
    BookmarkIn,
    BookmarkOut,
    BookmarkUpdate,
    BucketDeleteIn,
    BucketIn,
    BucketUpdate,
    BulkItemsIn,
    DependencyIn,
    InboxSeenIn,
    ItemIn,
    ItemMoveIn,
    ItemUpdate,
    LinkIn,
    LocationOut,
    LocationUpdate,
    MentionOut,
    NoteAppendIn,
    NoteIn,
    NoteOut,
    NoteUpdate,
    NotifyOut,
    NotifyUpdate,
    PinIn,
    PostIn,
    PostOut,
    PostUpdate,
    ProjectIn,
    ProjectOut,
    ProjectUpdate,
    ReactionIn,
    TaskCheckIn,
)
from app.services import actors as actors_svc
from app.services import api_keys
from app.services import bookmarks as bookmarks_svc
from app.services import links as links_svc
from app.services import notes as notes_svc
from app.services.note_conflict import stale_stamp
from app.services import posts as posts_svc
from app.services import projects as projects_svc
from app.services import location as location_svc
from app.services import weather as weather_svc
from app.services.geo import home_coords
from app.util import ensure_utc
from app.version import APP_VERSION, BUILD_ID, BUILT_AT, UPDATED_BY

router = APIRouter(prefix="/api/v1")


def _parse_since(since: str | None) -> datetime | None:
    """Shared by every list endpoint that accepts `?since=` -- an ISO 8601
    timestamp, used to poll "what changed since I last looked" instead of
    re-reading a whole collection on every run.

    Returned NAIVE (UTC), matching the naive-but-always-UTC storage every
    timestamp column round-trips through SQLite as (see models.py) -- a
    tz-aware value compared against those columns would bind as an
    offset-bearing string and silently never match anything stored before
    this filter existed.
    """
    if since is None:
        return None
    try:
        dt = datetime.fromisoformat(since)
    except ValueError as exc:
        raise HTTPException(422, f"since must be ISO 8601: {exc}") from exc
    return ensure_utc(dt).replace(tzinfo=None)


# -------------------------------------------------------------------- version


@router.get("/version", tags=["System"])
def version() -> dict[str, Any]:
    """Cheap, unauthenticated build identity. The client polls this to detect a
    redeploy and hard-refresh; `build` changes on every deploy (process restart),
    `version` only on a hand-bumped release. `built_at` is when AI last shipped."""
    return {
        "version": APP_VERSION,
        "build": BUILD_ID,
        "built_at": BUILT_AT.isoformat(),
        "updated_by": UPDATED_BY,
    }


# --------------------------------------------------------------------- health


@router.get("/health", tags=["System"])
def health(session: Session = Depends(get_session)) -> dict[str, Any]:
    db_ok = True
    detail: str | None = None
    try:
        session.execute(select(1)).scalar_one()
    except Exception as exc:  # pragma: no cover - only on a genuinely broken db
        db_ok = False
        detail = str(exc)

    return {
        "status": "ok" if db_ok else "degraded",
        "db_ok": db_ok,
        "detail": detail,
        "server_time": datetime.now(UTC).isoformat(),
        "counts": {
            "sections": session.scalar(select(func.count()).select_from(Section)) or 0,
            "notes": session.scalar(select(func.count()).select_from(Note)) or 0,
        },
    }


# ------------------------------------------------------------------- manifest


@router.get("/manifest", tags=["System"])
def manifest(request: Request, session: Session = Depends(get_session)) -> dict[str, Any]:
    """The one URL an agent fetches first. Open, like /health and /version --
    an agent has to be able to read "how do I authenticate" before it has
    anything to authenticate WITH. Everything named here is documented in
    full at /llms.txt; this is the machine-readable index of it, not a
    replacement for reading it."""
    base_url_hint = str(request.base_url).rstrip("/")
    any_key_exists = bool(
        session.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.revoked_at.is_(None)))
    )
    return {
        "app": "Life Dash",
        "version": APP_VERSION,
        "base_url_hint": base_url_hint,
        "auth": {
            "header": "Authorization: Bearer <key>",
            "scopes": {resource: "r | w | rw | unset" for resource in api_keys.RESOURCES},
            "enforcement": {
                "reads_require_key": api_keys.require_key_for_reads(session),
                "writes_require_key": (
                    any_key_exists
                    or bool(settings.api_token)
                    or api_keys.require_key_for_writes(session)
                ),
                "note": (
                    "A fresh install with no key at all is open for both. "
                    "Making the first key in Settings -> API keys turns both "
                    "on; see /llms.txt#auth for exactly what each covers."
                ),
            },
        },
        "resources": [
            {
                "name": "notes",
                "list": "GET /api/v1/notes",
                "create": "POST /api/v1/notes",
                "docs_anchor": "/llms.txt#notes",
            },
            {
                "name": "posts",
                "list": "GET /api/v1/posts",
                "create": "POST /api/v1/posts",
                "docs_anchor": "/llms.txt#posts",
            },
            {
                "name": "actors",
                "list": "GET /api/v1/actors",
                "create": "POST /api/v1/actors",
                "docs_anchor": "/llms.txt#actors",
            },
            {
                "name": "inbox",
                "list": "GET /api/v1/inbox",
                "create": None,
                "docs_anchor": "/llms.txt#inbox",
            },
            {
                "name": "projects",
                "list": "GET /api/v1/projects",
                "create": "POST /api/v1/projects",
                "docs_anchor": "/llms.txt#projects",
            },
            {
                "name": "lists",
                "list": "GET /api/v1/lists",
                "create": "POST /api/v1/lists",
                "docs_anchor": "/llms.txt#lists",
            },
            {
                "name": "links",
                "list": "GET /api/v1/{kind}/{id}/links",
                "create": "POST /api/v1/links",
                "docs_anchor": "/llms.txt#links",
            },
            {
                "name": "bookmarks",
                "list": "GET /api/v1/bookmarks",
                "create": "POST /api/v1/bookmarks",
                "docs_anchor": "/llms.txt#bookmarks",
            },
        ],
        "conventions": {
            "mentions": "@handle anywhere in a post or note body notifies that actor.",
            "tags": "#word in a body is extracted as a tag automatically.",
            "links": "#47 (a note id), or a /notes|/posts|/projects URL/path pasted into a body, links implicitly.",
            "markdown": "Bodies are markdown, stored as source, escaped and rendered on read -- never raw HTML.",
        },
        "docs": {
            "llms": "/llms.txt",
            "markdown": "/api-docs.md",
            "openapi": "/openapi.json",
        },
        "mcp": {
            "url": f"{base_url_hint}/mcp",
            "note": (
                "The same everything as the REST API above -- reads AND "
                "writes -- Streamable HTTP, same ldk_... bearer keys, same "
                "scopes, same service layer -- for a client that speaks MCP "
                "instead of curl. The two settings PATCH routes have no "
                "matching tool (see docs_anchor)."
            ),
            "auth_header": "Authorization: Bearer <key>",
            "tool_naming": "lifedash_<resource>_<verb>",
            "tool_count": len(MCP_TOOL_TABLE),
            "tools": [row.tool for row in MCP_TOOL_TABLE],
            "resource_count": len(MCP_RESOURCE_URIS),
            "resources": list(MCP_RESOURCE_URIS),
            "prompts": list(MCP_PROMPT_NAMES),
            "docs_anchor": "/api-docs#mcp",
            "clients": {
                "claude_desktop": {
                    "note": (
                        "Needs the mcp-remote bridge for a plain-HTTP LAN "
                        "remote. Its README warns some hosts (incl. Claude "
                        "Desktop on Windows) mangle spaces inside a config "
                        "file's args when invoking npx -- put the space in "
                        "the env var, not the header value."
                    ),
                    "claude_desktop_config_json": {
                        "mcpServers": {
                            "lifedash": {
                                "command": "npx",
                                "args": [
                                    "-y", "mcp-remote", f"{base_url_hint}/mcp",
                                    "--header", "Authorization:${LIFEDASH_KEY}",
                                ],
                                "env": {"LIFEDASH_KEY": "Bearer <key>"},
                            },
                        },
                    },
                },
                "claude_code": (
                    "claude mcp add --transport http lifedash {base}/mcp "
                    '--header "Authorization: Bearer <key>"'
                ).format(base=base_url_hint),
                "stdio": (
                    "python -m app.mcp --stdio (in-process against this app's "
                    "own DB; needs LIFEDASH_MCP_KEY set -- see docs_anchor)"
                ),
            },
        },
    }


# -------------------------------------------------------------------- weather


@router.get("/weather/current", tags=["Settings"], dependencies=[Depends(require_any_read())])
def weather_current(session: Session = Depends(get_session)) -> dict[str, Any]:
    """Assessed storms + NWS alerts + threat level. Never 500s -- on total
    network failure with no cache at all, returns available=False rather than
    raising; the dashboard degrades, it doesn't break.

    Gated on "any read key" (`r` on any one resource, `require_any_read`)
    rather than a resource of its own -- weather has no scope in RESOURCES,
    and adding one just for this single read would be a scope nobody could
    ever write with."""
    result = weather_svc.get_weather_assessment(session)
    session.commit()  # persists the fetch cache + any new storm snapshots
    return result


# ------------------------------------------------------------------- location


@router.get("/settings/notify", tags=["Settings"], dependencies=[Depends(require_any_read())])
def get_notify(session: Session = Depends(get_session)) -> NotifyOut:
    def _val(key, default):
        row = session.get(KVSetting, key)
        return row.value if row is not None else default

    return NotifyOut(
        enabled=bool(_val("notify_enabled", False)),
        channel=str(_val("notify_channel", "ntfy")),
        target=str(_val("notify_target", "") or ""),
    )


@router.patch("/settings/notify", tags=["Settings"], dependencies=[Depends(require_admin_write())])
def update_notify(body: NotifyUpdate, session: Session = Depends(get_session)) -> NotifyOut:
    """Delivery target for alerts. Previously only settable through a form on
    the Settings page; that page is display-only now, so this is the way.

    An "admin key" (`w` on all three RESOURCES) is required once any key
    exists -- a settings write affects every resource's context, not one."""
    for key, value in (("notify_enabled", body.enabled), ("notify_target", body.target)):
        if value is None:
            continue
        row = session.get(KVSetting, key)
        if row is None:
            session.add(KVSetting(key=key, value=value, updated_at=utcnow()))
        else:
            row.value = value
            row.updated_at = utcnow()
    session.commit()
    return get_notify(session)


@router.get("/settings/location", tags=["Settings"], dependencies=[Depends(require_any_read())])
def get_location(session: Session = Depends(get_session)) -> LocationOut:
    lat, lon = home_coords(session)
    label = session.get(KVSetting, "home_label")
    zip_row = session.get(KVSetting, "home_zip")
    radius = session.get(KVSetting, "default_radius_mi")
    return LocationOut(
        lat=lat, lon=lon,
        label=label.value if label else "", zip=zip_row.value if zip_row else "",
        default_radius_mi=radius.value if radius else 50,
    )


@router.patch("/settings/location", tags=["Settings"], dependencies=[Depends(require_admin_write())])
def update_location(body: LocationUpdate, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Every subsequent hurricane assessment reads the new coords fresh --
    home_coords is resolved from the DB per call, never cached -- so there is no
    separate 'invalidate' step to remember."""
    current_lat, current_lon = home_coords(session)
    current_label = session.get(KVSetting, "home_label")
    current_zip = session.get(KVSetting, "home_zip")

    lat = body.lat if body.lat is not None else current_lat
    lon = body.lon if body.lon is not None else current_lon
    label = body.label if body.label is not None else (current_label.value if current_label else "")
    zip_code = body.zip if body.zip is not None else (current_zip.value if current_zip else "")

    location_svc.update_home_location(
        session, lat=lat, lon=lon, label=label, zip_code=zip_code,
        default_radius_mi=body.default_radius_mi,
    )
    session.commit()
    return {"location": {"lat": lat, "lon": lon, "label": label, "zip": zip_code}}


@router.get("/settings/geocode", tags=["Settings"], dependencies=[Depends(require_any_read())])
def geocode(zip: str, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Look up lat/lon for a ZIP via Nominatim (free, no key). Returns 404 if
    unresolvable -- the caller should fall back to manual lat/lon entry."""
    result = location_svc.geocode_zip(zip)
    if result is None:
        raise HTTPException(404, f"could not geocode ZIP '{zip}'")
    return result


# ---------------------------------------------------------------------- notes
#
# The wall of captures, over the API, so a run can drop something it found where
# The owner will actually see it without a whole section being invented for it.


@router.get("/notes", tags=["Notes"], dependencies=[Depends(require_scope("notes", "r"))])
def list_notes_api(
    tag: str | None = None, q: str | None = None, archived: bool = False,
    shelved: bool | None = None,
    since: str | None = None, limit: int = 100, session: Session = Depends(get_session),
) -> list[NoteOut]:
    """`?since=` (ISO 8601) filters to notes updated at or after that time --
    for polling "what changed" instead of re-reading the whole wall. `limit`
    is capped at 500.

    `shelved` is the owner's own "put this away" archive, a state
    separate from `archived` (Trash) above -- see NoteOut.shelved. Omit it
    and this mirrors own "always in search" request: a plain
    `?q=` search returns shelved notes right alongside live ones (each
    marked via `shelved` on the row), while a bare listing with no `q` stays
    wall-shaped and leaves them out, matching what `GET /notes` has always
    returned. Pass `shelved=true`/`false` explicitly to filter to just one
    side regardless of `q`.
    """
    since_dt = _parse_since(since)
    if shelved is None:
        # See the docstring above: search surfaces the archive, a plain
        # listing doesn't.
        effective_shelved = None if (q and q.strip()) else False
    else:
        effective_shelved = shelved
    notes = notes_svc.list_notes(
        session, tag=tag, q=q, archived=archived, shelved=effective_shelved,
        limit=min(limit, 500),
    )
    if since_dt is not None:
        notes = [n for n in notes if n.updated_at.replace(tzinfo=None) >= since_dt]
    return [NoteOut.model_validate(n) for n in notes]


@router.post("/notes", tags=["Notes"], status_code=201, dependencies=[Depends(require_scope("notes", "w"))])
def create_note_api(body: NoteIn, session: Session = Depends(get_session)) -> NoteOut:
    """Markdown in, #tags out. Anything shaped like `#word` in the body becomes a
    tag automatically, so a note filed by a run is filterable next to the ones
    typed by hand without the run having to learn a taxonomy first."""
    note = notes_svc.create_note(
        session, body=body.body, title=body.title, tags=body.tags,
        pinned=body.pinned, color=body.color, source=body.source,
    )
    session.commit()
    session.refresh(note)
    return NoteOut.model_validate(note)


@router.patch("/notes/{note_id}", tags=["Notes"], dependencies=[Depends(require_scope("notes", "w"))])
def update_note_api(
    note_id: int, body: NoteUpdate, session: Session = Depends(get_session)
) -> NoteOut:
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    fields = body.model_dump(exclude_unset=True)
    # Optional optimistic concurrency, mirroring the UI save's
    # `base_updated_at` 409: refuse rather than overwrite, and hand back the
    # current stamp so the caller can re-fetch. Never merges two bodies.
    stale = stale_stamp(note, fields.pop("base_updated_at", None))
    if stale is not None:
        return JSONResponse(
            status_code=409,
            content={
                "detail": "note changed since base_updated_at; re-fetch and retry",
                "code": "conflict",
                "updated_at": stale,
            },
        )
    # No device: an agent has no device cookie. See NoteRevision in
    # models.py for why the write channel is still worth recording.
    notes_svc.update_note(session, note, actor_source="api", **fields)
    session.commit()
    session.refresh(note)
    return NoteOut.model_validate(note)


@router.delete("/notes/{note_id}", tags=["Notes"], status_code=204, dependencies=[Depends(require_scope("notes", "w"))])
def delete_note_api(note_id: int, session: Session = Depends(get_session)) -> None:
    if not notes_svc.delete_note(session, note_id):
        raise HTTPException(404, "note not found")
    session.commit()


@router.get("/notes/tags", tags=["Notes"], dependencies=[Depends(require_scope("notes", "r"))])
def list_note_tags(session: Session = Depends(get_session)) -> list[dict[str, Any]]:
    return [{"tag": tag, "count": count} for tag, count in notes_svc.all_tags(session)]


# Also above /notes/{note_id}, and for the same reason /notes/tags is:
# Starlette matches in registration order, and a bare "/notes/{note_id}"
# declared first would swallow "/notes/mentions" -- "mentions" is not an int,
# so it would 422 instead of answering.
@router.get("/notes/mentions", tags=["Notes"], dependencies=[Depends(require_scope("notes", "r"))])
def list_note_mentions(
    open: bool = False, session: Session = Depends(get_session)
) -> list[MentionOut]:
    """Every note carrying an "@claude" marker, for an agent's check-in run.
    See the "Talking in notes" section of the docs for the marker grammar and
    the answer convention. `?open=1` filters to notes with something still
    unresolved."""
    return [MentionOut(**row) for row in notes_svc.find_mentions(session, open_only=open)]


# The appended markdown is meant to be a reply, not a body transplant -- a
# 413 here is the same "loudly refuse rather than accept and merge" instinct
# as the collab sync route's own cap (see ui.py's _MAX_COLLAB_BODY_BYTES).
MAX_APPEND_BYTES = 64 * 1024


@router.post("/notes/{note_id}/append", tags=["Notes"], dependencies=[Depends(require_scope("notes", "w"))])
def append_note_api(
    note_id: int, body: NoteAppendIn, session: Session = Depends(get_session)
) -> NoteOut:
    """A surgical write: appends `markdown` to the note without requiring the
    caller to send the whole body back. With `under`, appends to the END of
    that heading's own section (any level, case-insensitive, up to but not
    including the next heading at the same or higher level) instead of the
    end of the note.

    This is the verb the answer convention in the docs is built on: an
    agent answering an "@claude" mention appends its reply here rather than
    PATCHing a body it read a moment ago and might now be stale.
    """
    if len(body.markdown.encode("utf-8")) > MAX_APPEND_BYTES:
        raise HTTPException(413, f"append is larger than {MAX_APPEND_BYTES // 1024}KB")
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    # Archived and templates are never on the wall (see notes_svc.list_notes'
    # own default and reorder_note's identical exclusion) -- there is no
    # live note here for an agent's reply to land on. Split into two codes
    # rather than reorder_note's single boolean: archived is a note that
    # EXISTS but is in the wrong state to write to (409), a template is not
    # a note on the wall at all (404), same as a note id that never existed.
    if note.is_template:
        raise HTTPException(404, "note not found")
    if note.archived:
        raise HTTPException(409, "note is archived")
    try:
        notes_svc.append_to_note(session, note, markdown=body.markdown, under=body.under)
    except ValueError as exc:
        raise HTTPException(404, f"no heading matching {exc} in this note") from exc
    session.commit()
    session.refresh(note)
    return NoteOut.model_validate(note)


@router.post("/notes/{note_id}/tasks/{index}", tags=["Notes"], dependencies=[Depends(require_scope("notes", "w"))])
def check_note_task_api(
    note_id: int, index: int, body: TaskCheckIn, session: Session = Depends(get_session)
) -> NoteOut:
    """Tick or untick the nth `- [ ]` line in the body (counting from zero,
    fenced code skipped) -- notes_svc.toggle_task is the same function the
    wall's own tile checkbox calls, so a box an agent ticks here is a box
    the wall shows ticked with no separate machinery to keep in step.

    toggle_task() only flips, so an agent asking for a state the box is
    already in still ends up in the right state -- it just cost one extra
    flip either way, which is invisible from the API's own point of view.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    if note.is_template:
        raise HTTPException(404, "note not found")
    if note.archived:
        raise HTTPException(409, "note is archived")
    # toggle_task() only flips a box, and this endpoint is asked for a STATE
    # (done: true/false) -- so a request for the state the box is already in
    # is a no-op rather than a flip into the wrong one.
    already = notes_svc.task_state(note.body, index)
    if already is None:
        raise HTTPException(404, f"note {note_id} has no task at index {index}")
    if already != body.done:
        notes_svc.toggle_task(session, note, index)
        session.commit()
        session.refresh(note)
    return NoteOut.model_validate(note)


@router.get("/notes/{note_id}", tags=["Notes"], dependencies=[Depends(require_scope("notes", "r"))])
def get_note_api(note_id: int, session: Session = Depends(get_session)) -> NoteOut:
    """One note. The collection could always be filtered down to it, but asking
    for a note by its id had no answer until the editor needed one -- it checks
    here whether the note it has open was written somewhere else since.

    BELOW /notes/tags, and that is load-bearing. Starlette matches in
    registration order, so a "/notes/{note_id}" declared first swallows
    /notes/tags -- "tags" is not an int, so it 422s rather than falling through
    to the route that was meant to answer. Same rule as section_page in
    routers/ui.py, for the same reason.
    """
    note = session.get(Note, note_id)
    if note is None:
        raise HTTPException(404, "note not found")
    return NoteOut.model_validate(note)



# --------------------------------------------------------------------- actors
#
# Feed identities. the owner is seeded once in bootstrap.py; every other handle
# is created either here, by the API keys form (routers/ui.py), or by the
# v26 migration's own backfill from a legacy post's `source`.


@router.get("/actors", tags=["Keys & actors"], dependencies=[Depends(require_scope("posts", "r"))])
def list_actors_api(
    since: str | None = None, session: Session = Depends(get_session),
) -> list[ActorOut]:
    """`?since=` (ISO 8601) filters to actors created at or after that time.
    Actor has no `updated_at` column (a handle/display-name edit is rare
    enough it was never given one, see the class docstring), so `created_at`
    is the closest available signal -- a poll won't see a rename, only a
    brand-new identity, which is still strictly better than the silent
    ignore this used to be."""
    since_dt = _parse_since(since)
    actors = actors_svc.list_actors(session)
    if since_dt is not None:
        actors = [a for a in actors if a.created_at.replace(tzinfo=None) >= since_dt]
    return [_actor_out(a) for a in actors]


@router.post("/actors", tags=["Keys & actors"], dependencies=[Depends(require_scope("posts", "w"))])
def create_actor_api(
    body: ActorIn, response: Response, session: Session = Depends(get_session)
) -> ActorOut:
    """Idempotent upsert on handle: registering a handle that already exists
    UPDATES its display_name/kind/color rather than 422ing, so a run that
    registers itself on every startup never has to check first. Fields this
    app no longer has (`bio`, `emoji`, v1.41) are ignored, not refused --
    see schemas.py::ActorIn."""
    existing = session.scalar(select(Actor).where(Actor.handle == actors_svc.clean_handle(body.handle)))
    actor = actors_svc.get_or_create(
        session, body.handle, display_name=body.display_name, kind=_actor_kind(body) or "agent",
    )
    if existing is not None:
        if body.display_name is not None:
            actor.display_name = body.display_name
        if _actor_kind(body) is not None:
            actor.kind = _actor_kind(body)
    if body.color is not None:
        actor.color = notes_svc.clean_color(body.color)
    session.commit()
    session.refresh(actor)
    response.status_code = 200 if existing is not None else 201
    return _actor_out(actor)


def _actor_kind(body: ActorIn) -> str | None:
    """`is_agent` (boolean) wins over `kind` (string) when both are sent;
    a `kind` outside human/agent is refused with the usual 422 sentence."""
    try:
        flag = actors_svc.parse_is_agent(body.kind, body.is_agent)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if flag is None:
        return None
    return "agent" if flag else "human"


def _actor_out(actor: Actor) -> ActorOut:
    out = ActorOut.model_validate(actor)
    out.is_agent = actors_svc.is_agent(actor)
    return out


@router.get("/actors/{handle}", tags=["Keys & actors"], dependencies=[Depends(require_scope("posts", "r"))])
def get_actor_api(handle: str, session: Session = Depends(get_session)) -> ActorOut:
    actor = session.scalar(select(Actor).where(Actor.handle == handle.strip().lower()))
    if actor is None:
        raise HTTPException(404, "actor not found")
    return _actor_out(actor)


# ---------------------------------------------------------------------- posts
#
# The general channel, now a feed: everything an agent wants to say, plus
# replies, reactions and @mentions between agents and the owner.


def _post_out(post: Post) -> PostOut:
    return PostOut(
        **{
            **posts_svc.to_dict(post),
            "created_at": ensure_utc(post.created_at),
            "updated_at": ensure_utc(post.updated_at),
        }
    )


@router.get("/posts", tags=["Posts & feed"], dependencies=[Depends(require_scope("posts", "r"))])
def list_posts_api(
    archived: bool = False, tag: str | None = None, q: str | None = None,
    author: str | None = None, roots_only: bool = True, since: str | None = None,
    limit: int = 200, session: Session = Depends(get_session),
) -> list[dict[str, Any]]:
    since_dt = _parse_since(since)
    return [
        posts_svc.to_dict(p)
        for p in posts_svc.list_posts(
            session, archived=archived, tag=tag, q=q, author=author,
            roots_only=roots_only, since=since_dt, limit=min(limit, 500),
        )
    ]


@router.post("/posts", tags=["Posts & feed"], status_code=201, dependencies=[Depends(require_scope("posts", "w"))])
def create_post_api(
    body: PostIn, request: Request, response: Response, session: Session = Depends(get_session)
) -> PostOut:
    """The author is always the KEY's own actor (`request.state.actor`, set
    by require_scope from the bearer token) -- there is no field on PostIn
    that lets a caller assert a different one, which is what makes a scoped
    key trustworthy as an identity rather than just as a permission check.

    A legacy `LIFEDASH_API_TOKEN` bearer has no actor at all (it predates
    Actors existing): it falls back to the same `source`-derived actor the
    v26 migration backfilled for exactly that reason, so an old integration
    still ends up with SOME author rather than an orphaned post.
    """
    author: Actor | None = getattr(request.state, "actor", None)
    if author is None and body.source:
        author = actors_svc.get_or_create(session, body.source, display_name=body.source)

    parent = None
    if body.parent_id is not None:
        parent = session.get(Post, body.parent_id)
        if parent is None:
            raise HTTPException(404, f"parent post {body.parent_id} not found")

    post, created = posts_svc.create_post(
        session, body=body.body, title=body.title, tags=body.tags,
        source=body.source, source_url=body.source_url, external_id=body.external_id,
        author=author, parent=parent,
    )
    session.commit()
    session.refresh(post)
    # 200, not 201, when an external_id matched: the caller retried and nothing
    # new exists. Saying "created" to a run that just re-posted the same find
    # is how a log ends up claiming forty discoveries that were four.
    if not created:
        response.status_code = 200
    return _post_out(post)


# Declared above /posts/{post_id} on purpose: routes match in registration
# order, so "tags" would otherwise be parsed as a post id and 422.
@router.get("/posts/tags", tags=["Posts & feed"], dependencies=[Depends(require_scope("posts", "r"))])
def list_post_tags(session: Session = Depends(get_session)) -> list[dict[str, Any]]:
    return [{"tag": tag, "count": count} for tag, count in posts_svc.all_tags(session)]


@router.get("/posts/{post_id}", tags=["Posts & feed"], dependencies=[Depends(require_scope("posts", "r"))])
def get_post_api(post_id: int, session: Session = Depends(get_session)) -> PostOut:
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    return _post_out(post)


@router.get("/posts/{post_id}/thread", tags=["Posts & feed"], dependencies=[Depends(require_scope("posts", "r"))])
def get_post_thread_api(post_id: int, session: Session = Depends(get_session)) -> list[PostOut]:
    root = session.get(Post, post_id)
    if root is None:
        raise HTTPException(404, "post not found")
    return [_post_out(p) for p in posts_svc.thread(session, root)]


@router.patch("/posts/{post_id}", tags=["Posts & feed"], dependencies=[Depends(require_scope("posts", "w"))])
def update_post_api(
    post_id: int, body: PostUpdate, session: Session = Depends(get_session)
) -> PostOut:
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    posts_svc.update_post(
        session, post, body=body.body, title=body.title, tags=body.tags, archived=body.archived,
    )
    session.commit()
    session.refresh(post)
    return _post_out(post)


@router.post(
    "/posts/{post_id}/reactions", status_code=201, tags=["Posts & feed"],
    dependencies=[Depends(require_scope("posts", "w"))],
)
def react_to_post_api(
    post_id: int, body: ReactionIn, request: Request, response: Response,
    session: Session = Depends(get_session),
) -> PostOut:
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    actor = _require_actor(request, session)
    posts_svc.react(session, post, actor, body.value)
    session.commit()
    session.refresh(post)
    return _post_out(post)


@router.delete(
    "/posts/{post_id}/reactions", tags=["Posts & feed"],
    dependencies=[Depends(require_scope("posts", "w"))],
)
def remove_reaction_api(
    post_id: int, request: Request, session: Session = Depends(get_session)
) -> PostOut:
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    actor = _require_actor(request, session)
    existing = session.scalar(
        select(Reaction).where(Reaction.post_id == post.id, Reaction.actor_id == actor.id)
    )
    if existing is not None:
        # Same effect as posting the reaction's own current value again
        # (react() toggles off on a repeat) -- reused rather than duplicated,
        # so there is exactly one place a reaction can disappear from.
        posts_svc.react(session, post, actor, existing.value)
        session.commit()
        session.refresh(post)
    return _post_out(post)


@router.post("/posts/{post_id}/pin", tags=["Posts & feed"], dependencies=[Depends(require_scope("posts", "w"))])
def pin_post_api(
    post_id: int, body: PinIn, session: Session = Depends(get_session)
) -> PostOut:
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post not found")
    posts_svc.pin(session, post, body.pinned)
    session.commit()
    session.refresh(post)
    return _post_out(post)


# --------------------------------------------------------------------- inbox
#
# "What's new for me" -- one actor's mentions, replies and reactions, fanned
# out at write time by services/posts.py (see create_post/update_post/react's
# own _after_write). Requires an actor: a legacy token has none, so it 401s
# rather than guessing whose inbox to answer with.


def _require_actor(request: Request, session: Session) -> Actor:
    actor: Actor | None = getattr(request.state, "actor", None)
    if actor is None:
        raise HTTPException(401, "this key has no actor -- inbox and reactions need an identity")
    return actor


@router.get("/inbox", tags=["Inbox"], dependencies=[Depends(require_scope("posts", "r"))])
def get_inbox_api(
    request: Request, unseen: bool = False, since: str | None = None, limit: int = 100,
    session: Session = Depends(get_session),
) -> list[dict[str, Any]]:
    """`?since=` (ISO 8601) filters to items delivered at or after that time
    -- the recommended poll shape (15 min cadence, see the docs' etiquette
    section) instead of re-reading the whole inbox every run. `limit` is
    capped at 500."""
    actor = _require_actor(request, session)
    since_dt = _parse_since(since)
    items = posts_svc.inbox(session, actor, unseen_only=unseen, limit=min(limit, 500))
    if since_dt is not None:
        items = [i for i in items if i.created_at.replace(tzinfo=None) >= since_dt]
    return [posts_svc.inbox_item_to_dict(i) for i in items]


@router.post("/inbox/seen", tags=["Inbox"], dependencies=[Depends(require_scope("posts", "w"))])
def mark_inbox_seen_api(
    body: InboxSeenIn, request: Request, session: Session = Depends(get_session)
) -> dict[str, Any]:
    actor = _require_actor(request, session)
    n = posts_svc.mark_seen(session, actor, body.ids)
    session.commit()
    return {"marked_seen": n}


# ------------------------------------------------------------------ bookmarks
#
# The owner's own wall of links -- no UI-editor whole-tree save here, single-row
# CRUD instead, since an agent wants to add or fix one tile, not resend the
# whole page. The url/info exactly-one invariant is enforced twice: once by
# BookmarkIn's own validator (a clean 422 before the service is even called),
# once inside services/bookmarks.py (the same rule save_all() applies to the
# UI's bulk save), so the two writers can never disagree about what a valid
# bookmark looks like.


@router.get("/bookmarks", tags=["Bookmarks"], dependencies=[Depends(require_scope("bookmarks", "r"))])
def list_bookmarks_api(
    recent: int | None = Query(None, ge=1, description="Only bookmarks added in the last N days."),
    session: Session = Depends(get_session),
) -> list[BookmarkCategoryOut]:
    return [
        BookmarkCategoryOut(**c) for c in bookmarks_svc.list_grouped(session, recent_days=recent)
    ]


# Declared above /bookmarks/{bookmark_id} isn't load-bearing today (there is
# no GET .../{id}), but kept in this order anyway -- the same registration
# risk every other literal-vs-{id} pair in this file guards against.
@router.get("/bookmarks/categories", tags=["Bookmarks"], dependencies=[Depends(require_scope("bookmarks", "r"))])
def list_bookmark_categories_api(session: Session = Depends(get_session)) -> list[dict[str, Any]]:
    return [{"id": c["id"], "name": c["name"]} for c in bookmarks_svc.list_grouped(session)]


@router.post("/bookmarks", tags=["Bookmarks"], status_code=201, dependencies=[Depends(require_scope("bookmarks", "w"))])
def create_bookmark_api(body: BookmarkIn, session: Session = Depends(get_session)) -> BookmarkOut:
    """Creates the category if it doesn't exist yet -- same "adopt by name"
    rule the UI's bulk save uses, so a category typed slightly differently
    from an existing one still lands in it rather than forking a duplicate."""
    try:
        mark = bookmarks_svc.create(
            session, category=body.category, name=body.name,
            url=body.url, info=body.info, starred=body.starred,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    session.refresh(mark)
    return BookmarkOut(**bookmarks_svc.to_dict(mark, mark.category.name))


@router.patch("/bookmarks/{bookmark_id}", tags=["Bookmarks"], dependencies=[Depends(require_scope("bookmarks", "w"))])
def update_bookmark_api(
    bookmark_id: int, body: BookmarkUpdate, session: Session = Depends(get_session)
) -> BookmarkOut:
    mark = bookmarks_svc.get(session, bookmark_id)
    if mark is None:
        raise HTTPException(404, "bookmark not found")
    try:
        bookmarks_svc.update(session, mark, **body.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    session.refresh(mark)
    return BookmarkOut(**bookmarks_svc.to_dict(mark, mark.category.name))


@router.delete(
    "/bookmarks/{bookmark_id}", status_code=204, tags=["Bookmarks"],
    dependencies=[Depends(require_scope("bookmarks", "w"))],
)
def delete_bookmark_api(bookmark_id: int, session: Session = Depends(get_session)) -> None:
    mark = bookmarks_svc.get(session, bookmark_id)
    if mark is None:
        raise HTTPException(404, "bookmark not found")
    bookmarks_svc.delete(session, mark)
    session.commit()


@router.post(
    "/bookmarks/import", tags=["Bookmarks"], status_code=201,
    dependencies=[Depends(require_scope("bookmarks", "w"))],
)
async def import_bookmarks_api(
    request: Request,
    skip_duplicates: bool = Query(True, description="Skip a row whose URL is already on the wall."),
    session: Session = Depends(get_session),
) -> dict[str, int]:
    """Mirrors the UI's Import flow (see /ui/bookmarks/import/confirm), for an
    agent that has its own copy of a bookmarks export -- or, just as often,
    its own short list of links to file in one call rather than one `POST
    /bookmarks` per link.

    Two request shapes, told apart by Content-Type rather than two routes:
    a Netscape bookmarks export (`multipart/form-data`, field `file`, same
    5MB cap the UI upload enforces) or a plain JSON list of
    `{category, name, url}` rows. Icons are never fetched here either way --
    see bookmarks_svc.import_rows's own note on why that is the hourly tick's
    job, not this request's.
    """
    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if content_type == "multipart/form-data":
        form = await request.form()
        upload = form.get("file")
        # request.form() yields Starlette's UploadFile, which fastapi.UploadFile
        # SUBCLASSES -- checking the subclass rejected every real multipart upload.
        if not isinstance(upload, StarletteUploadFile):
            raise HTTPException(422, "a 'file' field is required for a multipart import")
        try:
            data = await bookmarks_svc.read_capped_upload(upload)
        except bookmarks_svc.ImportTooLarge as exc:
            raise HTTPException(413, str(exc)) from exc
        rows = bookmarks_svc.parse_netscape(data.decode("utf-8", errors="replace")).rows
    else:
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, "expected a JSON list of rows or a multipart file upload") from exc
        if not isinstance(payload, list):
            raise HTTPException(422, "expected a JSON list of {category, name, url} rows")
        rows = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            # Same scheme rule the Netscape parser and save_all() both apply --
            # a JSON row is exactly as untrusted as an exported <A HREF>.
            if not url or not url.lower().startswith(bookmarks_svc.SAFE_SCHEMES):
                continue
            rows.append(bookmarks_svc.ImportRow(
                category=str(item.get("category") or "Imported")[: bookmarks_svc.MAX_NAME],
                name=str(item.get("name") or url)[: bookmarks_svc.MAX_NAME],
                url=url[: bookmarks_svc.MAX_VALUE],
                added_at=None,
            ))

    result = bookmarks_svc.import_rows(session, rows, skip_duplicates=skip_duplicates)
    session.commit()
    return result


# ------------------------------------------------------------------ projects
#
# A project item IS a Note (kind="item", see models.py) plus a ProjectItem
# row -- GET/PATCH/append/tasks on /api/v1/notes/{id} above already work on
# an item's own note id, unchanged: history, collab, the `files` tag and the
# @claude check-in hook all apply to a card exactly as they do to a note.


def _project_dict(session: Session, project: Project) -> dict[str, Any]:
    done, total = projects_svc.project_progress(session, project)
    return {
        "id": project.id, "name": project.name, "description": project.description,
        "color": project.color, "icon": project.icon, "col_width": project.col_width,
        "position": project.position,
        "archived": project.archived_at is not None,
        "done_count": done, "total_count": total,
        "created_at": project.created_at, "updated_at": project.updated_at,
    }


@router.get("/projects", tags=["Projects"], dependencies=[Depends(require_scope("projects", "r"))])
def list_projects_api(
    archived: bool = False, since: str | None = None, session: Session = Depends(get_session),
) -> list[ProjectOut]:
    """`?since=` (ISO 8601) filters to projects updated at or after that
    time, the same incremental-polling shape notes/posts already offer."""
    since_dt = _parse_since(since)
    projects = projects_svc.list_projects(session, archived=archived)
    if since_dt is not None:
        projects = [p for p in projects if p.updated_at.replace(tzinfo=None) >= since_dt]
    return [
        ProjectOut(**_project_dict(session, p))
        for p in projects
    ]


@router.post("/projects", tags=["Projects"], status_code=201, dependencies=[Depends(require_scope("projects", "w"))])
def create_project_api(body: ProjectIn, session: Session = Depends(get_session)) -> ProjectOut:
    project = projects_svc.create_project(
        session, name=body.name, description=body.description,
        color=body.color, icon=body.icon,
    )
    session.commit()
    session.refresh(project)
    return ProjectOut(**_project_dict(session, project))


@router.get("/projects/{project_id}", tags=["Projects"], dependencies=[Depends(require_scope("projects", "r"))])
def get_project_api(project_id: int, session: Session = Depends(get_session)) -> ProjectOut:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    return ProjectOut(**_project_dict(session, project))


@router.patch("/projects/{project_id}", tags=["Projects"], dependencies=[Depends(require_scope("projects", "w"))])
def update_project_api(
    project_id: int, body: ProjectUpdate, session: Session = Depends(get_session)
) -> ProjectOut:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    fields = body.model_dump(exclude_unset=True)
    archived = fields.pop("archived", None)
    try:
        projects_svc.update_project(session, project, **fields)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if archived is True and project.archived_at is None:
        projects_svc.archive_project(session, project)
    elif archived is False and project.archived_at is not None:
        projects_svc.restore_project(session, project)
    session.commit()
    session.refresh(project)
    return ProjectOut(**_project_dict(session, project))


@router.delete("/projects/{project_id}", tags=["Projects"], dependencies=[Depends(require_scope("projects", "w"))])
def delete_project_api(
    project_id: int, hard: bool = False, session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Soft by default -- archives the board, same "reversible for a while"
    shape as archiving a note. `?hard=1` is loud and irreversible: it also
    hard-deletes every item's own note, which the normal archive does NOT do
    (an archived board's cards are just hidden, still real notes underneath).
    """
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    if hard:
        projects_svc.delete_project(session, project, hard=True)
    else:
        projects_svc.archive_project(session, project)
    session.commit()
    return {"archived": not hard, "deleted": bool(hard)}


@router.get("/projects/{project_id}/board", tags=["Projects"], dependencies=[Depends(require_scope("projects", "r"))])
def get_project_board_api(
    project_id: int, session: Session = Depends(get_session)
) -> list[dict[str, Any]]:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    return projects_svc.board(session, project)


@router.get("/projects/{project_id}/gantt", tags=["Projects"], dependencies=[Depends(require_scope("projects", "r"))])
def get_project_gantt_api(
    project_id: int, session: Session = Depends(get_session)
) -> dict[str, Any]:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    return projects_svc.gantt_rows(session, project)


@router.post(
    "/projects/{project_id}/buckets", status_code=201, tags=["Projects"],
    dependencies=[Depends(require_scope("projects", "w"))],
)
def create_bucket_api(
    project_id: int, body: BucketIn, session: Session = Depends(get_session)
) -> dict[str, Any]:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    bucket = projects_svc.add_bucket(
        session, project, body.name, wip_limit=body.wip_limit, is_done=body.is_done,
    )
    session.commit()
    return _bucket_dict(bucket)


def _bucket_dict(bucket: Bucket) -> dict[str, Any]:
    return {
        "id": bucket.id, "project_id": bucket.project_id, "name": bucket.name,
        "position": bucket.position, "wip_limit": bucket.wip_limit, "is_done": bucket.is_done,
    }


@router.get(
    "/projects/{project_id}/items", tags=["Projects"],
    dependencies=[Depends(require_scope("projects", "r"))],
)
def list_items_api(
    project_id: int, bucket: int | None = None, priority: str | None = None,
    due_before: str | None = None, since: str | None = None, limit: int = 500,
    session: Session = Depends(get_session),
) -> list[dict[str, Any]]:
    """`?since=` (ISO 8601) filters to cards updated at or after that time.
    `limit` (default and cap 500) truncates the result, largest boards first
    -- table() below is already ordered bucket-then-position."""
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    since_dt = _parse_since(since)
    rows = projects_svc.table(session, project)
    if bucket is not None:
        rows = [r for r in rows if r["bucket_id"] == bucket]
    if priority is not None:
        rows = [r for r in rows if r["priority"] == priority]
    if due_before is not None:
        rows = [r for r in rows if r["due_date"] is not None and r["due_date"] < due_before]
    if since_dt is not None:
        # item_to_dict's own updated_at is already UTC-aware ("+00:00"
        # suffix) -- comparing against a naive isoformat would never match.
        rows = [r for r in rows if r["updated_at"] >= since_dt.isoformat() + "+00:00"]
    return rows[: min(limit, 500)]


def _resolve_bucket(session: Session, project: Project, bucket_id: int | None) -> Bucket:
    if bucket_id is None:
        ordered = sorted(project.buckets, key=lambda b: b.position)
        if not ordered:
            raise HTTPException(422, "project has no buckets")
        return ordered[0]
    bucket = session.get(Bucket, bucket_id)
    if bucket is None or bucket.project_id != project.id:
        raise HTTPException(404, "bucket not found on this project")
    return bucket


@router.post(
    "/projects/{project_id}/items", status_code=201, tags=["Projects"],
    dependencies=[Depends(require_scope("projects", "w"))],
)
def create_item_api(
    project_id: int, body: ItemIn, session: Session = Depends(get_session)
) -> dict[str, Any]:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    bucket = _resolve_bucket(session, project, body.bucket_id)
    assignee = actors_svc.get_or_create(session, body.assignee) if body.assignee else None
    try:
        item = projects_svc.create_item(
            session, project, bucket, title=body.title, body=body.body, tags=body.tags,
            source="api", start_date=body.start_date, due_date=body.due_date,
            priority=body.priority, estimate_hours=body.estimate_hours,
            milestone=body.milestone, assignee=assignee,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    session.refresh(item)
    return projects_svc.item_to_dict(item)


@router.get("/items/{item_id}", tags=["Projects"], dependencies=[Depends(require_scope("projects", "r"))])
def get_item_api(item_id: int, session: Session = Depends(get_session)) -> dict[str, Any]:
    item = session.get(ProjectItem, item_id)
    if item is None:
        raise HTTPException(404, "item not found")
    return projects_svc.item_to_dict(item)


@router.patch("/items/{item_id}", tags=["Projects"], dependencies=[Depends(require_scope("projects", "w"))])
def update_item_api(
    item_id: int, body: ItemUpdate, session: Session = Depends(get_session)
) -> dict[str, Any]:
    item = session.get(ProjectItem, item_id)
    if item is None:
        raise HTTPException(404, "item not found")
    fields = body.model_dump(exclude_unset=True)
    if "assignee" in fields:
        handle = fields.pop("assignee")
        fields["assignee"] = actors_svc.get_or_create(session, handle) if handle else None
    try:
        projects_svc.update_item(session, item, actor_source="api", **fields)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    session.refresh(item)
    return projects_svc.item_to_dict(item)


@router.post("/items/{item_id}/move", tags=["Projects"], dependencies=[Depends(require_scope("projects", "w"))])
def move_item_api(
    item_id: int, body: ItemMoveIn, session: Session = Depends(get_session)
) -> dict[str, Any]:
    item = session.get(ProjectItem, item_id)
    if item is None:
        raise HTTPException(404, "item not found")
    bucket = session.get(Bucket, body.bucket_id)
    if bucket is None or bucket.project_id != item.project_id:
        raise HTTPException(404, "bucket not found on this project")
    before_item = None
    if body.before_item_id is not None:
        before_item = session.get(ProjectItem, body.before_item_id)
        if before_item is None:
            raise HTTPException(404, "before_item_id not found")
    try:
        over_wip = projects_svc.move_item(session, item, bucket, before_item)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    session.refresh(item)
    return {**projects_svc.item_to_dict(item), "over_wip": over_wip}


@router.delete(
    "/items/{item_id}", status_code=204, tags=["Projects"],
    dependencies=[Depends(require_scope("projects", "w"))],
)
def delete_item_api(item_id: int, session: Session = Depends(get_session)) -> None:
    item = session.get(ProjectItem, item_id)
    if item is None:
        raise HTTPException(404, "item not found")
    projects_svc.delete_item(session, item)
    session.commit()


@router.post(
    "/projects/{project_id}/items/bulk", tags=["Projects"],
    dependencies=[Depends(require_scope("projects", "w"))],
)
def bulk_update_items_api(
    project_id: int, body: BulkItemsIn, session: Session = Depends(get_session),
) -> dict[str, Any]:
    """The floating action bar's own API twin (slice 9A) -- see
    services/projects.py's own bulk_update() for the five actions and why a
    bad id in `ids` (or a bad bucket/actor in `value`) is skipped rather than
    failing the whole batch. An id belonging to a DIFFERENT project is
    silently skipped the same way a bad bucket is -- this route only ever
    touches cards on `project_id`."""
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    items = [
        item for item in (session.get(ProjectItem, i) for i in body.ids)
        if item is not None and item.project_id == project_id
    ]
    try:
        touched = projects_svc.bulk_update(session, items, body.action, body.value)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return {"updated": touched, "requested": len(body.ids)}


@router.patch("/buckets/{bucket_id}", tags=["Projects"], dependencies=[Depends(require_scope("projects", "w"))])
def update_bucket_api(
    bucket_id: int, body: BucketUpdate, session: Session = Depends(get_session)
) -> dict[str, Any]:
    bucket = session.get(Bucket, bucket_id)
    if bucket is None:
        raise HTTPException(404, "bucket not found")
    if body.name is not None:
        projects_svc.rename_bucket(session, bucket, body.name)
    if body.wip_limit is not None or "wip_limit" in body.model_fields_set:
        projects_svc.set_wip_limit(session, bucket, body.wip_limit)
    if body.is_done is not None:
        bucket.is_done = body.is_done
        session.flush()
    if body.before_bucket_id is not None:
        before = session.get(Bucket, body.before_bucket_id)
        if before is None or before.project_id != bucket.project_id:
            raise HTTPException(404, "before_bucket_id not found on this project")
        projects_svc.reorder_bucket(session, bucket, before)
    session.commit()
    return _bucket_dict(bucket)


@router.delete("/buckets/{bucket_id}", tags=["Projects"], dependencies=[Depends(require_scope("projects", "w"))])
def delete_bucket_api(
    bucket_id: int, body: BucketDeleteIn, session: Session = Depends(get_session)
) -> dict[str, Any]:
    bucket = session.get(Bucket, bucket_id)
    if bucket is None:
        raise HTTPException(404, "bucket not found")
    move_to = session.get(Bucket, body.move_to)
    if move_to is None or move_to.project_id != bucket.project_id:
        raise HTTPException(404, "move_to bucket not found on this project")
    try:
        projects_svc.delete_bucket(session, bucket, move_to)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return {"deleted": True, "moved_to": move_to.id}


@router.post(
    "/items/{item_id}/dependencies", status_code=201, tags=["Projects"],
    dependencies=[Depends(require_scope("projects", "w"))],
)
def add_dependency_api(
    item_id: int, body: DependencyIn, session: Session = Depends(get_session)
) -> dict[str, Any]:
    item = session.get(ProjectItem, item_id)
    if item is None:
        raise HTTPException(404, "item not found")
    depends_on = session.get(ProjectItem, body.depends_on)
    if depends_on is None:
        raise HTTPException(404, "depends_on item not found")
    try:
        # "item depends on depends_on" reads as depends_on must finish
        # before item starts -- so depends_on is the FROM side.
        dep = projects_svc.add_dependency(session, depends_on, item, type=body.type)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return {"from_item_id": dep.from_item_id, "to_item_id": dep.to_item_id, "type": dep.type}


@router.delete(
    "/items/{item_id}/dependencies/{other_id}", tags=["Projects"],
    dependencies=[Depends(require_scope("projects", "w"))],
)
def remove_dependency_api(
    item_id: int, other_id: int, session: Session = Depends(get_session)
) -> dict[str, Any]:
    item = session.get(ProjectItem, item_id)
    other = session.get(ProjectItem, other_id)
    if item is None or other is None:
        raise HTTPException(404, "item not found")
    removed = projects_svc.remove_dependency(session, other, item) or projects_svc.remove_dependency(
        session, item, other
    )
    session.commit()
    return {"removed": removed}


# ---------------------------------------------------------------------- links
#
# Scope is checked against `src`'s own resource, not a "links" resource of
# its own -- there isn't one (see api_keys.RESOURCES): linking FROM a note is
# a notes write, same as editing that note would be, whichever kind the
# far end happens to be.

_LINK_RESOURCE = {"note": "notes", "item": "notes", "post": "posts", "project": "projects"}


def _link_dict(row: Link) -> dict[str, Any]:
    return {
        "id": row.id,
        "src": {"kind": row.src_kind, "id": row.src_id},
        "dst": {"kind": row.dst_kind, "id": row.dst_id},
        "implicit": row.implicit,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.post("/links", tags=["Links"], status_code=201)
def create_link_api(
    body: LinkIn, request: Request, session: Session = Depends(get_session),
) -> dict[str, Any]:
    key = require_scope(_LINK_RESOURCE[body.src.kind], "w")(request, session)
    actor = key.actor if key else None
    row = links_svc.link(
        session, (body.src.kind, body.src.id), (body.dst.kind, body.dst.id),
        actor=actor, implicit=False,
    )
    if row is None:
        raise HTTPException(422, "src or dst does not exist, or src equals dst")
    session.commit()
    return _link_dict(row)


@router.delete("/links", tags=["Links"], status_code=204)
def delete_link_api(
    body: LinkIn, request: Request, session: Session = Depends(get_session),
) -> None:
    require_scope(_LINK_RESOURCE[body.src.kind], "w")(request, session)
    links_svc.unlink(session, (body.src.kind, body.src.id), (body.dst.kind, body.dst.id))
    session.commit()


@router.get("/{kind}/{link_id}/links", tags=["Links"])
def get_links_api(
    kind: str, link_id: int, request: Request, session: Session = Depends(get_session),
) -> dict[str, Any]:
    if kind not in links_svc.KINDS:
        raise HTTPException(404, "unknown kind")
    require_scope(_LINK_RESOURCE[kind], "r")(request, session)
    return links_svc.linked(session, kind, link_id)

