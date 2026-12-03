# Life Dash — for any agent working this repo

This is a self-hosted LAN app with no login. **If you're here to use the API,
read `/llms.txt` on the running instance** (or `/api-docs` / `/api-docs.md`
for the same material as prose) -- not this repo's source. Start with
`GET /api/v1/manifest`: it names the base URL, the auth header shape, the
scopes table, and points at everything else.

The dashboard is a place things get **posted**, not a place searches get
configured.

## The sections

- **Posts** (`kind="posts"`) -- a Facebook-style feed, newest first, for
  anything an agent or the UI can post to. One feed, one API, replies, reactions
  (emoji), and @mentions. An actor is an identity bound to an API key; agents
  POST as themselves (give each agent its own key in Settings → API keys) and
  read replies / mentions by polling `GET /api/v1/inbox` with their key. The
  author is always the key's actor. Archivable, pinnable, never scored. The
  feed agent example that polls the inbox and answers replies is in
  `cowork/tasks/feed-agent.example.md`.
- **Projects** (`kind="projects"`) -- Kanban boards where a card IS a Note.
  Every item wears `kind="item"` plus a `project_item` row (bucket, dates,
  priority, assignee, dependencies). The note editor shows project context
  (bucket, due date, assignee strip). Four views: Board (drag between columns),
  List (sortable table), Gantt (draggable bars with dependency arrows), Calendar
  (month grid with due-date chips). `GET /api/v1/projects/*` endpoints; scope
  `projects`; off by default on existing keys.
- **Lists** (`kind="lists"`) -- many named boards, two kinds: shopping (items
  auto-group by category -- dairy, frozen, produce, meat & seafood, alcohol,
  bakery, pantry, household, General fallback -- from a built-in keyword
  table plus a learned per-name override that wins once the user recategorises an
  item) and todo (headed sub-lists, one level of nested child items). A
  completed item's fate is a per-board setting: grey out and move to the
  bottom, check and strike in place, or remove outright. The add box's
  autocomplete draws from previously added item names, ONE vocabulary per
  KIND (shopping and todo never share suggestions). `/api/v1/lists`, scope
  `lists`, off by default on existing keys like Projects.
- **Bookmarks** (`kind="bookmarks"`) -- the owner's wall of links, grouped into
  categories. An API at `/api/v1/bookmarks` with scope `bookmarks` (live in
  Settings → API keys). A tile is either a link or an "info" tile that copies a
  value when clicked; exactly one of `url`/`info` is ever set, enforced in
  `app/services/bookmarks.py`. Starred ones appear on the homepage. Import from
  a browser bookmarks HTML file with `POST /api/v1/bookmarks/import` (preview,
  duplicate skipping). Favicons are fetched hourly for all bookmarks with a URL
  through the SSRF guard (same path as link previews); Settings → Bookmarks can
  turn this off.
- **Notes** (`kind="notes"`) -- the owner's wall of markdown captures,
  `/api/v1/notes`. Nothing scores it and no run has to feed it.
- **Files** (`kind="files"`) -- a browser for the SMB NAS. No API; the
  credentials live in Settings and the page talks to the NAS directly. It is MANY hosts with one share each, not one host with many shares:
  each entry has its own credentials, its own error and its own cooldown, while
  entries sharing a host+login still share one SMB session (a share is only a
  UNC prefix). Which entry a request is on is a ContextVar -- sync routes run
  in a threadpool and a module global would let two requests answer from each
  other's NAS. Grid tiles and the list view's icon column show real image
  thumbnails decoded by Pillow (`GET /ui/files/thumb`) and cached as JPEG under
  `<data dir>/thumbs/` — the cache self-prunes every Files page load (30-day
  sweep).
  All path handling lives in `app/services/nas.py::normalize_rel` and it
  REFUSES rather than repairs -- a repaired path is how traversal bugs survive
  review. Routers never join or split a path themselves.
