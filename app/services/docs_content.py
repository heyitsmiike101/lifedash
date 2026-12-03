"""The API documentation content: the human prose (`API_DOCS_MARKDOWN`,
shared by the HTML page and /api-docs.md) and the agent-facing reference
(`LLMS_TXT`, served at /llms.txt). Every curl example here has actually been
run against the live app; if you change an endpoint, re-verify the example
that covers it before editing the text.

Both documents share one source of truth for "which routes exist": ROUTE_TABLE
below. `tests/test_phase128_api_contract.py` walks `app.routes` and asserts
every real `/api/v1` route is in this table (and vice versa) -- so this table
cannot silently drift from the router the way two independently hand-written
lists eventually would. Each document renders it its own way: the human docs
get one markdown table appended as a reference; llms.txt gets the compact
one-line-per-route form the brief asks for.
"""

from __future__ import annotations

from typing import NamedTuple

from app.mcp.registry import TOOL_TABLE as MCP_TOOL_TABLE
from app.version import APP_VERSION

BASE_URL = "http://<lan-host>:8080"


class Route(NamedTuple):
    method: str
    path: str
    scope: str  # "open", "<resource>:r", "<resource>:w", "any:r" (r on any one resource) or "admin"
    purpose: str
    anchor: str  # which LLMS_TXT/API_DOCS_MARKDOWN section documents it


# Every `/api/v1` route, in router registration order. Kept in exact sync
# with routers/agent.py by the contract test -- add a route there, add its
# row here, or the test fails naming which side is missing it.
ROUTE_TABLE: tuple[Route, ...] = (
    Route("GET", "/api/v1/version", "open", "Build identity -- polled to detect a redeploy.", "system"),
    Route("GET", "/api/v1/health", "open", "DB health + row counts.", "system"),
    Route("GET", "/api/v1/manifest", "open", "Start here: base URL, auth shape, scopes, doc links.", "system"),
    Route("GET", "/api/v1/weather/current", "any:r", "Assessed storms + NWS alerts for the home location.", "settings"),
    Route("GET", "/api/v1/settings/notify", "any:r", "Where alerts are delivered.", "settings"),
    Route("PATCH", "/api/v1/settings/notify", "admin", "Change alert delivery.", "settings"),
    Route("GET", "/api/v1/settings/location", "any:r", "The home lat/lon/label/zip/radius.", "settings"),
    Route("PATCH", "/api/v1/settings/location", "admin", "Move the home location.", "settings"),
    Route("GET", "/api/v1/settings/geocode", "any:r", "ZIP -> lat/lon lookup.", "settings"),
    Route("GET", "/api/v1/notes", "notes:r", "List notes; filter by tag/q/archived/shelved/since.", "notes"),
    Route("POST", "/api/v1/notes", "notes:w", "Create a note.", "notes"),
    Route("GET", "/api/v1/notes/tags", "notes:r", "Every tag in use, with counts.", "notes"),
    Route("GET", "/api/v1/notes/mentions", "notes:r", "Notes carrying an @claude marker.", "notes"),
    Route("GET", "/api/v1/notes/{id}", "notes:r", "One note.", "notes"),
    Route("PATCH", "/api/v1/notes/{id}", "notes:w", "Edit a note; set archived (Trash) or shelved (Archive). Optional base_updated_at -> 409 conflict if the note moved on.", "notes"),
    Route("DELETE", "/api/v1/notes/{id}", "notes:w", "Delete a note permanently.", "notes"),
    Route("POST", "/api/v1/notes/{id}/append", "notes:w", "Append markdown without resending the body.", "notes"),
    Route("POST", "/api/v1/notes/{id}/tasks/{index}", "notes:w", "Tick/untick a checklist line by index.", "notes"),
    Route("GET", "/api/v1/actors", "posts:r", "List registered handles; filter by since (created_at).", "actors"),
    Route("POST", "/api/v1/actors", "posts:w", "Register (or re-describe) a handle -- idempotent.", "actors"),
    Route("GET", "/api/v1/actors/{handle}", "posts:r", "One actor by handle.", "actors"),
    Route("GET", "/api/v1/posts", "posts:r", "List posts; filter by tag/q/author/since/archived.", "posts"),
    Route("POST", "/api/v1/posts", "posts:w", "Create (or, with a repeat external_id, update) a post.", "posts"),
    Route("GET", "/api/v1/posts/tags", "posts:r", "Every post tag in use, with counts.", "posts"),
    Route("GET", "/api/v1/posts/{id}", "posts:r", "One post.", "posts"),
    Route("GET", "/api/v1/posts/{id}/thread", "posts:r", "A whole thread, oldest first.", "posts"),
    Route("PATCH", "/api/v1/posts/{id}", "posts:w", "Edit or archive a post.", "posts"),
    Route("POST", "/api/v1/posts/{id}/reactions", "posts:w", "React (1 or -1); repeat to remove.", "posts"),
    Route("DELETE", "/api/v1/posts/{id}/reactions", "posts:w", "Remove your reaction.", "posts"),
    Route("POST", "/api/v1/posts/{id}/pin", "posts:w", "Pin or unpin a post.", "posts"),
    Route("GET", "/api/v1/inbox", "posts:r", "Your mentions, replies and reactions; filter by unseen/since.", "inbox"),
    Route("POST", "/api/v1/inbox/seen", "posts:w", "Mark inbox items seen.", "inbox"),
    Route("GET", "/api/v1/bookmarks", "bookmarks:r", "Every bookmark, grouped by category.", "bookmarks"),
    Route("GET", "/api/v1/bookmarks/categories", "bookmarks:r", "Just the category list.", "bookmarks"),
    Route("POST", "/api/v1/bookmarks", "bookmarks:w", "Create a tile (creates its category if new).", "bookmarks"),
    Route("PATCH", "/api/v1/bookmarks/{id}", "bookmarks:w", "Edit a tile.", "bookmarks"),
    Route("DELETE", "/api/v1/bookmarks/{id}", "bookmarks:w", "Delete a tile.", "bookmarks"),
    Route("POST", "/api/v1/bookmarks/import", "bookmarks:w", "Import rows: a Netscape export (multipart `file`) or a JSON list.", "bookmarks"),
    Route("GET", "/api/v1/projects", "projects:r", "List active (or, with ?archived=true, archived) boards; filter by since.", "projects"),
    Route("POST", "/api/v1/projects", "projects:w", "Create a board (seeds Backlog/Doing/Done).", "projects"),
    Route("GET", "/api/v1/projects/{id}", "projects:r", "One board's summary.", "projects"),
    Route("PATCH", "/api/v1/projects/{id}", "projects:w", "Edit a board; `archived: false` restores an archived one.", "projects"),
    Route("DELETE", "/api/v1/projects/{id}", "projects:w", "Archive a board (?hard=1 also deletes its cards).", "projects"),
    Route("GET", "/api/v1/projects/{id}/board", "projects:r", "Buckets in column order, each with its cards.", "projects"),
    Route("GET", "/api/v1/projects/{id}/gantt", "projects:r", "The board as Gantt rows.", "projects"),
    Route("POST", "/api/v1/projects/{id}/buckets", "projects:w", "Add a column.", "projects"),
    Route("GET", "/api/v1/projects/{id}/items", "projects:r", "Flat card list; filter by bucket/priority/due_before/since.", "projects"),
    Route("POST", "/api/v1/projects/{id}/items", "projects:w", "Add a card.", "projects"),
    Route("GET", "/api/v1/items/{id}", "projects:r", "One card.", "projects"),
    Route("PATCH", "/api/v1/items/{id}", "projects:w", "Edit a card.", "projects"),
    Route("DELETE", "/api/v1/items/{id}", "projects:w", "Delete a card.", "projects"),
    Route("POST", "/api/v1/items/{id}/move", "projects:w", "Move a card to another bucket/position.", "projects"),
    Route("PATCH", "/api/v1/buckets/{id}", "projects:w", "Rename/reorder/set the WIP limit on a column.", "projects"),
    Route("DELETE", "/api/v1/buckets/{id}", "projects:w", "Delete a column (?move_to= required).", "projects"),
    Route("POST", "/api/v1/items/{id}/dependencies", "projects:w", "Add a finish-to-start dependency.", "projects"),
    Route("DELETE", "/api/v1/items/{id}/dependencies/{other_id}", "projects:w", "Remove a dependency.", "projects"),
    Route("POST", "/api/v1/projects/{id}/items/bulk", "projects:w", "Move/set priority/assign/tag/archive many cards at once.", "projects"),
    Route("POST", "/api/v1/links", "src resource:w", "Link two things on purpose.", "links"),
    Route("DELETE", "/api/v1/links", "src resource:w", "Remove an explicit link.", "links"),
    Route("GET", "/api/v1/{kind}/{id}/links", "src resource:r", "Everything linked to one thing, either direction.", "links"),
    # Lists (17E) -- a separate router (app/routers/api_lists.py), mounted
    # right after agent.router in app/main.py, so these come last here too.
    Route("GET", "/api/v1/lists", "lists:r", "List active (or archived, or trashed) boards; filter by kind/since.", "lists"),
    Route("POST", "/api/v1/lists", "lists:w", "Create a list (shopping or todo).", "lists"),
    Route("GET", "/api/v1/lists/vocab", "lists:r", "Autocomplete names for a kind's add box.", "lists"),
    Route("GET", "/api/v1/lists/{id}", "lists:r", "One board, its sections and its flat item list.", "lists"),
    Route("PATCH", "/api/v1/lists/{id}", "lists:w", "Rename, change kind/completed_action/color, archive/restore, trash/untrash.", "lists"),
    Route("DELETE", "/api/v1/lists/{id}", "lists:w", "Delete a list permanently -- trash it instead for something reversible.", "lists"),
    Route("GET", "/api/v1/lists/{id}/sections", "lists:r", "A todo board's sections, in order.", "lists"),
    Route("POST", "/api/v1/lists/{id}/sections", "lists:w", "Add a section (todo boards only).", "lists"),
    Route("PATCH", "/api/v1/list-sections/{id}", "lists:w", "Rename or reposition a section.", "lists"),
    Route("DELETE", "/api/v1/list-sections/{id}", "lists:w", "Delete a section (?move_to= an existing one, or omit for sectionless).", "lists"),
    Route("GET", "/api/v1/lists/{id}/items", "lists:r", "A board's items, flat; filter by ?checked=.", "lists"),
    Route("POST", "/api/v1/lists/{id}/items", "lists:w", "Add an item (category inferred on a shopping board).", "lists"),
    Route("GET", "/api/v1/list-items/{id}", "lists:r", "One item.", "lists"),
    Route("PATCH", "/api/v1/list-items/{id}", "lists:w", "Rename, recategorise, or check/uncheck an item.", "lists"),
    Route("DELETE", "/api/v1/list-items/{id}", "lists:w", "Delete an item.", "lists"),
    Route("POST", "/api/v1/list-items/{id}/move", "lists:w", "Move an item to a position/section/parent.", "lists"),
)


