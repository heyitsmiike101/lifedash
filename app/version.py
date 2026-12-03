"""Application version + build identity.

`APP_VERSION` is the human-facing release number, bumped by hand when a
meaningful change ships. `BUILD_ID` / `BUILT_AT` are captured once at process
start; because every deploy restarts the process (see deploy.sh), they change on
every deploy with zero manual bookkeeping. That's exactly what the client-side
version watcher compares against to hard-refresh stale tabs, and what the
sidebar footer reports as "how long ago this build was deployed".
"""

from __future__ import annotations

from datetime import UTC, datetime

# Bump on a meaningful release. History: 1.0 launch · 1.1 settings restructure +
# weather enhancements · 1.2 hurricane one-stop-shop + auto-refresh/version line
# · 1.3 Jobs and Notes sections; every write moved off native form posts.
# · 1.4 the scouting model retired for a posting one: Shopping/Real Estate/Jobs
#   removed, AI Posts and Files added, page URLs flattened to /{slug}.
# · 1.5 more than one SMB share; the notes composer's first round of fixes.
# · 1.6 the notes editor's serializer gets a test that actually runs it, and
#   the round-trip bugs it found; note colours and coloured code blocks.
# · 1.7 link preview cards, with a guard on what this server may fetch.
# · 1.8 the editor stops fighting: the backspace ladder, an in-page link
#   entry, a language picker on code blocks, and line icons for the rail.
# · 1.9 the notes editor on a phone: one scroller, a header that scrolls away.
# · 1.10 Bookmarks; the dashboard becomes the homepage and leaves the sidebar;
#   the NAS becomes many hosts with one share each; AI Posts is just Posts.
# · 1.11 the fileshare login asks the host what shares it has; the month ahead.
# · 1.12 downloads keep their filename, a tag saves when you add it, a note open
#   in two places stays in step; tables; pasting from Word; and the pages get
#   fast -- versioned assets cached for a year and everything gzipped.
# · 1.13 weather answers from cache and refreshes behind the response; one
#   search box over notes+posts+bookmarks; the note number is a copyable
#   deep link; "/" focuses search; Settings exports the notes as a zip.
# · 1.14 #47 in any body links to note 47; the editor grows a "Link to..."
#   picker; Files rows copy their own link; devices get names in Settings.
#   (Full co-editing shipped from its branch in the same release window.)
# · 1.15 collab goes realtime (long-poll, ~200ms); devices name themselves
#   (Harry, Dobby, ...) and rename from the sidebar footer; the hidden-tags
#   field grows clickable chips and a browser-proof; the editor opens as
#   wide as the wall.
# · 1.16 the note-47 batch: remote cursors sit where the typing is; the
#   composer keeps a per-device draft across reloads; attachments preview
#   and edit from a right-click, zip up per note, and their delete confirm
#   shrinks to a popover; the link card shows where it will land and Ctrl+Z
#   undoes it; tags commit on click everywhere; Files rows move by drag;
#   uploads grow cancel buttons and lose their size cap (streamed to disk).
# · 1.17 the `files` tag manages itself: on every note whose body carries an
#   attachment, off every note whose body doesn't, and never anyone's to set.
# · 1.18 the polish batch: notes remember their past (history + restore) and
#   their future (reminders over ntfy); checklists count themselves on the
#   wall; photos open in a lightbox; notes duplicate; Ctrl+K goes anywhere;
#   Files sorts, shows what changed recently, and batches select/move/
#   delete/zip.
# · 1.19 Files, fixed where it was used: checkboxes that check, right-click
#   Select, zip that streams with no practical cap, the Recent chip in line,
#   pins beside the share picker, search beside the title; Situation Room
#   leaves the menu; the Files page finally has a real-browser test rig.
# · 1.20 notes, reshaped in use: a templates library (save, preview, use --
#   dated copies), "Start a note" replaces the composer (instant real note,
#   empty close leaves nothing, drafts retired), links click open, a
#   drag-select can end outside the note, sub-bullet delete stops eating
#   lists, search filters as you type, delete confirms in a popover at the
#   button, humidity moves in with the conditions.
# · 1.21 two notes at once: right-click opens a note on the left or right
#   half and the pair only closes by their own buttons; the wall reorders by
#   drag under a Date | My order toggle (pinned trade places only with
#   pinned); a landscape phone finally gets the edge-to-edge editor; the
#   remind button dresses like its neighbours.
# · 1.22 the app learns to be spoken to: @claude in a note is a visible
#   marker an outside agent finds (GET mentions), answers (surgical append,
#   under a heading), and resolves -- the AI stays outside, checking in on a
#   schedule. Split view grows browse mode (one note open, the wall tiles
#   live in the other half); right-click formats in the editor; the editing
#   badge clears the instant you leave.
# · 1.23 the preview edits in place (formatted, notes and NAS files alike;
#   Edit leaves the right-click menu); the archive admits it's a Trash; the
#   Files section hides until a NAS exists; the humidity/wind overlap falls
#   on the third try -- it was Chromium, in the forecast tables, never the
#   hero; the hurricane watch follows your longitude to the right basin;
#   storm graphics share one grid and gain wind field + history; the repo
#   gets a README with real screenshots, ready to be public.
# · 1.24 the tile says "updated 2h ago" only when a note was genuinely
#   revisited (Start-a-note had made "edited" universal noise); the wall
#   sorts by Updated, second click flips the direction; the Link to picker
#   opens at the caret; the palette stops offering pages the nav hides; the
#   trash line reads the real retention setting -- which was 90 days all
#   along, not the 30 the hardcoded text claimed.
# · 1.25 the wall keeps itself current (a pulse fingerprint spots notes made
#   elsewhere; hidden notes stop blinking through); every pinned note wears
#   its yellow, not just the first; the toolbar lights the block you're in;
#   mobile gets a Home tab and an editor that truly snaps -- the sideways
#   scroll was the modal HEADER, 433px of controls on a 375px phone.
# · 1.27 Settings grows up: Global and This-device tabs, Menu options with
#   per-device hiding and global renames that survive reboots, the location
#   panel rebuilt zip-first with derived names, plain-words export copy; a
#   human guide at /guide covers every feature; the phone toolbar is one
#   scrollable line with Close pinned at its end; Watching finally obeys
#   the basin checkboxes.
# · 1.28 spoken to, and it answers: @claude formats as you type; slash
#   commands work mid-line (after a space, so 3/4 stays a fraction); the
#   bullet-delete that flattened subbullets falls; the stray colored cursor
#   bar is clamped home; one Close per width on the phone. Menu options'
#   Show goes GLOBAL (hide Weather for everyone), rows show default names
#   beside custom ones, and renames land in place instead of at the top.
# · 1.30 named API keys with read/write scopes bound to an actor (replacing
#   the never-enforced env token, kept as full-scope legacy for one release);
#   Settings → API keys panel; a Bookmarks API; CI on GitHub Actions; daemon
#   housekeeping and an offline shell; a real focus trap and icon labels; vendored
#   SortableJS + Frappe Gantt for Projects.
# · 1.31 Posts becomes a social feed: actors with their own API keys, replies
#   and threads, emoji reactions, @handle mentions for any key, and an inbox
#   API agents poll to read replies and mentions.
# · 1.32 Projects: a Kanban board where every card is a Note wearing dates,
#   priority, assignee and dependencies; four views (Board, List, Gantt,
#   Calendar); buckets organize the columns; the note editor shows project
#   context; vendored SortableJS and Frappe Gantt for drag, drop, and bars.
# · 1.29 the wall stops flashing: a refresh that changes nothing is skipped
#   and one that does keeps your scroll spot; clicking past the end of a
#   line (worst on all-link lines) finally lands a caret there; Enter after
#   a trailing link makes a plain new line instead of stretching the link.
# · 1.26 the vanishing subbullet falls: an empty just-made subbullet
#   serialized to a phantom blank line, the server's canonical body came
#   back one line shorter, and the collab echo "corrected" the DOM out from
#   under the caret -- both halves fixed. Settings grows East/West coast
#   hurricane checkboxes, additive to the home basin, maps and badges per
#   basin.
# · 1.33 everything links: a `link` table with explicit links and an implicit
#   index rebuilt from bodies (#47, /notes?note=, /posts?post=, /projects?item=),
#   a Linked panel on notes, items, posts and projects (both directions), the
#   editor's Link to… picker widened to items, posts and projects, and a post's
#   "attach to a project" menu.
# · 1.34 Posts restyled as a modern-Reddit flat feed (vote pill, threaded
#   collapsible comments, Hot/New/Top sort, Filter disclosure); write-key toggle
#   that survives key revocation plus Settings → Agents with colour/emoji/bio;
#   Projects polish: compact header, card grid with colour bands, four views all
#   tested real-browser, humanised due dates, Linked panel collapsed by default.
#   New `GET /ui/export` for the export zip; Windows portability (portable dates,
#   UTF-8 decoding, tzdata dev); agent runbook in the example feed-agent brief that ships with the repo.
# · 1.36 Projects board filter (assignee/priority/tag/due/title, per-device),
#   swimlanes and bulk actions; weather NWS alerts (expandable, severity, radar,
#   12-hour strip) and homepage alert chip; Bookmarks import from HTML files and
#   favicons fetched hourly; Files image thumbnails (Pillow), grid view, image
#   viewer; @handle/@tag autocomplete, per-device Mute and Follow for authors;
#   homepage Today card (weather, alerts, due, mentions, reminders, next 7 days)
#   with card rearrange; phone composer/pages/headers styled real.
# · 1.35 the posts composer and reply use the notes editor via a data-doc-base
#   adapter in notes.js; every page gets a help drawer (?/Shift+/) with Using it,
#   Connect, Let AI in, and Shortcuts; the API surface gets audited: manifest
#   endpoint, {detail, code} errors, UTC timestamps, and incremental polling;
#   Settings grows a jump-nav rail and phone accordion; weather alerts expand
#   with severity chips; fixes: homepage 500, local-tz "Today".
# · 1.37 the app gets an accessibility audit (skip link, focus rings, keyboard-operable
#   cards, aria-pressed votes, named pills, heading order; 0 offenders in tools/webkit/audit_a11y.mjs)
#   and performance regression gates (feed ~400 statements down to 40, board ~550 to 70,
#   /api/v1/posts?limit=50 58 to 4 via batched queries and new indexes). Notes wall drag
#   moves to SortableJS; the Linked panel shows "unlinked mentions" with Link buttons; Settings
#   API keys fold revoked keys and offer hard-delete; Projects list columns humanised;
#   homepage Today delegates Weather and doesn't repeat it; phone board snap-scrolls with
#   a bucket indicator; Guide gets a phone jump-list and desktop TOC. Migration v29 adds
#   two CREATE INDEX IF NOT EXISTS (post(root_id, created_at), project_item(bucket_id, position)).
# · 1.37.1 backlog closeout: /guide folds each module behind a phone-only
#   <details>, closed on load and reopened by hash or a jump-bar tap; three
#   overlay fragments (note history detail, the templates library preview,
#   the homepage search panel) move their headings from h3 to h2 so they no
#   longer skip a level under the page's own h1; app.css and most static
#   JS are served with comments stripped (memoised per file mtime) instead
#   of gating the on-disk file's own size, dropping app.css's served weight
#   from ~80.8KB to ~29.5KB gzipped; and tests/conftest.py clears the
#   shared TestClient's cookies after every module, fixing an order-
#   dependent Projects test the full host run (but no single-module run)
#   could hit.
# · 1.37.2 fixes a 500 on any post mentioning @owner: `notification` shipped in
#   the v1.2.0 baseline and was never ALTERed since, so a long-lived install's
#   table was still missing columns the model grew later (status, reason,
#   attempts, error, sent_at) -- notify()'s own INSERT failed inside the
#   post's own transaction and took the whole request down with it (agent
#   mentions never call notify(), so they were unaffected). Migration v30
#   backfills whatever the table is still missing; notify()'s Notification
#   write also moves into its own SAVEPOINT so a future drift like this can
#   never again 500 a caller over best-effort telemetry.
# · 1.39 notes get a real Archive separate from Trash (migration v31: shelved
#   columns), editor fixes (overscroll containment, sticky top scrolling away
#   on desktop, URLs at note end editable), Projects phone redesign (segmented
#   view switcher, board fills the page, readable list, real Gantt, fitted
#   calendar), Projects desktop updates (swatch-colour picker, board fills the
#   page), Posts drop follow/mute entirely (gone from routes, UI, tests), People
#   & agents made real (asking Person or AI on creation, AI agents must have an
#   API key minted in the same step, shown once), Bookmarks arrow reordering
#   (up/down buttons on every category and tile, disabled at ends, drag still
#   works), Linking polish (always-visible + Link affordance, real combobox
#   with keyboard control, debounce 250→130ms, project search moved to SQL,
#   picker excludes what's linked), and board drag test paced to match a hand.
# · 1.38.0 gives Life Dash an MCP server: Streamable HTTP mounted at /mcp
#   inside this same container (`mcp` 2.x's MCPServer), sharing the ldk_...
#   bearer keys, scopes and service layer the REST API already uses -- a
#   tool opens a session and calls the exact same app/services/* function
#   its matching REST route calls, never the route itself. 52 tools
#   (lifedash_<resource>_<verb>, every REST read AND write except the two
#   settings PATCHes, which need an admin-key concept this slice doesn't
#   ship), 7 lifedash://... resources (a note/post/thread/project/board by
#   URI) and 3 prompts (progress_post, reply_in_thread, daily_standup --
#   the last one mirrors the loop in the example feed-agent brief that ships with the repo).
#   A tool auth failure is an MCP isError result carrying the same
#   {detail, code} body a REST 401/403 answers with. No migration; new
#   runtime dependency (`mcp`) needs a full image rebuild. Optional
#   `python -m app.mcp --stdio` entry point for a machine with this app's
#   own checkout that wants MCP without a network hop (needs
#   LIFEDASH_MCP_KEY, since stdio has no bearer header). Client setup:
#   `claude mcp add --transport http` for Claude Code, `npx mcp-remote`
#   bridging Streamable HTTP for Claude Desktop -- see /api-docs#mcp.
# · 1.40 the owner's second round, plus 13A (shipped to the host
#   already but never versioned): the Link to… picker's kind=all fell
#   through to a 4s NAS filename walk for every kind that can't hold a file
#   -- 4.04s to 0.028s with a new kind=link, the command palette's file
#   search unchanged. The Linked panel's search input had no name, so htmx
#   sent no q and the route correctly answered nothing on every keystroke --
#   fixed, plus a sweep of all 16 htmx-bearing form controls in the
#   templates (only this one was wrong) and a template-tree test so it can't
#   recur. Escape in that panel ran in bubble phase and tripped notes.js's
#   own Escape listener too, closing the whole editor; now capture phase
#   with stopPropagation. Notes: closing a note opened from the Archive page
#   no longer drops the Archive header for the live wall (shelf/tag/q now
#   carry through the close path); a caret can land inside a link and
#   selection across one works; renaming a note relabels
#   [old title](/notes?note=N) links elsewhere -- only where the link text
#   still matches the old title, through notes_svc.update_note so revisions,
#   updated_at and the 409 conflict check still apply. Posts: the empty feed
#   drops its redundant create button beside the always-visible composer;
#   the sidebar Posts count goes live on the existing pulse tick as an
#   hx-swap-oob fragment (no second poll), empty rather than "0", respects
#   hidden tags; and the feed's own pulse refresh stops 422ing -- the pulse
#   URL sends archived/mentions/unread as empty strings and the route
#   declared them int, so the plain feed never refreshed. Settings: API keys
#   fold into People & agents (keys nested under the actor that owns them --
#   prefix, scopes, last used, revoke, mint -- revoked folded, orphaned
#   still reachable); .form-row moves flex to grid; the actor colour picker
#   gets a live avatar preview. No auth or scope behaviour changed. The
#   sidebar device name grows a Save button that appears once dirty,
#   confirms with a toast, saves on Enter -- and falls three latent bugs
#   with it: an undefined log.warn that threw instead of recovering, a
#   dataset: key Object.assign silently dropped, and per-page rather than
#   per-element wiring that left rename dead after a sidebar re-render.
#   pulse.js now applies a response's out-of-band fragments and snapshots
#   the live collection before iterating it (iterating an HTMLCollection
#   while swapping was dropping every second fragment). Both device routes
#   use device_svc.serialize_view instead of hand-built positional
#   serialize() calls. No migration; no new runtime dependency.
# · 1.41 the v1.40 regression, fixed: notes.js sent every wall filter on every
#   request, empty when unset (archived=&shelf=), and /ui/notes/wall +
#   /ui/notes/pulse declared them int -- FastAPI 422s an empty string there,
#   so closing a note never refreshed the wall behind it and two open tabs
#   never saw each other's edits, since v1.40 shipped. Both routes now parse
#   str; test_phase167 calls every /ui GET with every query param empty and
#   refuses a 422 anywhere -- it found four more latent ones. Migration v32
#   (one new table, one data move): device_assignment, and any actor with
#   more than one active API key keeps the most recently used and revokes
#   the rest. Identity, simplified (15A+15B, the owner's ask): People & agents is
#   one list, one form -- name (handle derived, editable, an existing handle
#   never changes), one API key per identity with Regenerate/Revoke shown
#   once, devices assigned to the identity, a Read/Write permissions chart
#   per resource, a colour with a live avatar preview, and one "AI agent"
#   checkbox that only controls the feed badge. Emoji and bio retired
#   (columns kept, unused); the standalone API-keys panel, key names, the
#   kind radio, the "no key" marker and "delete all revoked keys" are gone.
#   Creating an agent no longer mints a key unless asked; permission changes
#   on an existing key take effect on Regenerate, not Save; delete refuses
#   only while a key is active. Devices belong to people: a device assigned
#   to an identity attributes every UI action (post, reply, reaction,
#   mark-as-read, the unread badge) to that identity; an unassigned device
#   still acts as the owner, and notifications stay keyed to the owner (one ntfy
#   target). Typing around a URL, 21 cases in a real browser (15D), four
#   fixed: Enter right after a URL no longer puts the new paragraph above it
#   or the next words in front of it; selecting a whole link and typing over
#   it no longer leaves `[n](url)ew`; trailing `.`, `,`, `?`, `)` are no
#   longer swallowed into the link and a parenthesised URL now links; a
#   pasted rich link now arrives as a link, not bare text. The Projects
#   overdue badge moves when you finish or reschedule a card (same OOB
#   pattern as the Posts count). Every device-cookie write goes through
#   serialize_view (a lingering seven hand-built calls fixed, now asserted
#   by a test). No new runtime dependency.
# · 1.42 the owner's third round on. The note window:
#   side-by-side scrolls each pane on its own (the split slot had stretched
#   each panel to the viewport instead of the note, piling the collab
#   cursor clamp onto one spot); right-click open left/right works anywhere
#   but a text box, and its Escape no longer closes the note behind it; the
#   backdrop's ×, the fullscreen button and the inline hint line are gone
#   (both tips already live in Help). The header: Archive/Trash counts move
#   in the same response as the write and via pulse from another tab (drag
#   reorder, checkbox toggle and file drop now route OOB fragments instead
#   of inserting duplicates); the `?` becomes a `⋯` menu (Column options,
#   Trash, Help); tooltips app-wide show in ~250ms, app.js lifting `title`
#   into `data-tip` only while hovered or focused. Posts: the sidebar count
#   stops counting mentions on trashed posts and trashing a post marks its
#   own inbox rows seen; a quote is now a container -- a list, nested list,
#   paragraphs or a task list inside a `>` block round-trip through
#   renderer, serializer and editor, so a reply's own formatting survives.
#   Settings: an identity with posts can be deleted, its posts kept under
#   the name it had (`Post.source` snapshot, author nulled) -- only an
#   active key still blocks delete; the identity colour picker is the same
#   swatch control Notes and Projects use. Weather: the cache badge says
#   when the data is from, and past the TTL becomes a refresh button
#   carrying the age (`POST /ui/weather/refresh`). No migration; no new
#   runtime dependency.
# · 1.42.1 A struck-through URL corrupted the note on every autosave: the
#   bare-URL pass ran before the emphasis passes and took the closing "~~"
#   into the href, then _STRIKE matched into the anchor and left an <s> that
#   never closed -- everything after it rendered crossed out, and the
#   serializer wrote it back with an extra layer each save (note 108). The
#   emphasis passes now run first and may contain whole tags but never
#   straddle one; a URL sheds a trailing ~ * _ like punctuation, in both
#   markdown.py and notes.js.
# · 1.43 the note window (17A), the caret (17B), the phone bar (17C), and
#   weather (17D): the modal's top bar is gone, the title row is `title · ⋯ · Close`,
#   the `⋯` menu holds note id, edited time, colour, revisions, files and Help (no
#   longer a separate top-bar button); clicking past the wrapped end of a visual line
#   lands the caret there, handled on the same path as links and @mentions; Settings → Menu
#   options gains "On phone bar" per section with all unpinned sections behind More (upward
#   sheet on phones, no change on desktop); the weather badge is a button in every state
#   ("updated 4 min ago · refresh"), repaints the storm cards and Watching panel on a
#   successful click, and auto-refreshes once on page load when past the TTL. Migration v33.
# · 1.44 Lists (17E/17F/17G): many named shopping and to-do boards. Shopping
#   items auto-group by category (dairy, frozen, produce, meat & seafood,
#   alcohol, bakery, pantry, household, General) from a built-in keyword
#   table plus a learned per-name override that wins once an item is
#   recategorised; to-do boards get headed sub-lists and one level of nested
#   child items. Per-board completed-item behaviour (grey out and sink to the
#   bottom, strike in place, or remove); an add box with per-kind
#   autocomplete from names typed before; right-click (long-press on a phone)
#   to rename or recategorise. `/api/v1/lists` and friends, scope `lists`,
#   off by default on existing keys; an MCP tool set alongside it. A
#   homepage card (open boards, name/kind/open-total, capped at six) and a
#   "Lists" group in the global search box round it out. Five new tables via
#   create_all -- no migration.
# · 1.45 Lists (18A–18D): the board page has a real h1 and h2 heading order;
#   deleting a section asks first and offers "move items to…"; the add box is a
#   proper ARIA combobox (screen readers hear the suggestions); on phones the
#   item name is a tap target that toggles the box, and every control reaches
#   44px; archive/restore bump `updated_at`; `?since=` on `GET /api/v1/lists`.
#   Phone bar: fresh installs pin Home + the first four sections + Settings
#   behind More; More menu rows are 44px tall. Projects: a past start date reads
#   "started 14d ago", not "14d overdue"; every view runs ~a third of the SQL it
#   did (63–77 → 27–33 statements) — one items query threaded through all four
#   views via `items=`, grid uses `grid_summaries()`. Notes: after Restore, the
#   old editor is frozen and restored body shows immediately; Delete says Trash
#   and the real 30-day window. Posts: excerpts never turn markup into spaces
#   (well-known → well-known, @auditor_c → @auditor_c). Weather: with no
#   location set shows "No location yet → Set your location". API: `?since=` on
#   Projects and Actors too; docs corrected. Migration v34 (composite index
#   `note(kind, archived, shelved)`; additive).
# · 1.46 the UI review round: Lists get a Trash (Delete moves a board there
#   with an Undo toast, Restore / Delete forever at /lists?trashed=1, purged
#   after the Settings -> Trash window); Home is a responsive grid, Projects
#   board columns fill the width, an open list is a 760px reading column;
#   44px phone targets on Posts; overlays (history, templates, lightbox,
#   file viewer, Files rename) trap and return focus; bookmark group names
#   are headings again; the Gantt toolbar and list settings stop double-
#   wiring on every swap, and the Gantt stops redrawing on unrelated ones;
#   "Back to lists" leaves the Archived view. Migration v35
#   (`list_board.trashed_at`; additive).
# · 1.46.1 polish pass: every form field gets the dark base style (Lists'
#   fields were raw browser controls); page headers keep the title left and
#   group controls right; Home no longer overflows on phones; four board
#   columns fit at 1366px; storm rows show a real distance; Guide and API
#   docs show the device name; themed selection, checkboxes and caret.
# · 1.46.2 editor bug hunt: the editor repairs misnested structure on every
#   edit (a <p> a browser command nested a list/table inside is split; bare
#   root text gets its own <p>), which is what made Quote wrap a whole
#   section; adding a list item keeps the iOS keyboard up; a pulse refresh
#   race is fixed.
# · 1.46.3 polish round 2: the note editor's text wraps at 75ch; toolbar
#   buttons are 32px (44px on phones) with drawn icons in place of glyphs;
#   Trash and Archive views name themselves in the title; a post thread shows
#   its title once; Settings' Trash field and menu-name fields size properly;
#   the Lists Trash empty state is one message; "89° high · 73° low".
# · 1.47.0 Notion-grade editing: the editor owns Enter/Backspace/Tab and its
#   own undo history (no more execCommand structure, no more browser undo);
#   inline **bold**/`code`/~~strike~~ as you type; Ctrl+E/K/Shift+X and
#   Ctrl+Shift+0-8 turn-into, Ctrl+D, Alt+Shift+arrows; hover ⋮⋮ handle with
#   drag + block menu, "+" insert, floating selection toolbar; Shift+Enter is
#   a real line break (trailing-backslash markdown); collab patches compare
#   blocks by markdown and never swap the block under a typing caret; Lists
#   edit inline (Enter below, Backspace deletes, Tab nests, Alt+Shift
#   reorders); Projects rename cards and columns in place, Alt+Up/Down moves.
# · 1.48.0 review hardening: one cross-site write guard on every /ui/ POST;
#   MCP search returns only what the key may read; PATCH /notes takes
#   base_updated_at (409 on conflict); link previews pin the checked IP; the
#   app snapshots the DB before migrating and refuses a lost version marker;
#   a project-item edit validates before trashing attachments; deploy.sh backs
#   up the whole data dir, fails a bad rollout and can roll back.
# · 1.48.1 API fixes: Save in Settings applies a key's permission chart in
#   place (it used to need Regenerate, leaving new agent keys with no
#   scopes); weather/settings reads accept any read key; multipart bookmark
#   import works; PATCH /projects can restore an archived board; ?hard=true;
#   seven MCP read tools for GET routes that had none.
# · 1.49.0 hurricane model tracks ("spaghetti") on every storm card: NHC ATCF
#   a-deck guidance (official, consensus, GFS, UKMET, HWRF, HMON, HAFS, ...
#   plus the GEFS ensemble) drawn as a server-rendered SVG over a bundled
#   Natural Earth basemap (app/data/basemap.json); /weather/current gains
#   storms[].model_tracks. The same map also draws NHC's GIS layers (cone,
#   forecast track, watches/warnings, wind field, past track, from the
#   CurrentStorms KMZ links); /weather/current gains storms[].storm_layers.
#   Also the new homepage: a scrollable last-opened feed of notes / posts /
#   projects / lists beside weather + starred bookmarks (migration v36,
#   recent_open); Files + Today cards and card drag/collapse removed.
APP_VERSION = "1.50.0"

# Everything this app changes is changed by an AI agent (an AI agent / Claude), so the
# "who last touched it" is a constant, not a per-commit author lookup.
UPDATED_BY = "AI (Claude)"

# Process-start stamp == last-deploy time, since deploy.sh always recreates the
# container. One source of truth for the cache-bust query param, the auto-refresh
# comparison, and the "updated by AI · N ago" line.
BUILT_AT = datetime.now(UTC)
BUILD_ID = str(int(BUILT_AT.timestamp()))