- **Weather** (`kind="weather"`) -- NHC/NWS, read-only, `/api/v1/weather/current`.
  **Storm map**: each storm card draws one inline-SVG map ("Track, cone & models"; `services/model_map.py`, bundled
  Natural Earth basemap `app/data/basemap.json` built by `tools/build_basemap.py`; no tiles, no JS lib) from two
  independent sources. (1) Model guidance from NHC's ATCF a-deck (`ftp.nhc.noaa.gov/atcf/aid_public/a{id}.dat.gz`,
  reduced by `services/nhc_models.py`; one WHOLE run per model family, never spliced), cached as reduced JSON under
  `models:v1:{storm_id}` (30 min). (2) NHC GIS KMZ layers (`services/nhc_gis.py`; URLs from CurrentStorms.json:
  `trackCone`, `forecastTrack`, `windWatchesWarnings` (may be absent), `initialWindExtent`, `bestTrackGIS`): cone,
  forecast track, watches/warnings, wind field (34/50/64 kt), past track. nhc_gis only fetches
  `https://www.nhc.noaa.gov/` .kmz URLs, caps compressed/uncompressed size, refuses any KML with a DOCTYPE/ENTITY before
  parsing, and caches only the reduced JSON under `gis:v1:{layer}:{storm_id}:{advisory}` (6 h; best track `...:best`
  30 min). Both go through `fetch_with_cache(..., reducer=, cold_nonblocking=True)` (first download runs behind the
  response, layer appears next load; failures cool down `COLD_RETRY_COOLDOWN_S`) -- never make the page or API wait on
  them. Every layer is independent: one failing layer omits only itself, and the map renders if ANY layer or models
  exist. Binary downloads go through `weather._fetch_live_bytes`, which streams and aborts past
  `MAX_BINARY_DOWNLOAD_BYTES`; never bypass it with `.content` (reducer caps only run after the body is in memory).
  `model_tracks` and `storm_layers` ride on the storm dict (and so the API) but are deliberately NOT in
  `StormSnapshot`. The official track is the advisory's KMZ track when loaded, else the a-deck OFCL, never both. Past
  track only widens the frame for its last 5 days. The card's graphics row (`STORM_GRAPHICS`) drops NHC's `cone`,
  `current_wind` and `wind_history` images only when our map drew the matching layer; otherwise NHC's image is the
  fallback. Toggles: `data-wx-layer` boxes (on by default; class `wx-hide-<name>`) and `data-wx-toggle` (off by
  default; class `wx-show-<name>`), handled in app.js.
- **Actors & keys** -- not a section, a cross-cutting identity layer. An Actor
  (`/api/v1/actors`) is who posted or reacted; an API key (Settings → API
  keys) is bound to one actor and carries a scope per resource (`notes`,
  `bookmarks`, `posts`, `projects`). `app/auth.py::require_scope` is the one
  dependency every `/api/v1` route declares itself with.
- **Links** -- also cross-cutting: notes, items, posts and projects can point
  at each other, implicitly (`#47`, a pasted `/notes?note=` URL, etc., linked
  the moment a body is saved) or explicitly (`POST /api/v1/links`). See
  `app/services/links.py`.

## If you're here to modify the app itself

- **MCP server** (`app/mcp/`, mounted at `/mcp`, SDK is `mcp` 2.x's
  `MCPServer`): a tool calls the same `app/services/*` function its matching
  REST route calls, never a route directly, so a write behaves identically
  either way. `app/mcp/registry.py::TOOL_TABLE` is the anti-drift table
  every tool name is checked against (`tests/test_phase147_mcp.py` asserts
  it matches `tools/list` over the wire, and that every REST write route has
  a row); the two settings PATCH routes are the deliberate exception,
  listed in `registry.ADMIN_ROUTES_WITHOUT_A_TOOL`. `/mcp` is gzip-excluded
  (`app/main.py`, SSE must not be buffered) and reserved in
  `RESERVED_SLUGS` (`app/models.py`).
- pulse.js swaps live page fragments (notes wall, posts feed, projects board).
  Any dynamic DOM swap using `hx-get` or htmx must dispatch `htmx:afterSettle`
  when done — projects.js re-wires SortableJS on that event.
- **An htmx-bearing input that expects its own value sent needs a `name`.**
  Without one htmx sends no `q`, so the route is asked for the empty string
  on every keystroke (the Linked panel search shipped this bug). `tests/test_phase160_linked_panel_search.py` walks the whole
  template tree so a control missing its `name` can't recur unnoticed.
- **A `/ui` GET route's query flag must be declared `str` and parsed by hand,
  never `int`/`bool` in the signature.** A template prints an unset flag as
  an empty string (`archived=&shelf=`), and FastAPI answers a bare `int`/`bool`
  parameter with a 422 on that empty string -- that is how the notes wall's pulse once silently stopped refreshing.
  `tests/test_phase167_empty_query_flags.py` calls every `/ui` GET with every
  query parameter empty and refuses a 422 anywhere.