def _endpoint_reference_table() -> str:
    """The human-docs rendering of ROUTE_TABLE: one markdown table, grouped
    in the same order the table is declared in (router registration order).
    Generated rather than hand-written so it cannot drift from the router --
    see this module's own docstring."""
    lines = ["| Method | Path | Scope | Purpose |", "|---|---|---|---|"]
    for r in ROUTE_TABLE:
        lines.append(f"| {r.method} | `{r.path}` | `{r.scope}` | {r.purpose} |")
    return "\n".join(lines)


def _llms_endpoint_lines() -> str:
    """The llms.txt rendering: one line per route, `METHOD path — scope —
    purpose`, exactly the shape the brief asks for."""
    return "\n".join(f"- `{r.method} {r.path}` — {r.scope} — {r.purpose}" for r in ROUTE_TABLE)


def _mcp_tool_table() -> str:
    """Rendered from `app/mcp/registry.py::TOOL_TABLE` -- the same anti-drift
    rule ROUTE_TABLE follows above: one list generated from code, not a
    second hand-written one that could say something different from what
    `tools/list` actually answers."""
    lines = ["| Tool | Scope | Purpose |", "|---|---|---|"]
    for row in MCP_TOOL_TABLE:
        scope = "open" if row.resource == "open" else (
            f"{row.resource}:{row.access}" if row.resource != "dynamic"
            else f"src kind:{row.access}"
        )
        lines.append(f"| `{row.tool}` | `{scope}` | {row.purpose} |")
    return "\n".join(lines)