- **A keydown handler inside the note editor that consumes a key must run in
  capture phase and call `stopPropagation`.** The editor already has its own
  Escape listener; `preventDefault` alone doesn't stop a second listener from
  also firing in bubble phase, which is how Escape in the Linked panel used
  to close the whole editor along with clearing its own box.
- Every `/api/v1` route declares its scope with `app/auth.py::require_scope`, and
  any new resource must be added to `RESOURCES` in `app/services/api_keys.py`.
- Home location lives in `kv_setting`, resolved fresh from the DB on every
  call (`app/services/geo.py::home_coords`) -- never cache it in a module
  constant or read it from `app/config.py` past first boot.
- Sections are DB rows, not code (`app/bootstrap.py` seeds them; `Section.kind`
  drives template dispatch in `app/routers/ui.py::section_page`). A new page is
  a seed entry and a branch, not a new router.
- `/` is the homepage: a two-column layout, NOT the section bodies stacked. Left two thirds is one scrollable feed
  (one row per note / post thread / project / list), ordered by when last OPENED
  (`app/services/recent.py::feed`; capped at 60; polled every 60s from `GET /ui/home/feed`). Right third is the Weather
  card (`partials/home_weather_card.html`) over the starred bookmarks. Below 900px it stacks: weather, feed, bookmarks.
  "Opened" lives in `recent_open` (one upserted row per actor+kind+ref_id; the actor is `actors_svc.current(...)`, so an
  unassigned device is the owner and each person's order is their own; write through `recent_svc.touch_safe`, which never breaks
  its page), touched by `POST /ui/notes/{id}/editing` (a project card counts as opening its PROJECT), `/notes?note=`,
  `/posts?post=`, `/projects?project=` and `/lists?board=`. The feed omits Trash/Archive/template notes, project items,
  replies, archived projects and lists, and honours this device's hidden tags and sections. The homepage is absent from the
  sidebar (the brand title links to it) but its `overview` section row stays, because Settings builds the menu order from
  those rows. The `home_order`/`home_collapsed` cookie keys survive in `device.py` only so old cookies keep parsing.
- Page URLs are `/{slug}`, one segment, no prefix. `section_page` is registered
  **last** in `ui.py` on purpose: Starlette matches in registration order, so a
  bare `/{slug}` sitting above `/favicon.ico` would swallow it. There is a
  reserved-slug denylist for the same reason -- see `RESERVED_SLUGS`.
- **Nothing in the UI submits a real HTML form.** The dashboard is served over
  plain HTTP and never getting a certificate, and browsers interrupt any genuine
  form submission from an insecure page with "the information you're about to
  submit is not secure" before they will send it. Every write posts over htmx
  instead (XHR draws no such warning); pages that want a full reload afterwards
  get it from `_post_redirect()`'s `HX-Redirect`. `method="get"` forms are fine.
  `tests/test_phase18_no_insecure_forms.py` sweeps every page for regressions.
- Note and post bodies are stored as markdown SOURCE and rendered on read by
  `app/services/markdown.py`, which escapes before it builds any tag and
  scheme-checks every URL. Don't swap in a library that renders raw HTML: both
  can be written over the API by an agent.
- **The editor's DOM is a closed vocabulary**, and three files have to agree on
  it: `markdown.render()` builds it, `static/notes.js` edits it,
  `static/notes_serialize.js` walks it back into markdown on every pause in
  typing. A shape one of them doesn't recognise is content that disappears on
  the next autosave. Tables are the current example -- add a block type to all
  three in one commit, with a round-trip test.
- **Blockquote is a block CONTAINER in that vocabulary**:
  consecutive `>` lines are ONE quote whose inner text is itself parsed as
  blocks (paragraphs, lists, nested lists, task lists), not one quote per
  line. `tests/test_phase172_blockquote_container.py` pins the round trip.
- **The editor owns block structure; the browser does not.** Enter,
  Shift+Enter, Backspace, Delete, Tab and Shift+Tab are handled by notes.js's
  own key engine (`splitAtCaret`, `enterInItem`, `softBreak`, `backspaceKey`,
  `deleteKey`, `indentLi`/`outdentLi`, `liToParagraph`, `resetEditor`) with
  plain DOM, Notion semantics (Enter on an empty bullet exits the list,
  Backspace at the start of a heading/list/quote turns it into a paragraph
  first, Tab nests `<li>prev<ul><li>me</li></ul></li>`, select-all + Delete
  leaves one clean `<p><br></p>`). `execCommand` survives only for inline
  formatting. Every structural change goes through `ed.command(fn)`, which
  takes a history snapshot first: **undo/redo is the editor's own**
  (`hist*` in `makeEditor`; Ctrl+Z, Ctrl+Y / Ctrl+Shift+Z; typing coalesces
  on a 600ms idle), never the browser's -- the DOM rewrites below would
  invalidate a native stack. A collab patch dispatches
  `lifedash:remote-patched` so the history re-baselines instead of undoing a
  collaborator's text.
- **The editor repairs its own structure on every edit**:
  `notes.js::normalizeStructure()` (called from `ed.changed()`) fixes every
  shape the key engine or a browser command can leave behind -- a block
  nested in a `<p>` or heading, text or a `<ul>` directly inside a `<ul>`,
  a stray `<li>`, a checkbox that is not its item's first child, bare root
  text, an empty editor -- and restores the caret by *address*
  (`caretAddress`/`placeCaretAt`: block index + path + character offset,
  skipping `[data-editor-chrome]`), not by a saved Range, because a Range
  does not survive a moved node. Don't chase a list/quote bug in the command
  that exposed it before checking the DOM is well-formed;
  `tests/test_phase186_structure_repair.py` and
  `tests/test_phase190_notion_blocks.py` pin it in both engines.
- **Inline markdown formats as you type** (`inlineAutoformat`): `**b**`,
  `*i*`/`_i_`, `` `c` ``, `~~s~~` convert on the closing marker (never inside
  pre/code/a; `snake_case` stays text). Shortcuts live in `editorShortcut`
  (Ctrl+E, Ctrl+Shift+X, Ctrl+K link, Ctrl+Shift+0-8 turn-into, Ctrl+D,
  Alt+Shift+Up/Down); they run in capture phase and stop propagation, and
  palette.js ignores Ctrl+K while focus is inside a contenteditable.
  `tests/test_phase192_notion_keys.py` pins them.
- **Block tools are editor chrome** (`wireBlockTools`, note modal and
  project cards only -- not Posts): the hover gutter (`⋮⋮` handle + `+`),
  the handle's menu (Turn into / Duplicate / Move / Delete via `turnTopBlock`,
  `duplicateBlock`, `moveBlock`, `deleteTopBlock`), the custom mouse drag
  with a drop line, the floating selection bar (`ed.syncFloat`, flips below
  when it would cover the pinned toolbar) and the "Type / for commands" hint
  (class `is-caret-empty` on the EDITOR element plus `--caret-hint-*` CSS
  vars, never a class on the `<p>` -- that would leak into innerHTML and the
  saved markdown). All of it is `[data-editor-chrome]`, so the serializer,
  caret addressing and collab ignore it, and none of it exists on a coarse
  pointer (`desktopPointer`). Gutter buttons carry `aria-label`, not
  `title`: a lifted tooltip from the gutter lands on the line above.
  `tests/test_phase193_notion_block_ui.py` pins it.