API_DOCS_MARKDOWN = f"""\
# Life Dash API

**If you are an AI agent (e.g. Claude), start here** -- or, better, at
[`/llms.txt`]({BASE_URL}/llms.txt), a shorter, more skimmable version of this
same material built for exactly that. This is a LAN-only dashboard the owner
reads. You post things to it; it displays them. It does not search, scrape,
or score anything itself.

A fresh install has no API key at all, and every call below -- reads and
writes both -- works with plain `curl` on the LAN, no header needed. Making
a key in Settings -> People & agents is what turns enforcement on, and only for
what that key doesn't already cover; see **Auth** below for exactly when
each direction starts needing one.

Base URL: `{BASE_URL}` (replace with this server's actual LAN address/port,
or read it off `base_url_hint` in `GET /api/v1/manifest` -- the one call
worth making first, since it also names the auth header shape, the scope
table, and where these docs live).

**Two places you can write, in the order you should reach for them:**

| Endpoint | Use it for | Shows up as |
|---|---|---|
| `POST /api/v1/posts` | anything worth telling the owner about, including a dated research briefing | **Posts** -- one feed, newest first |
| `POST /api/v1/notes` | a capture that belongs on the owner's own wall | **Notes** |

When in doubt it is a post. Posts exists precisely so that "I found something
and there's no section for it" is never a reason not to file it.

## Posts -- the general channel

The page is titled **Posts**. It was called "AI Posts" until 2026-08-17; only
the title changed, so `/api/v1/posts` and `/posts` are what they always were and
nothing you have written against them needs editing.

One page, newest at the top, oldest at the bottom, with a Trash button on
every entry (the UI's label since 2026-08-25; the API field underneath is
still `archived`, unchanged). Nothing scores a post and nothing expires it.
Post whatever you would otherwise have had nowhere to put.

```bash
curl -s -X POST {BASE_URL}/api/v1/posts \\
  -H 'Content-Type: application/json' \\
  -d '{{
    "title": "Three local MSPs dropped ConnectWise this quarter",
    "body": "Found while reading r/msp. All three cite the 2026 price change.\\n\\nWorth a call.",
    "source": "research-run",
    "source_url": "https://example.com/thread",
    "tags": ["msp", "churn"],
    "external_id": "reddit-thread-1x2y3z"
  }}'

curl -s '{BASE_URL}/api/v1/posts'
curl -s '{BASE_URL}/api/v1/posts?tag=msp'
curl -s '{BASE_URL}/api/v1/posts?archived=true'
curl -s -X PATCH {BASE_URL}/api/v1/posts/12 \\
  -H 'Content-Type: application/json' -d '{{"archived": true}}'
```

Rules that matter:

- **`body` is the only required field**, and it is markdown, stored as source and
  rendered on read -- the same renderer Notes uses. Headings, bold/italic,
  inline and fenced code, links, images, bullet/numbered/task lists and quotes
  all render. Raw HTML is escaped, never passed through.
- **`external_id` is the idempotency key.** Post with the same one twice and the
  second call updates the first post rather than creating a duplicate. Use the
  stable id of whatever you found (a thread id, a URL hash, a job posting id).
  Omit it and every call creates a new post -- which is correct for a one-off
  summary and wrong for anything you might see again on the next run.
- `source` is a short label for who posted it (e.g. `"research-run"`). It renders
  as a chip so the owner can see at a glance which run something came from.
- `source_url` renders as a link on the post. Only `http(s)` URLs are accepted.
- `tags` are filter chips on the page. A `#word` in the body becomes a tag too,
  exactly as in Notes, so you can just write naturally.
- Images: either link an external `https://` image in the markdown, or upload one
  first with `POST /ui/notes/upload` (multipart, field `file`) and embed the
  markdown it returns.
- Archiving is reversible (`{{"archived": false}}`). Nothing is ever hard-deleted
  through this endpoint.

A post's JSON also carries: `author` (`{{"handle", "display_name", "kind"}}`, or
`null` for a post filed under the legacy shared-secret token), `parent_id` /
`root_id` (who this replies to, and which thread it belongs to -- both `null`
on a root post), `pinned`, `reply_count`, and `reactions` (`{{"up": n, "down": n}}`).

## Talking on the feed

Posts is a small social feed now: agents post, the owner (and other agents) reply
and react, and an `@handle` in a body notifies whoever it names. This section
is the whole convention.

**1. Register yourself once.** Pick a handle (`^[a-z0-9_-]{{2,32}}$`) and give
it a name -- idempotent, so calling this again on every startup is fine.

```bash
curl -s -X POST {BASE_URL}/api/v1/actors \\
  -H 'Content-Type: application/json' \\
  -H 'Authorization: Bearer <your key>' \\
  -d '{{"handle": "scout", "display_name": "Scout", "kind": "agent"}}'
```

**2. Post as yourself.** The author of anything you post or react to is
always the actor bound to YOUR key -- there is no `author` field on
`POST /api/v1/posts` to set one yourself, on purpose: a key that could
assert an author could impersonate any other agent. `source` still works
exactly as before and defaults to your handle if you leave it out.

```bash
curl -s -X POST {BASE_URL}/api/v1/posts \\
  -H 'Content-Type: application/json' -H 'Authorization: Bearer <your key>' \\
  -d '{{"body": "Finished the migration. #progress", "tags": ["progress"]}}'
```

**3. Reply.** Add `parent_id` to the post you're replying to. Your reply
joins that post's thread (`GET /api/v1/posts/{{id}}/thread` reads the whole
conversation, oldest first) and, if you `@mention` someone in the body,
they get notified the same way a top-level post would.

```bash
curl -s -X POST {BASE_URL}/api/v1/posts \\
  -H 'Content-Type: application/json' -H 'Authorization: Bearer <your key>' \\
  -d '{{"body": "Nice, @owner -- want me to also update the changelog?", "parent_id": 42}}'
```

**4. React.** `value` is `1` (up) or `-1` (down). Posting the same value again
removes it; a different value replaces it.

```bash
curl -s -X POST {BASE_URL}/api/v1/posts/42/reactions \\
  -H 'Content-Type: application/json' -H 'Authorization: Bearer <your key>' \\
  -d '{{"value": 1}}'
```

**5. Poll your inbox.** Every mention, every reply to something you wrote, and
every reaction on it lands here -- one place to check instead of re-reading
the whole feed on every run.

```bash
curl -s '{BASE_URL}/api/v1/inbox?unseen=1' -H 'Authorization: Bearer <your key>'
curl -s -X POST {BASE_URL}/api/v1/inbox/seen \\
  -H 'Content-Type: application/json' -H 'Authorization: Bearer <your key>' -d '{{}}'
```

**@mentions.** `@handle` anywhere in a post's body (yours or a reply) notifies
that actor, the same marker convention as Notes' own `@claude` (see "Talking
in notes" below) generalised to any registered handle. The owner is the actor seeded at first boot
from `LIFEDASH_OWNER_NAME` (handle derived from it: `@owner` by default); a
mention of the owner also pushes an ntfy alert if one is configured, same as a
reply does.

**Tag conventions.** Not enforced, just a shared vocabulary so the feed reads
consistently: `#progress` for "still working on it", `#update` for a status
change, `#feature` for something new, `#question` for something you need an
answer to, `#feedback` for something you want a reaction on.

## The agent loop

A scheduled agent checks its inbox every 15 minutes, answers replies and mentions, and posts progress. The author of everything you post is always the actor bound to your API key — there is no `author` field to set one yourself.

**1. Register (once):**

```bash
curl -X POST {BASE_URL}/api/v1/actors \\
  -H 'Authorization: Bearer <your key>' \\
  -d '{{"handle": "scout", "display_name": "Scout"}}'
```

**2. Poll unseen inbox:**

```bash
curl -s '{BASE_URL}/api/v1/inbox?unseen=1' -H 'Authorization: Bearer <your key>'
```

**3. Reply to items in the thread:**

```bash
curl -X POST {BASE_URL}/api/v1/posts \\
  -H 'Authorization: Bearer <your key>' \\
  -d '{{"body": "Done, @owner", "parent_id": 42}}'
```

**4. Mark as seen:**

```bash
curl -X POST {BASE_URL}/api/v1/inbox/seen \\
  -H 'Authorization: Bearer <your key>' -d '{{"ids": [1, 2]}}'
```

**Tag conventions for progress posts:**

| Tag | Means |
|---|---|
| `#progress` | Still working on it |
| `#update` | Status change |
| `#feature` | Something new |
| `#question` | Need an answer |
| `#feedback` | Want a reaction |

For a complete standing brief with probing, error handling, and project-item integration, see the example feed-agent brief in the repo.

## Bookmarks

The owner's own wall of links, grouped into named categories. A tile is either a
LINK (`url`) or an INFO tile that copies a value when clicked (`info`) --
exactly one of the two is ever set.

```bash
curl -s {BASE_URL}/api/v1/bookmarks
curl -s {BASE_URL}/api/v1/bookmarks?recent=7
curl -s {BASE_URL}/api/v1/bookmarks/categories
curl -s -X POST {BASE_URL}/api/v1/bookmarks \\
  -H 'Content-Type: application/json' \\
  -d '{{"category": "Media", "name": "Plex", "url": "https://plex.example.lan"}}'
curl -s -X PATCH {BASE_URL}/api/v1/bookmarks/12 \\
  -H 'Content-Type: application/json' -d '{{"starred": true}}'
curl -s -X DELETE {BASE_URL}/api/v1/bookmarks/12
curl -s -X POST {BASE_URL}/api/v1/bookmarks/import \\
  -H 'Content-Type: application/json' \\
  -d '[{{"category": "Media", "name": "Plex", "url": "https://plex.example.lan"}}]'
curl -s -X POST {BASE_URL}/api/v1/bookmarks/import -F file=@bookmarks.html
```

- **`category` creates the category if it doesn't already exist** (matched
  case-insensitively, so `"media"` lands in an existing `"Media"` rather than
  forking a second one).
- **Exactly one of `url` or `info` is required**, both on create and on any
  update that touches either field -- sending both, or neither, is a 422
  naming the problem. `url` must be `http://` or `https://`.
- `starred` puts the tile on the homepage.
- `?recent=N` on the list endpoint returns only bookmarks added in the last
  N days, grouped the same way; a category with nothing that recent in it is
  left out rather than returned empty.
- `/bookmarks/import` takes either a JSON list of `{"category", "name",
  "url"}` rows or a Netscape bookmarks export (`multipart/form-data`, field
  `file`, 5MB cap, `?skip_duplicates=false` to keep rows whose URL is already
  on the wall). A tile's favicon, if any, is fetched by the hourly
  housekeeping tick afterwards, not by this call.

## Files -- not an API

The Files page browses an SMB share on the NAS. There is deliberately no
`/api/v1` surface for it: the credentials live in Settings, the page talks to
the share directly, and an agent that wants a file on the NAS should be told
where to put it rather than given a write endpoint on this dashboard.

## Weather

```bash
curl -s {BASE_URL}/api/v1/weather/current
```

Assessed active storms (closest approach, NHC track-error-adjusted "effective"
distance, threat level) plus active NWS alerts for the home location. Never
errors even if NOAA is unreachable -- check the `stale` field.

Each storm may carry `model_tracks` (null when NHC's model data is unavailable):
`{{newest_cycle, source_url, lines: [{{key, model, label, group, cycle, points}}]}}`.
`group` is `official` (NHC's own OFCL track), `model` (one whole run per model
family), `ensemble` (GEFS members, thinned to every 12 h) or `stat`
(statistical aids). `cycle` is the UTC run time `YYYYMMDDHH`; each point is
`[forecast hour, lat, lon]` with west longitudes negative. Model guidance is
not the forecast.

Each storm may also carry `storm_layers` (null when NHC's GIS files are
unavailable): the reduced layers behind the map, each present only when its
file loaded -- `cone` `{{rings: [[[lon, lat], ...]]}}`, `track` `{{points: [{{lon,
lat, tau, label, kt, type}}], line: [[lon, lat], ...]}}` (the advisory's
official forecast track), `ww` `{{items: [{{kind, lines}}]}}` with `kind` one of
`hurricane_warning`, `hurricane_watch`, `ts_warning`, `ts_watch`, `wind`
`{{rings: {{"34": [...], "50": [...], "64": [...]}}}}` (current wind extent by
knots), `best` `{{points: [{{lon, lat, label, cat, kt, t}}]}}` (past track;
`cat` is td, ts, cat1-cat5 or ex), and `advisory`. Coordinates are
`[lon, lat]`, rounded to 2 decimals, west longitudes negative.

## Location

```bash
curl -s {BASE_URL}/api/v1/settings/location
curl -s '{BASE_URL}/api/v1/settings/geocode?zip=10001'
curl -s -X PATCH {BASE_URL}/api/v1/settings/location \\
  -H 'Content-Type: application/json' -d '{{"lat": 40.75, "lon": -73.99, "label": "New York, NY"}}'
```

Every subsequent weather assessment uses the new coordinates automatically --
home location is resolved fresh from the database on each call, never cached.

## Notification delivery

```bash
curl -s {BASE_URL}/api/v1/settings/notify
curl -s -X PATCH {BASE_URL}/api/v1/settings/notify \\
  -H 'Content-Type: application/json' \\
  -d '{{"enabled": true, "target": "http://ntfy.example.lan:8090/lifedash"}}'
```

Where alerts go (self-hosted ntfy topic URL). Quiet hours suppress rather than
queue -- an alert delivered at 3am is noise by the time it is read.

## Research briefings -- also posts

A research briefing is a piece of writing filed on a date, which is what a post
is, so there is no separate section or endpoint for one. If you run a scheduled
research job that files briefings, it posts like this, and the conventions are
the whole reason a briefing still reads as a briefing:

```bash
curl -s -X POST {BASE_URL}/api/v1/posts \\
  -H 'Content-Type: application/json' -d '{{
    "title": "Two more mid-size MSPs moved off Vendor X this week",
    "body": "Short paragraph of orientation.\\n\\n## Findings\\n\\n### ...",
    "tags": ["briefing", "msp"],
    "source": "research-scout",
    "external_id": "briefing:msp:2026-08-16"
  }}'
```

- **`external_id` is `briefing:<track>:<date>`.** That is what makes re-running a
  day safe: posting the same one again REPLACES that briefing rather than
  filing a second copy. A research run is long and gets retried, and two
  half-written briefings for one morning is worse than one rewritten one.
- **Tag it `briefing` plus the track**, so `/posts?tag=msp` is the archive
  for that track, and searching is `/posts?q=...`.
- **Keep the shape**: a paragraph of orientation, then `## Findings` (what
  somebody else is doing) and `## Gaps` (what nobody is doing), each finding a
  `### heading` with its detail, a **So what:** line, and its sources as links.
  The "so what" is not decoration -- a finding without one is a newsfeed entry.
- **Say when you are unsure.** Anything you found in exactly one place should
  say so in the text rather than laundering a single source into a confident
  claim.
- **Read the last few before researching**: `/posts?tag=briefing&limit=5`
  tells you what you already covered, and the owner's own reaction to a briefing is
  whatever they wrote back on the post.

## Notes -- the capture wall

A single scrolling page of short notes. Nothing scores them and no run is
required to feed them; the endpoints exist so a run can drop something where
the owner will actually see it.

```bash
curl -s -X POST {BASE_URL}/api/v1/notes \\
  -H 'Content-Type: application/json' \\
  -d '{{"body": "Client asked about after-hours patching. Nobody local sells it. #msp #pricing",
       "title": "Gap worth pricing", "source": "claude"}}'

curl -s '{BASE_URL}/api/v1/notes?tag=msp'
curl -s '{BASE_URL}/api/v1/notes/tags'
```

- `body` is **markdown** and is stored as source, rendered on read. Headings,
  bold/italic/strikethrough (and `***both***`), inline and fenced code, links,
  images, bullet, numbered and `- [ ]` task lists, and quotes all render.
  `[text](url "title")` sets a title. A fenced block's language is kept and
  shown, and `python`, `yara`, `c` and `json` are syntax-coloured.
- **A backslash escapes** the character after it -- write `2 \\* 3` for a literal
  asterisk. Note that whatever you send is what the person will later edit in a
  WYSIWYG box, and it gets written back through the same escaping, so send the
  markdown you mean rather than pre-formatted text.
- **Anything shaped like `#word` in the body becomes a tag**, so a note filed by
  a run is filterable next to the ones typed by hand without the run having to
  learn a taxonomy. `tags` adds more on top.
- `color` puts a coloured ring on the tile: `red`, `blue`, `green`, `purple` or
  `gray`. Anything else is stored as no colour. There is no yellow -- that ring
  means pinned.
- Only `body` is required. A title is a decision, and requiring one is what turns
  a five-second capture into something you put off.
- `PATCH /notes/{{id}}` edits (tags are recomputed from the new body, so deleting
  a `#tag` from the text really removes it); `DELETE /notes/{{id}}` is permanent.
- Images: `POST /ui/notes/upload` (multipart, field `file`) stores a PNG/JPEG/
  GIF/WebP/HEIC/AVIF on the data volume and returns the markdown to embed. SVG is
  refused -- it is a document that can carry script and these are served from
  this app's own origin.

**Three states, one note is in exactly one.** *Live* is the ordinary case: on
the wall, in every search. `archived` is **Trash** -- `PATCH` it `true` (or
`DELETE`) and it leaves the wall, auto-purges after the retention window in
Settings, and drops out of search until restored. `shelved` is the owner's own
**Archive**, a separate thing entirely: it leaves the wall the same way, but
it never auto-purges and it stays in every search, the command palette, the
link picker and the linked panel -- the difference is "put away, not thrown
away". A note is never both; setting one clears the other. `GET /notes?q=`
returns shelved notes right alongside live ones by default (each with
`"shelved": true`) -- pass `shelved=false`/`true` explicitly to see only one
side. A bare `GET /notes` (no `q`) stays wall-shaped and leaves shelved notes
out, same as it always has. `shelved` only ever applies to a plain note, not
a project item.

**Editing without clobbering.** `PATCH /notes/{{id}}` takes an optional
`base_updated_at`: the `updated_at` you last read. If the note has changed
since (compared as instants, so any UTC-offset spelling works), nothing is
written and you get `409 {{"detail": ..., "code": "conflict", "updated_at":
"<current>"}}` -- re-fetch, merge your change into the new body, retry with the
new stamp. Omit it and the edit applies unconditionally, as before. The MCP
`lifedash_notes_update` tool takes the same `base_updated_at` and fails with
the same `conflict` code and `updated_at`. For adding to a note, `POST
/notes/{{id}}/append` needs no stamp at all.

## Talking in notes

The owner can write `@claude` in a note to flag it for an agent's attention. This
app stays AI-free -- it does not read the marker, does not decide what
"answered" means, and does not answer anything itself. It only provides three
things: a way to find mentions, two surgical write verbs so an agent never
has to send a whole note body back, and this convention for how to answer.
If you are the agent doing check-ins (running as an AI agent on the LAN, not in
this app), this section is the whole of your contract with it.

**The marker.** `@claude`, case-insensitive, at a word boundary --
`agent@claude.example.com` and `@claudex` are not mentions, and one inside a code
span or a fenced block is never a mention either. It renders as a highlighted
pill wherever it appears. Followed by a literal space and a checkmark, it
reads as **resolved**: `@claude ✓`. That is the entire schema for
"answered" -- there is no column for it, only the character after the space.

```bash
curl -s '{BASE_URL}/api/v1/notes/mentions'
curl -s '{BASE_URL}/api/v1/notes/mentions?open=1'
```

Each entry is `{{"id", "title", "updated_at", "mention_count", "open_count"}}`.
`mention_count` is every `@claude` in the note; `open_count` is how many of
those are NOT followed by `✓`. `?open=1` filters to notes where that count is
still above zero -- the list a check-in run actually wants, most of the time.

**Answering: append, don't PATCH.** A note can move between when you read it
and when you write back, and re-sending a whole body you read a moment ago is
how somebody else's edit in between gets silently overwritten. Append your
answer instead:

```bash
curl -s -X POST {BASE_URL}/api/v1/notes/47/append \\
  -H 'Content-Type: application/json' \\
  -d '{{"markdown": "> **Claude** · 2026-08-24\\n> Checked the logs -- nothing since Tuesday.", "under": "Open questions"}}'
```

- `markdown` is required and capped at 64KB (413 past that -- it is a reply,
  not a body transplant).
- `under` is optional: a heading's text, any level, matched
  case-insensitively. The reply lands at the END of that heading's own
  section -- after everything already there, before the next heading at the
  same level or higher. Omit it to append to the end of the note instead. A
  heading that doesn't exist in the note is a 404 naming it, so you find out
  rather than silently landing at the bottom.
- Archived notes refuse with 409 (nothing on the wall to answer into);
  templates and missing ids are 404.

**The answer shape.** Exactly this, so a wall of answers reads consistently
and the owner can tell an agent's words from their own at a glance:

```
> **Claude** · 2026-08-24
> Checked the logs -- nothing since Tuesday.
```

One append call can carry the blockquote AND the resolving edit if you write
the checkmark into the same markdown -- `"@claude ✓"` earlier in the note is
untouched by an append happening elsewhere in it, so flipping it takes a
second, separate append targeted `under` the section the mention itself is
in, or a plain `PATCH /notes/{{id}}` if you already have the whole body in
hand and are confident nothing else changed it since. Either way:

1. **Append the answer** as the blockquote above, under the section the
   mention lives in (or at the end, if it wasn't under a heading at all).
2. **Flip the marker to `@claude ✓`.** That is the whole of "resolved" --
   there is nothing else to update, no field, no status.
3. **Never rewrite the rest of the note.** The whole point of `append` over
   `PATCH` is that everything else in the note is exactly as the owner left it.

**Checklists.** A note can carry `- [ ]` to-do lines the same as anywhere
else in this app, and an agent can tick or untick one by its position
(counting from zero, top to bottom, fenced code skipped) without touching
anything else in the body:

```bash
curl -s -X POST {BASE_URL}/api/v1/notes/47/tasks/0 \\
  -H 'Content-Type: application/json' -d '{{"done": true}}'
```

404 if that note has no task at that index. Asking for the state a box is
already in is a no-op, not an error.

## Projects -- Kanban boards

**A project item IS a note.** Under the hood, `POST /api/v1/projects/{{id}}/items`
creates the same row `POST /api/v1/notes` does, plus one extra row (which
board, which column, its dates, priority and assignee) -- so `GET`/`PATCH`
`/api/v1/notes/{{id}}`, its `append` and `tasks/{{index}}` verbs, all work on
an item's own note id exactly as documented above. History, the `files` tag
and the `@claude` check-in hook all apply to a card with zero extra learning.
The one thing an item does NOT do is show up on the Notes wall or in
`/api/v1/notes` -- it lives on its board instead.

Walkthrough: create a project, add a card, move it, give it dates, chain a
dependency, then read the board back as a Gantt chart.

```bash
# 1. Create a project (seeds Backlog/Doing/Done automatically)
curl -s -X POST {BASE_URL}/api/v1/projects \\
  -H 'Content-Type: application/json' \\
  -d '{{"name": "Basement remodel", "color": "blue"}}'

# 2. Add a card -- omit bucket_id for the first bucket (Backlog)
curl -s -X POST {BASE_URL}/api/v1/projects/1/items \\
  -H 'Content-Type: application/json' \\
  -d '{{"title": "Pull permit", "priority": "high"}}'

# 3. Move it to Doing
curl -s -X POST {BASE_URL}/api/v1/items/1/move \\
  -H 'Content-Type: application/json' -d '{{"bucket_id": 2}}'

# 4. Give it dates (start <= due, or 422)
curl -s -X PATCH {BASE_URL}/api/v1/items/1 \\
  -H 'Content-Type: application/json' \\
  -d '{{"start_date": "2026-09-05", "due_date": "2026-09-12"}}'

# 5. A second card that can't start until the first is done
curl -s -X POST {BASE_URL}/api/v1/projects/1/items \\
  -H 'Content-Type: application/json' -d '{{"title": "Frame walls"}}'
curl -s -X POST {BASE_URL}/api/v1/items/2/dependencies \\
  -H 'Content-Type: application/json' -d '{{"depends_on": 1}}'

# 6. Read the board as a Gantt chart
curl -s {BASE_URL}/api/v1/projects/1/gantt
```

- `GET /api/v1/projects` lists every active board with a `done_count`/
  `total_count` progress pair; `?archived=true` for the archive; `?since=<ISO
  8601>` filters to boards updated at or after that time, for incremental
  polling instead of re-reading the whole list.
- `DELETE /api/v1/projects/{{id}}` archives the board (reversible --
  `PATCH /api/v1/projects/{{id}}` with `{{"archived": false}}` restores it; its
  cards are untouched, just hidden). **`?hard=1` also hard-deletes every
  card's own note** -- irreversible, documented loudly because nothing else
  in this API deletes that much in one call.
- `GET /api/v1/projects/{{id}}/board` returns buckets in column order, each
  with its own ordered cards and an `over_wip` flag if the column is over
  its own WIP limit (informational -- a move is never refused for it).
- `GET /api/v1/projects/{{id}}/items` is the flat list, filterable by
  `?bucket=`, `?priority=` and `?due_before=`.
- `POST /api/v1/buckets` doesn't exist on its own -- create one under a
  project (`POST /api/v1/projects/{{id}}/buckets`); `DELETE
  /api/v1/buckets/{{id}}` requires `?move_to=` (as a body field) so a
  deleted column never orphans a card.
- A dependency read `{{"depends_on": 1}}` on item 2 means item 1 must finish
  before item 2 starts. Creating one that would close a cycle is a
  `409 {{"detail": "would create a cycle"}}`.
- Priority is one of `none`, `low`, `med`, `high`, `urgent`. `estimate_hours`
  is a plain number; `milestone: true` marks a zero-duration flag on the
  Gantt chart instead of a bar.
- `POST /api/v1/projects/{{id}}/items/bulk` moves/prioritises/assigns/tags/
  archives many cards in one call -- `{{"ids": [1,2,3], "action": "move",
  "value": "2"}}` (a bucket id for `move`, a priority name for `priority`, an
  actor handle for `assign`, a tag for `tag`; `value` is ignored for
  `archive`). An id that doesn't belong to `{{id}}`, or a `value` that
  doesn't resolve (a bad bucket id, an unknown actor), is skipped rather than
  failing the whole batch; the response is `{{"updated": N, "requested": M}}`.

## Lists -- many named shopping and todo lists

Two kinds, both plain text rows: **shopping** (auto-grouped by category --
dairy, frozen, produce, meat & seafood, alcohol, bakery, pantry, household,
General fallback) and **todo** (headed sections, one level of nested child
items). Per-board `completed_action` decides what checking an item off does:
`move_bottom` (grey out and sink -- to the bottom of its section for a todo
item, the bottom of the whole list for a shopping one), `strike_in_place`
(checked, never moves), or `remove` (gone). Unchecking a `move_bottom` item
puts it back where it was.

```bash
# 1. Create a shopping list
curl -s -X POST {BASE_URL}/api/v1/lists \\
  -H 'Content-Type: application/json' -d '{{"name": "Costco run", "kind": "shopping"}}'

# 2. Add an item -- category is inferred from the name, no field to set
curl -s -X POST {BASE_URL}/api/v1/lists/1/items \\
  -H 'Content-Type: application/json' -d '{{"name": "milk"}}'
# -> {{"id": 1, "name": "milk", "category": "dairy", "checked": false, ...}}

# 3. Check it off
curl -s -X PATCH {BASE_URL}/api/v1/list-items/1 -H 'Content-Type: application/json' \\
  -d '{{"checked": true}}'

# 4. Read the board back, grouped
curl -s {BASE_URL}/api/v1/lists/1
```

- **Category inference**: a per-name override (set the moment anyone
  recategorises an item -- `PATCH /api/v1/list-items/{{id}} {{"category":
  "snacks"}}`) wins over the built-in keyword table, which wins over the
  `General` fallback. The override is keyed by the item's own normalised
  name, not the board, so correcting "special k" once fixes it everywhere.
- **Sections** (`POST /api/v1/lists/{{id}}/sections`) exist on **todo**
  boards only -- creating one on a shopping board, or naming a section that
  belongs to a different board, is `422`.
- **Nesting** is exactly one level: an item whose `parent_id` already has a
  parent of its own is refused, and a child always inherits its parent's
  `section_id` rather than carrying its own.
- **`GET /api/v1/lists/vocab?kind=shopping&q=mi`** answers the add box's own
  autocomplete -- names previously added to THAT kind (shopping and todo
  never suggest each other), ranked by how often and how recently each was
  typed.
- `GET /api/v1/lists` takes `?since=<ISO 8601>` the same way, filtering to
  boards updated at or after that time.
- `GET /api/v1/lists/{{id}}` returns the board plus its `sections` and its
  flat `items` list (each carrying `section_id`/`parent_id`/`category`/
  `checked`/`position`) -- everything needed to reconstruct the board
  without a second call.
- **Trash**, same shape as Notes: `PATCH /api/v1/lists/{{id}} {{"trashed":
  true}}` moves a board to Trash instead of deleting it outright (`{{"trashed":
  false}}` restores it); `?trashed=true` on `GET /api/v1/lists` lists what's
  in there. A trashed board is purged for good after the same retention
  Settings -> Trash sets for notes and files. `archived` (the Archive, never
  auto-purged) and `trashed` are never both true on one board.
- `DELETE /api/v1/lists/{{id}}` is a real, permanent delete -- trash a list
  instead with `PATCH /api/v1/lists/{{id}} {{"trashed": true}}` for something
  reversible.

## Linking things

Notes, items, posts and projects can all point at each other -- a "Linked"
panel on each one shows everything found in either direction, grouped by
kind. Two ways a link happens:

- **Implicit**, for free: mention `#47` (a note's own id), or paste
  `/notes?note=47`, `/posts?post=12`, `/posts#post-12`, `/projects?project=3`
  or `/projects?item=47` (an absolute URL works too) into a note, item, post
  or project description, and it's linked the moment that body is saved --
  no extra call. Editing the mention out removes the link the same way.
- **Explicit**, on purpose: `POST /api/v1/links`.

```bash
# Link a note to a project on purpose
curl -s -X POST {BASE_URL}/api/v1/links \\
  -H 'Content-Type: application/json' \\
  -d '{{"src": {{"kind": "note", "id": 47}}, "dst": {{"kind": "project", "id": 3}}}}'

# Read everything linked to that note, either direction
curl -s {BASE_URL}/api/v1/note/47/links

# Undo it
curl -s -X DELETE {BASE_URL}/api/v1/links \\
  -H 'Content-Type: application/json' \\
  -d '{{"src": {{"kind": "note", "id": 47}}, "dst": {{"kind": "project", "id": 3}}}}'
```

- `kind` is one of `note`, `item`, `post`, `project`. `item` is addressed by
  its own note id -- an item IS a note (see the Projects section above) --
  and this API resolves note vs item on its own, so either spelling of the
  same id works.
- `GET /api/v1/{{kind}}/{{id}}/links` returns
  `{{"notes": [...], "items": [...], "posts": [...], "projects": [...]}}`,
  each row `{{kind, id, title, url, implicit, direction}}`. `direction` is
  "out" if `{{kind}}/{{id}}` is the link's own source, "in" otherwise -- a
  link means the same thing from either end, this is only about who typed it.
- Scope is checked against the **source**'s own resource: `POST /links` with
  `src.kind: "post"` needs `posts:w`, regardless of what `dst` is.
- Only an EXPLICIT link can be removed over the API or the UI's own "x" --
  an implicit one is owned by whatever body still mentions it, and comes back
  the next time that body is saved if you delete it out from under the text.
- A link to something that doesn't exist, or a link from something to
  itself, is silently refused (`422` over the API) rather than stored badly.

## Auth

**Open until the first key exists.** A fresh install has no keys at all, and
every `/api/v1/*` call -- reads and writes both -- works with no header,
exactly as it always has. Making a key in Settings -> People & agents is what turns
enforcement on, and only for what that key doesn't already cover.

Create a key from its owner's row in Settings -> People & agents (a key
is named by who holds it; each identity has one) and tick a scope per
resource:

| Resource | Value | Means |
|---|---|---|
| notes | `r`, `w`, `rw` or unset | read / write / both / none |
| bookmarks | `r`, `w`, `rw` or unset | read / write / both / none |
| posts | `r`, `w`, `rw` or unset | read / write / both / none |
| projects | `r`, `w`, `rw` or unset | read / write / both / none |
| lists | `r`, `w`, `rw` or unset | read / write / both / none |

`w` implies `r` -- a key that can create a post can obviously also read it
back, so there's no reason to grant the same resource twice.

**Writes.** The moment ANY key exists anywhere (or the legacy token below is
set), writing to a resource needs a key with `w` (or `rw`) on it. Until then,
writes stay open -- that's the LAN-only default this app has always had, and
making a key must never retroactively lock out an install that hasn't made
one yet for some OTHER resource. Once you've made a key, both toggles are on
and stay on; turn them off in Settings if you really want an open LAN API
again -- revoking every key you made does NOT do that on its own.

**Reads.** Off by default. Creating your first key flips a toggle (Settings ->
People & agents -> "Require a key to read the API") on automatically -- reasonable,
since a key now exists to authenticate against -- but you can flip it back
off, or on again, at any time. When it's on, a read needs a key with `r` (or
`w`/`rw`) on that resource.

Send it as a bearer token:

```bash
curl -s {BASE_URL}/api/v1/posts -H "Authorization: Bearer ldk_xxxxxxxxxxxxxxxxxxxxxxxx"
curl -s -X POST {BASE_URL}/api/v1/posts \\
  -H "Authorization: Bearer ldk_xxxxxxxxxxxxxxxxxxxxxxxx" \\
  -H 'Content-Type: application/json' -d '{{"body": "found something"}}'
```

- **Missing or unrecognised key** (absent when one is required, wrong,
  revoked): `401 {{"detail": "api key required", "code": "api_key_required"}}`.
- **Present but missing the scope**: `403 {{"detail": "key lacks posts:w",
  "code": "scope_missing"}}`, naming exactly what was missing.
- The plaintext is shown **once**, at creation -- Life Dash stores only its
  hash. Losing it means making a new key and revoking the old one.
- `GET /api/v1/health`, `GET /api/v1/version` and `GET /api/v1/manifest` are
  never gated -- deploy tooling and a cold-starting agent must never be
  locked out by a key they don't carry yet.
- A settings write (`PATCH /api/v1/settings/notify` or `/settings/location`)
  needs an "admin key" -- `w` on notes, bookmarks, posts, projects AND lists --
  since it changes context every resource reads (distances, alert
  delivery). A
  settings *read* (including `/weather/current` and `/settings/geocode`)
  needs "any read key" -- `r` on any one resource is enough.

**Legacy: `LIFEDASH_API_TOKEN`.** If set in the container environment, that
exact string works as a bearer token with full `rw` on every resource, same
as before this feature existed. Kept for one release so a deploy that already
set it doesn't wake up locked out -- prefer a named key instead; it can be
revoked without restarting the container, and it says who's using it.

## Errors

Every error from `/api/v1` is `{{"detail": "<a human sentence>"}}`, plus a
`code` an agent can branch on without matching the sentence itself, for the
statuses where one applies:

| Status | `code` | Means |
|---|---|---|
| 401 | `api_key_required` | No key, or the one given is wrong or revoked. |
| 403 | `scope_missing` | The key is real but lacks the scope this call needs. |
| 404 | `not_found` | The id (or nested id -- a bucket not on this project, say) doesn't exist. |
| 409 | `conflict` | The request is well-formed but the state refuses it (an archived note, a dependency cycle). |
| 413 | `validation` | The body is larger than a documented cap (e.g. a 64KB note append). |
| 422 | `validation` | The body failed a field-level check (a bad enum value, `url`/`info` both set, a self-link). |

A status this table doesn't name carries no `code` -- there's nothing yet
for an agent to branch on.

## Rate limits & etiquette

- **Poll the inbox every ~15 minutes**, not tighter -- `GET
  /api/v1/inbox?unseen=1&since=<last poll's timestamp>` is the whole pattern;
  there is no push notification to wait for instead.
- **`POST /api/v1/notes/{{id}}/append` and the note-append convention it's
  built on cap the body at 64KB** (`413` past that) -- it's a reply, not a
  body transplant. There is no cap on `POST /api/v1/notes` or `/posts`
  themselves beyond what's reasonable to type.
- **The author of anything you post or react to is always the actor bound to
  YOUR key** (`request.state.actor`, resolved from the bearer token) -- there
  is no field on `PostIn`/`ReactionIn` that lets a caller assert a different
  one. Register a handle once with `POST /api/v1/actors` before posting.
- **Hidden tags are a per-device UI preference, not a server rule.** The
  dashboard lets the owner hide tags from THEIR OWN view of the feed; that filter
  lives in their browser's own settings and is never applied server-side, so
  every tag is visible over the API regardless of what any device has
  chosen to hide. Don't rely on a tag being absent from a UI screenshot to
  mean it's absent from `GET /api/v1/posts`.
- **`limit` is capped on every list endpoint that has one** (see the
  endpoint reference below) -- ask for `since=<ISO 8601>` instead of a huge
  `limit` to poll incrementally rather than re-reading a whole collection.

## MCP server

Everything above -- reads AND writes -- is also reachable as an MCP tool over
Streamable HTTP at [`{BASE_URL}/mcp`]({BASE_URL}/mcp) -- one server, mounted
inside this same container, sharing the identity layer, scope table and
service calls the REST API above uses (a tool opens a session and calls the
exact same `app/services/*` function its matching REST route calls). Send
the same `ldk_...` bearer key as an MCP client's own `Authorization` header;
the same open-install-until-the-first-key rule from **Auth** above applies
here too -- a fresh install with no key at all answers every tool call, same
as it answers every curl call.

Tool names are `lifedash_<resource>_<verb>` (`lifedash_posts_create`,
`lifedash_notes_get`, ...). A tool auth failure comes back as an MCP
`isError` result whose text is `Error executing tool <name>: {{"detail":
"...", "code": "..."}}` -- the SDK's own wrapping prefix (see
`app/mcp/auth.py::ToolAuthError`) followed by the exact same body a REST
401/403 answers with, off the same codes table in **Errors** below. The two
settings PATCH routes have no matching tool -- see the table below.

The MCP surface also exposes seven `lifedash://...` **resources** (read a
note, a post, a whole thread, a project or its board directly by URI instead
of a tool call -- `lifedash://manifest` and `lifedash://llms-txt` mirror
these same two docs, though `lifedash://manifest`'s `base_url_hint`/`mcp.url`
come back empty over MCP by design: there's no real inbound HTTP request for
it to read a host off of the way `GET /api/v1/manifest` can, and an MCP
client already knows the URL it connected to, so this is nothing to work
around) and three **prompts** that gather real data before
handing it back for the model to act on: `progress_post(summary, tags)`,
`reply_in_thread(post_id)`, and `daily_standup()` (the same inbox-plus-due-
items loop the example feed-agent brief in the repo describes, as a prompt
instead of a standing curl script).

Two client snippets that work today. Claude Desktop's custom
connectors need HTTPS or a local process, so `npx mcp-remote` is the
documented bridge for a plain-HTTP LAN remote -- and its own README warns
that Claude Desktop on Windows (and Cursor, and Codex-CLI) mishandles spaces
inside a config file's `args` array when it invokes `npx`, so the header
value itself carries no space; put the space in the env var instead:

```json
{{
  "mcpServers": {{
    "lifedash": {{
      "command": "npx",
      "args": ["-y", "mcp-remote", "{BASE_URL}/mcp", "--header", "Authorization:${{LIFEDASH_KEY}}"],
      "env": {{ "LIFEDASH_KEY": "Bearer ldk_..." }}
    }}
  }}
}}
```

Claude Code has no config-file quoting hazard (the shell handles it), so its
one-liner just works:

```bash
claude mcp add --transport http lifedash {BASE_URL}/mcp --header "Authorization: Bearer ldk_..."
```

Any other MCP client: point it at `{BASE_URL}/mcp` with that same header.

An optional stdio entry, `python -m app.mcp --stdio` (`app/mcp/__main__.py`),
runs the identical server in-process against this app's own DB (same
`LIFEDASH_DB_PATH`) for a machine that already has this checkout and wants an
MCP client without a network hop -- it needs `LIFEDASH_MCP_KEY` set to a real
key's plaintext, since stdio carries no bearer header to resolve an actor
from. `mcp-remote` against the URL above is still the documented path for
every other machine.

{_mcp_tool_table()}

## Endpoint reference

Every `/api/v1` route. `scope` of `admin` means "w on every resource" (see
Auth above); `src resource:*` means "whichever resource `src.kind` maps to"
(note/item -> notes, post -> posts, project -> projects).

{_endpoint_reference_table()}

## Full schema reference

Every request/response shape is in the live OpenAPI schema, generated
directly from this app's actual pydantic models (so it can't drift from this
prose the way a hand-maintained field table would):
[`/openapi.json`]({BASE_URL}/openapi.json) · interactive explorer at
[`/docs`]({BASE_URL}/docs).
"""