- **A hard line break is a trailing backslash** (CommonMark): a
  paragraph or list-item line ending in `\` continues the same block with a
  `<br>` (Shift+Enter in the editor); a line that is exactly `\` is still the
  blank paragraph. Headings and table cells have no break (`<br>` there
  serializes to a space). `tests/test_phase191_hard_breaks.py` pins the
  round trip in `markdown.py`, `notes_serialize.js` and `paste_markdown.js`.
- **Anything that becomes editor content goes through `POST /ui/notes/render`**,
  never into the DOM directly. That's how a paste from Word is handled:
  clipboard HTML is read into *markdown* by `static/paste_markdown.js` and
  rendered by the server, so it arrives subject to the same escaping and URL
  checks an agent's note is. Don't add an HTML sanitiser -- it would be a
  second, weaker gatekeeper.
- **`/static` is served `immutable` with a one-year max-age.** That is only
  safe because every reference carries `?v={{ static_version }}`, which changes
  each deploy. A static reference without one is frozen on whatever a browser
  cached first. `tests/test_phase50_speed.py` fails on any that lack it, and
  also asserts which page loads which script -- pages no longer load all of
  them, and a page missing its script fails silently.
- A save to `/ui/notes/{id}/edit` carrying `base_updated_at` is REFUSED with a
  409 if the note moved on. Never merge two markdown bodies. `PATCH
  /api/v1/notes/{id}` and `lifedash_notes_update` take the same optional
  `base_updated_at` (`app/services/note_conflict.py`).
- **Cross-site writes are refused in one place:** `app/csrf.py`'s
  `CrossSiteGuard` middleware covers every non-GET `/ui/` request, so a new
  route needs no per-route guard. `_files_guard` stays on the NAS routes as a
  stricter extra. State-changing UI routes must live under `/ui/`.
- **Anything that fetches a user-supplied URL builds its client with
  `link_preview.make_client`:** it pins the TCP connect to the IP the
  SSRF check approved. A plain `httpx.Client` reopens the DNS-rebinding hole.
- **Migrations snapshot first:** `run_migrations` writes
  `<data dir>/backups/pre-migration-v{from}-to-v{to}-*.db` (newest 5 kept)
  before applying anything, and refuses to boot a DB that holds data but has
  no readable `schema_version` marker.
- Settings owns home location, ntfy delivery, and the NAS connection. It is not
  a second place to configure an agent.
- Device cookie writes go through `device_svc.serialize_view(view, **overrides)`,
  never hand-built positional calls — this re-serializes the whole `read()` dict
  and prevents accidentally dropping another slice's field.
- Every `.check_*.mjs` in `tools/webkit` is driven by a pytest module that spawns
  its own uvicorn server (host venv + `PYTHONUTF8=1` on Windows; `tzdata` is a
  dev dependency on Windows to supply the timezone database). The checks run on
  the real UI under a real browser, not mocked, so they catch real-world issues.
- **Real-browser editor checks**: `data-save-state="pending|saved"` is the contract
  the note panel (notes.js/collab.js) exposes for `tools/webkit/*.mjs` to observe
  (see `tools/webkit/README.md`); a save is pending until the server confirms it,
  so a check can distinguish a browser hang from a slow network.
- **A collab patch compares blocks by markdown, not HTML**
  (`collab.js::patchBody` via `blockMarkdown`): live blocks carry editor-only
  artefacts (`&nbsp;`, `<b>` vs `<strong>`, highlight spans, the code-picker
  chrome) that a server render lacks, so an `outerHTML` compare replaced the
  block under the caret on every remote edit. The block holding the caret is
  never replaced while the user typed in the last 1500ms (`TYPING_QUIET_MS`,
  bounded retries), the caret is re-found by its block's markdown when the
  block count changes, and `lastCanonical` is `serialize(bodyEl)` after a
  patch. `tools/webkit/check_collab_caret.mjs` pins it with two browsers.
- **Note archive naming trap**: `Note.archived` means **Trash** (the old archive,
  before shelving existed); `Note.shelved` means the user-facing **Archive** (archived notes never auto-purge and always appear in search). The
  distinction is documented on the model. Never "fix" either boolean thinking you
  know what the other one should be.
- **Posts follow/mute are gone entirely**: routes, per-device cookie keys,
  feed filtering, UI buttons, and tests all removed. This is a single-user LAN
  app; do not re-add per-actor filtering to a shared feed.
- **People and agents are the same thing:** `Actor.kind` survives only as the source of
  the feed's AGENT badge (`actors_svc.is_agent`); nothing else may branch on
  it, and `tests/test_phase163_identity_model.py` greps `app/` to keep it
  that way. An identity holds at most ONE active API key --
  `api_keys_svc.create_key` revokes the previous one in the same transaction
  and `rotate_key` is the regenerate button; the identity form's Save
  applies the permission chart to the live key in place
  (`api_keys_svc.set_scopes`). Cross-cutting reads (weather,
  settings) use `auth.require_any_read`, not a borrowed resource. Handles are derived from the
  display name (`suggest_handle`) but an EXISTING handle never changes on a
  rename: @mentions, inbox rows and the feed's history are keyed by it.
  `Actor.emoji`/`Actor.bio` are retained-but-unused columns; the avatar is
  colour + the first letter of the display name.
- **A device can belong to a person:** `device_assignment` maps a
  device's cookie `name` to an actor, and every UI write that decides WHO is
  acting (post, reply, react, mark seen, the sidebar badge, the inbox views)
  asks `actors_svc.current(session, request)` -- never `owner(session)`
  directly. The owner actor's handle is kv_setting `owner_handle` (set on first boot from env `LIFEDASH_OWNER_NAME`), read via `actors_svc.owner_handle(session)`. An unassigned device still acts as the owner. `notify()` stays
  keyed to the owner on purpose (one ntfy target, not one per device); hidden
  tags, the device name and view prefs stay per-DEVICE in the cookie.
- **Notes wall and board both use SortableJS** for drag-and-drop (the wall no longer
  uses native HTML5 DnD except for OS-file drop onto a tile; touch works on mobile,
  and Windows WebKit checks pass). Both initialize SortableJS on `htmx:afterSettle`.
- **Audit scripts** run after every release: `tools/webkit/audit_a11y.mjs` (skip
  link, focus rings, keyboard operability, aria-pressed votes, named pills, heading
  order; zero offenders target) and `tools/perf/measure.py` (query counts, page weight,
  pulse cost; regression gates in pytest keep them from drifting).
- **Projects views thread one items query**: every Projects view (board,
  list, calendar, gantt) calls `projects_svc.items_for_project(project_id, items=None)`
  once and threads the result through `table()`, `board()`, `calendar()`, and
  `gantt_rows()` via the `items=` parameter, with the grid using `grid_summaries()`
  for its summary-row query — don't add a per-project or per-view re-query;
  `test_phase185` pins the statement counts.
- **Projects rename in place**: a card title edits inline on Board
  and List (double-click, F2, or the hover ✎), posting
  `title` to `POST /ui/projects/items/{id}/field` (a blank title
  is a 400, never a wipe); a column title edits by clicking it. A focused card moves with Alt+Left/Right (columns) and
  Alt+Up/Down (within the column) through the same `/move` write as drag;
  `armRefocus(id)` restores focus to the moved card on whichever
  `htmx:afterSettle` actually carries it, because a pulse refresh can settle
  first. `tests/test_phase230_projects_inline_edit.py` pins it.
- **The card context menu reads the bulk bar** (`projects.js` "card context
  menu"): right-click / Shift+F10 / long-press on a Board card, List row or
  Calendar chip builds its actions from `partials/projects_bulk_bar.html`
  (every view that shows cards includes it, Calendar's stays hidden), so a new
  bulk action goes on the bar and the menu gets it for free; Open and Rename
  are the only menu-only items. Column Width is a saved project setting
  (`project.col_width`), rendered server-side on `#projects-body[data-board-col-width]`; the assignee picker is the shared
  `static/assignee_picker.js`; drag-to-pan starts
  only on empty strip space. `tests/test_phase261_projects_card_menu.py` pins it.
- **Form fields have a base style:** one `:where(input[type=text],
  …, select, textarea)` rule near the top of `app.css` gives every field the
  dark tokens and an outline focus ring, so a new input never ships as a raw
  browser control. Component rules still win (`:where()` has zero
  specificity); don't restyle a field just to get the defaults.
- **Tooltips are `[data-tip]`**, lifted from an element's `title` by
  `app.js` only while it's hovered or focused, and restored after -- that's
  what gets them showing in ~250ms instead of the browser's own ~1s. Never
  write `data-tip` in a template; it only ever exists transiently, in JS.
- `_set_kv` looks in `session.new` because autoflush is off, so it can commit a
  kv_setting row and its dependent logic in the same transaction.
- The Linked panel is collapsed by default and remembers whether it's open or
  closed per kind (notes, items, posts, projects) in localStorage.
- **Help partials under `templates/help/`** are the single source of prose for
  the `/guide` page and the `?` help drawer that appears on every page. A
  drawer route on every slug (`GET /ui/help/{slug}`) serves the right partial;
  `guide.html` includes the same partials in one long page.
- **The editor seam** joins posts and notes: `static/notes.js::makeEditor` is
  called from both. Posts use a `data-doc-base` adapter that gives them the same UI without
  autosave or collaborative editing; notes get the full suite.
- **The note window has no top bar:** id, edited time, colour, revisions,
  files and help live in the title-row `⋯` menu, wired by the same menu code as
  the wall header (`wireMenu`). Project items share the modal.
- **Phone bar:** `Section.mobile_pinned` is global per section
  (Settings → Menu options), the rest behind a `<details class="nav-more">` More tab
  that opens upward. Home and Settings are always on the bar.
- **Weather cache badge:** always a button ("updated N ago · refresh").
  `hx-trigger="load"` only on a badge rendered past the TTL by a page GET, never
  on a failed reply (an htmx `load` fires on every swap-in, so a failed reply
  carrying it would loop).
- **Manifest-first for agents**: `GET /api/v1/manifest` (open, like
  `/api/v1/health` and `/api/v1/version`) is the one URL any agent should
  fetch first. It names the base URL, the auth header shape, the scopes
  table, and points to `/llms.txt` (structured reference for AI) and
  `/api-docs.md` (readable prose). Error responses carry `"code"` alongside
  `"detail"`. Timestamps carry UTC offsets. `notes`, `posts`, `inbox`,
  `lists`, `projects`, `projects/{id}/items`, and `actors` accept `?since=`
  for incremental polling -- not every list endpoint does, so check a given
  route's own doc line rather than assuming the pattern is universal.
- **If you are deploying an upgrade, read `CHANGELOG.md` (and the maintainer's `DEPLOY.md` if present)** -- the per-release log of what an
  upgrade needs. A migration that drops tables wants a backup taken first, and
  a new dependency wants a rebuild rather than a restart.
- **Tests reset API keys per module:** `tests/conftest.py` resets every ApiKey
  row and both enforcement toggles after each test module, so a module can mint
  keys freely. Still delete what you create inside a test if a later test in the
  same module expects the open state.
- **Lists has one read path**: `lists_svc.board_view()` is what both
  `/lists?board=` (the page) and `GET /api/v1/lists/{id}` (the REST shape)
  derive from -- don't grow a second query that reimplements shopping's
  category grouping or todo's section/child nesting for either surface.
  `move_item()` takes a gap-integer `position` (see `REORDER_GAP` in
  `app/services/lists.py`, the same spaced-position trick Projects' board
  columns use); the UI never computes one itself -- it sends `before_id` (the
  item to land above, or empty for "the end") and `_list_drop_position()` in
  `app/routers/ui.py` resolves that into the actual gap position `move_item`
  wants.
- **List items edit like a Notion list** (`lists.js`): clicking an
  item's text swaps in an `<input>` in place (blur/Enter save, Escape
  reverts); Enter opens a new empty item directly below (it exists only in
  the browser until it has text, then `POST /ui/lists/{id}/items` with
  `after_id` -- `lists_svc.add_item(after_id=)` derives the section/parent/
  category from the item above and positions through `move_item`); Backspace
  on an empty item deletes it and focuses the previous one; Tab/Shift+Tab
  nest and un-nest todo items (one level); Alt+Shift+Up/Down reorder through
  the same move write as drag; rows are `tabindex=0` so Space toggles, Enter
  edits, arrows walk. All writes go through one queue so a board swap puts
  the edit back where it was. "+ section" is an inline input, not
  `window.prompt`. Touch keeps the long-press popover.
  `tests/test_phase235_lists_inline_edit.py` pins it in both engines.
- **Lists has a Trash, separate from its Archive** (`ListBoard.trashed_at`): the gear popover's "Delete" (`lists_svc.trash_board`)
  moves a board there instead of hard-deleting it, no more `window.confirm`;
  `/lists?trashed=1` offers Restore and "Delete forever"
  (`lists_svc.delete_board`, the real hard delete `DELETE /api/v1/lists/{id}`
  and purge also use). A board is never both archived and trashed. Purged
  after `notes_svc.retention_days()` -- the same Settings -> Trash knob notes'
  attachments and the NAS trash already read -- via
  `lists_svc.purge_expired_trashed_boards`, called opportunistically on
  `/lists` and from `notes_svc.housekeeping_tick`.
- Deploy via `./deploy.sh` (maintainer tooling; see its header comment). Most installs just use `docker compose up -d --build`. `./deploy.sh test` runs the suite on the host without deploying;
  `./deploy.sh backup` takes the DB + data-dir backups only; `./deploy.sh
  rollback` retags `lifedash:previous` (code only, not the DB).

## Memory
- `BRAIN.md`, when present, is the maintainer's private memory for this folder (not part of the public repo). Read it if it exists and update it when something lasting is learned.