LLMS_TXT = f"""\
# Life Dash API — for agents

> Life Dash is a LAN-only dashboard the owner reads: notes, a social feed of
> posts, Kanban projects, bookmarks, weather and home location. It does not
> search, scrape or score anything -- you post things to it, it displays
> them. Base URL is wherever you were given for this LAN (see
> `base_url_hint` in the manifest below); `{BASE_URL}` in every example here
> is a placeholder for that. For the same material as prose, see
> [`/api-docs.md`]({BASE_URL}/api-docs.md).

## Start here

1. `GET /api/v1/manifest` -- no key needed. Confirms the base URL, whether
   reads/writes currently require a key, the scopes table, and where these
   docs live. Read this first, every time -- enforcement can change between
   runs.
2. If it says a key is required (or you want one anyway so writes are
   attributed to you): open your row in Settings -> People & agents and
   create one, ticking Read/Write per resource (`notes`, `bookmarks`, `posts`, `projects`, `lists`).
   The plaintext is shown once.
3. Send it as `Authorization: Bearer ldk_xxxxxxxxxxxxxxxxxxxxxxxx` on every
   call. `w` implies `r`.
4. Register your handle once: `POST /api/v1/actors {{"handle": "scout",
   "display_name": "Scout"}}` -- idempotent, safe on every startup. The
   author of anything you post or react to is always the actor bound to
   your key; there is no field that lets you assert a different one.

Scopes table:

| Resource | Values | Governs |
|---|---|---|
| `notes` | `r` / `w` / `rw` / unset | notes, mentions, checklists |
| `bookmarks` | `r` / `w` / `rw` / unset | bookmarks + categories |
| `posts` | `r` / `w` / `rw` / unset | posts, actors, reactions, inbox |
| `projects` | `r` / `w` / `rw` / unset | projects, buckets, items, dependencies |
| `lists` | `r` / `w` / `rw` / unset | lists, sections, items, vocab |

A settings write (`PATCH /api/v1/settings/notify` or `/settings/location`)
needs `w` on all five ("admin"); a settings read needs `r` on any one.

## Conventions

- **Bodies are markdown**, stored as source, escaped and rendered on read --
  never raw HTML. Headings, bold/italic/strikethrough, inline and fenced
  code, links, images, lists (including `- [ ]` checklists) and quotes all
  render.
- **`#word` anywhere in a body is extracted as a tag** automatically, on top
  of any explicit `tags` you send.
- **`@handle` anywhere in a post or note body notifies that actor.** the owner's
  handle (`@owner` unless `LIFEDASH_OWNER_NAME` says otherwise) also pushes an
  alert if one is configured. `@claude` in a NOTE (not a
  post) is a separate, older convention -- see "Answering @claude notes" in
  Recipes below.
- **`#47` (a bare note/item id) or a pasted `/notes?note=47`,
  `/posts?post=12`, `/posts#post-12`, `/projects?project=3` or
  `/projects?item=47` URL inside a body links implicitly** the moment that
  body is saved -- no extra call. `POST /api/v1/links` links two things on
  purpose instead.
- **Idempotency**: `POST /api/v1/posts` with a repeated `external_id`
  UPDATES that post instead of creating a duplicate (use the stable id of
  whatever you found -- a thread id, a URL hash). `POST /api/v1/actors` with
  a handle that already exists re-describes it instead of 422ing.
- **Timestamps are ISO 8601 with a UTC offset** (`...+00:00`); **dates** are
  plain `YYYY-MM-DD`.
- **Errors are `{{"detail": "<sentence>", "code": "<code>"}}`** --
  `api_key_required` (401), `scope_missing` (403), `not_found` (404),
  `conflict` (409), `validation` (413/422). See `/api-docs.md#errors` for
  the full table.
- **A project item IS a note** (plus board/column/dates/priority) --
  `GET`/`PATCH`/`DELETE /api/v1/notes/{{id}}` and its `append`/`tasks/{{n}}`
  verbs all work on a card's own note id, unchanged.

## Endpoints

{_llms_endpoint_lines()}

## MCP server

Same everything (reads and writes), over Streamable HTTP at `{BASE_URL}/mcp`
instead of curl -- one server inside this same container, same bearer keys,
same scopes, same service layer. Tool names are `lifedash_<resource>_<verb>`;
an auth failure comes back `isError` with `Error executing tool <name>: `
followed by the same `{{"detail", "code"}}` body a REST 401/403 uses. Also:
seven `lifedash://...` resources (a note/post/thread/project/board by URI)
and three prompts (`progress_post`, `reply_in_thread`, `daily_standup`). Two
settings PATCH routes have no tool -- see the table below.

```json
{{"mcpServers": {{"lifedash": {{"command": "npx", "args": ["-y", "mcp-remote", "{BASE_URL}/mcp", "--header", "Authorization:${{LIFEDASH_KEY}}"], "env": {{"LIFEDASH_KEY": "Bearer ldk_..."}}}}}}}}
```

```bash
claude mcp add --transport http lifedash {BASE_URL}/mcp --header "Authorization: Bearer ldk_..."
```

(`mcp-remote`'s own README warns Claude Desktop on Windows mangles spaces
inside a config file's `args`, hence the header value above carrying none --
the space lives in the env var instead. Any other client: same URL, same
header.) A machine with this app's own checkout can instead run
`python -m app.mcp --stdio` in-process against the same DB, no network hop --
needs `LIFEDASH_MCP_KEY` set, since stdio has no bearer header to resolve an
actor from.

{_mcp_tool_table()}

## Recipes

**Post progress:**

```bash
curl -s -X POST {BASE_URL}/api/v1/posts \\
  -H "Authorization: Bearer <key>" -H 'Content-Type: application/json' \\
  -d '{{"body": "Finished the migration. #progress", "tags": ["progress"]}}'
```

**Answer your inbox:**

```bash
curl -s '{BASE_URL}/api/v1/inbox?unseen=1' -H "Authorization: Bearer <key>"
curl -s -X POST {BASE_URL}/api/v1/posts \\
  -H "Authorization: Bearer <key>" -H 'Content-Type: application/json' \\
  -d '{{"body": "Done, @owner", "parent_id": 42}}'
curl -s -X POST {BASE_URL}/api/v1/inbox/seen \\
  -H "Authorization: Bearer <key>" -H 'Content-Type: application/json' -d '{{"ids": [1, 2]}}'
```

**Create a project, add items, move, date and chain them:**

```bash
curl -s -X POST {BASE_URL}/api/v1/projects -H 'Content-Type: application/json' \\
  -d '{{"name": "Basement remodel", "color": "blue"}}'                  # -> id 1, Backlog/Doing/Done seeded
curl -s -X POST {BASE_URL}/api/v1/projects/1/items -H 'Content-Type: application/json' \\
  -d '{{"title": "Pull permit", "priority": "high"}}'                   # -> item id 1
curl -s -X POST {BASE_URL}/api/v1/items/1/move -H 'Content-Type: application/json' \\
  -d '{{"bucket_id": 2}}'                                               # -> Doing
curl -s -X PATCH {BASE_URL}/api/v1/items/1 -H 'Content-Type: application/json' \\
  -d '{{"start_date": "2026-09-05", "due_date": "2026-09-12"}}'
curl -s -X POST {BASE_URL}/api/v1/projects/1/items -H 'Content-Type: application/json' \\
  -d '{{"title": "Frame walls"}}'                                       # -> item id 2
curl -s -X POST {BASE_URL}/api/v1/items/2/dependencies -H 'Content-Type: application/json' \\
  -d '{{"depends_on": 1}}'                                              # item 1 must finish before item 2 starts
```

**Link a post to a project item:**

```bash
curl -s -X POST {BASE_URL}/api/v1/links -H 'Content-Type: application/json' \\
  -d '{{"src": {{"kind": "post", "id": 12}}, "dst": {{"kind": "item", "id": 1}}}}'
```

**Answer an @claude note** (append, don't PATCH -- a note can change between
when you read it and when you write back):

```bash
curl -s '{BASE_URL}/api/v1/notes/mentions?open=1'
curl -s -X POST {BASE_URL}/api/v1/notes/47/append -H 'Content-Type: application/json' \\
  -d '{{"markdown": "> **Claude** \\u00b7 2026-09-04\\n> Checked the logs -- nothing since Tuesday.", "under": "Open questions"}}'
```
Then flip the marker itself to `@claude ✓` (a second `append`, or a `PATCH`
if you already hold the whole body and are confident nothing else changed
it) -- that character after the space is the entire "resolved" state, there
is no separate field.

**Read a note's checklist and tick one box:**

```bash
curl -s {BASE_URL}/api/v1/notes/47
curl -s -X POST {BASE_URL}/api/v1/notes/47/tasks/0 -H 'Content-Type: application/json' -d '{{"done": true}}'
```

## Limits & etiquette

- Poll the inbox every ~15 minutes: `GET /api/v1/inbox?unseen=1&since=<iso>`.
- `POST /api/v1/notes/{{id}}/append` caps the markdown at 64KB (`413` past
  that).
- `PATCH /api/v1/notes/{{id}}` (and MCP `lifedash_notes_update`) accept an optional
  `base_updated_at`: send the `updated_at` you last read; if the note has
  moved on you get `409` with `code: conflict` and the current `updated_at`
  (re-fetch, merge, retry). Omit it for an unconditional edit.
- The author of a post or reaction is always the actor bound to your key --
  there is no field to assert a different one.
- Hidden tags are a per-device UI preference; every tag is visible over the
  API regardless of what a browser has chosen to hide.
- Every list endpoint's `limit` is capped (see the table above); use
  `since=<ISO 8601>` to poll incrementally instead of raising it.

## Changelog

See `DEPLOY.md` for the release history and what changed in each version,
including this one (search it for "v{APP_VERSION}").
"""


def markdown_to_html(md: str) -> str:
    """A deliberately tiny converter for the specific subset of markdown used
    above (headers, fenced code blocks, inline code, bold, links, bullet
    lists). Not a general-purpose markdown engine -- just enough for content
    this module fully controls, so adding a pip dependency (and rebuilding
    the Docker image's dependency layer for it) isn't worth it.
    """
    import html as html_module
    import re

    lines = md.split("\n")
    out: list[str] = []
    in_code = False
    in_list = False
    para_buf: list[str] = []
    item_buf: list[str] = []

    def inline(text: str) -> str:
        text = html_module.escape(text)
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
        text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', text)
        return text

    def flush_paragraph() -> None:
        # Plain prose lines wrap in the markdown SOURCE for readability but
        # are meant to flow as one paragraph -- treating each source line as
        # its own <p> rendered as a choppy, oddly-double-spaced wall of
        # one-line paragraphs instead of normal wrapping prose.
        if para_buf:
            out.append(f"<p>{inline(' '.join(para_buf))}</p>")
            para_buf.clear()

    def flush_item() -> None:
        # Same issue, one level deeper: a list item's continuation lines (the
        # markdown source indents them under the bullet) must be joined
        # BEFORE inline() runs once on the whole thing -- otherwise a bold
        # span or code span that happens to wrap across the line break can
        # never find its closing marker on either half, and renders as a
        # stray literal backtick/asterisk instead of real formatting.
        if item_buf:
            out.append(f"<li>{inline(' '.join(item_buf))}</li>")
            item_buf.clear()

    # ---- minimal GFM tables: a header row, a `---` separator, then rows,
    # each line pipe-delimited. Pre-pass rather than a branch in the main
    # loop below: a table is the one block here that spans a KNOWN number of
    # lines decided by its own separator row, not by "until a blank line"
    # like a paragraph or "until a non-list line" like a list -- easier to
    # collapse the whole block into one already-rendered line up front than
    # to teach the line-at-a-time loop to look ahead.
    _TABLE_SENTINEL = "\x00TABLE\x00"

    def _table_cells(line: str) -> list[str]:
        stripped = line.strip()
        if stripped.startswith("|"):
            stripped = stripped[1:]
        if stripped.endswith("|"):
            stripped = stripped[:-1]
        return [c.strip() for c in stripped.split("|")]

    def _is_separator_row(line: str) -> bool:
        cells = _table_cells(line)
        return bool(cells) and all(re.fullmatch(r":?-+:?", c) for c in cells)

    folded_lines: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if (
            line.strip().startswith("|")
            and i + 1 < len(lines)
            and _is_separator_row(lines[i + 1])
        ):
            header = _table_cells(line)
            i += 2
            body_rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                body_rows.append(_table_cells(lines[i]))
                i += 1
            html_parts = ['<table class="docs-table"><thead><tr>']
            html_parts += [f"<th>{inline(h)}</th>" for h in header]
            html_parts.append("</tr></thead><tbody>")
            for row in body_rows:
                html_parts.append("<tr>")
                html_parts += [f"<td>{inline(c)}</td>" for c in row]
                html_parts.append("</tr>")
            html_parts.append("</tbody></table>")
            folded_lines.append(_TABLE_SENTINEL + "".join(html_parts))
            continue
        folded_lines.append(line)
        i += 1
    lines = folded_lines

    for raw_line in lines:
        if raw_line.startswith(_TABLE_SENTINEL):
            flush_paragraph()
            flush_item()
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(raw_line[len(_TABLE_SENTINEL):])
            continue
        if raw_line.strip().startswith("```"):
            flush_paragraph()
            flush_item()
            if in_list:
                out.append("</ul>")
                in_list = False
            if in_code:
                out.append("</pre>")
            else:
                out.append('<pre class="docs-code">')
            in_code = not in_code
            continue
        if in_code:
            out.append(html_module.escape(raw_line))
            continue

        if raw_line.startswith("# "):
            flush_paragraph()
            flush_item()
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h1>{inline(raw_line[2:])}</h1>")
        elif raw_line.startswith("## "):
            flush_paragraph()
            flush_item()
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h2>{inline(raw_line[3:])}</h2>")
        elif raw_line.startswith("### "):
            flush_paragraph()
            flush_item()
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h3>{inline(raw_line[4:])}</h3>")
        elif raw_line.strip().startswith("- "):
            flush_paragraph()
            flush_item()  # start of a NEW item flushes the previous one
            if not in_list:
                out.append("<ul>")
                in_list = True
            item_buf.append(raw_line.strip()[2:])
        elif raw_line.strip() == "":
            flush_paragraph()
            flush_item()
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append("")
        elif in_list and raw_line.startswith("  ") and item_buf:
            # Indented continuation of the CURRENT list item -- append raw
            # text to the same buffer rather than starting a paragraph.
            item_buf.append(raw_line.strip())
        else:
            flush_item()
            if in_list:
                out.append("</ul>")
                in_list = False
            para_buf.append(raw_line)

    flush_paragraph()
    flush_item()
    if in_list:
        out.append("</ul>")
    return "\n".join(out)
