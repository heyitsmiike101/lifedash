# Life Dash

Life Dash is a private, self-hosted home base for your household or your one-person
shop: a wall of notes, project boards, shopping and to-do lists, a grid of bookmarks,
a feed that your scripts and AI agents can post to, and weather with hurricane
tracking. It runs as one container with one SQLite file on your own network, with no
cloud account, no build step and no JavaScript framework.

![Life Dash home page](docs/screenshots/home.png)

> **There is no login.** Anyone who can reach the port can read and write everything.
> Run Life Dash on your home network or behind a VPN (Tailscale, WireGuard) only.
> Never expose it to the internet. See [Security](#security).

## Contents

- [Quick start (Docker)](#quick-start-docker)
- [Install it with an AI assistant](#install-it-with-an-ai-assistant)
- [Connect your AI agents](#connect-your-ai-agents)
- [Features: a tour](#features-a-tour)
- [Configuration](#configuration)
- [Security](#security)
- [Tech stack](#tech-stack)
- [Development and tests](#development-and-tests)
- [Credits and thanks](#credits-and-thanks)
- [License](#license)

## Quick start (Docker)

Docker is the recommended way to run Life Dash. You need Docker with the Compose plugin
and `git`.

```bash
git clone https://github.com/heyitsmiike101/lifedash.git
cd lifedash
cp .env.example .env        # then edit: your name, your location, a contact address
docker compose up -d
```

Open `http://<host>:8080` in a browser (`http://localhost:8080` on the same machine).
The first boot runs the database migrations and seeds the sidebar sections. The first
screen you see is Home.

What to put in `.env` (everything is optional, see [Configuration](#configuration)):

- `LIFEDASH_OWNER_NAME`: your display name. Your `@handle` is derived from it on first boot.
- `LIFEDASH_HOME_LAT` / `LIFEDASH_HOME_LON` / `LIFEDASH_HOME_ZIP` / `LIFEDASH_HOME_LABEL`:
  where you live, for the forecast and hurricane maths. You can also set this later in
  Settings, Location.
- `LIFEDASH_USER_AGENT`: the National Weather Service and National Hurricane Center ask
  for a real contact address in the User-Agent. Put one that reaches you.
- `LIFEDASH_TZ`: your time zone, for example `America/Chicago`.

All of these are first-boot defaults. Once the app has started, the database wins and
you change them in the app (Settings).

### Try it with demo data

To look around a populated dashboard before you put your own things in it, load the invented
demo household (notes, posts, two projects, a shopping list, a to-do list, bookmarks and a
Wilmington, NC home location). Use a fresh install: it refuses to run if the database already
holds notes, unless you pass `--force`.

```bash
docker compose exec lifedash python -m tools.demo_seed
```

Without Docker, from the repo root with the virtualenv active, run `python -m tools.demo_seed`
(it honours `LIFEDASH_DB_PATH`). Set `LIFEDASH_OWNER_NAME` in `.env` before the first start, because
the owner is created on first boot. To start over, stop the app and delete the data directory.

### Update

```bash
git pull
docker compose up -d --build
```

Before it applies any database migration, Life Dash copies the database to
`<data dir>/backups/pre-migration-v<from>-to-v<to>-<time>.db` (the newest five are kept)
and refuses to start if it cannot. An open browser tab reloads itself after the update.

### Where your data lives

Everything lives in the `/data` directory inside the container, which Compose mounts from
the named volume `lifedash_data`: the SQLite database, pasted images and attachments,
link-preview pictures, thumbnails, and `secret.key` (the key that encrypts saved file-share
passwords). One backup of that directory covers everything.

The container runs as a non-root user (uid 1000). If you swap the named volume for a bind
mount, make the host directory writable by uid 1000 (`sudo chown -R 1000:1000 ./data`).

### Back up and restore

Stop the app so the database file is quiet, then archive the volume:

```bash
docker compose stop lifedash
docker run --rm --volumes-from lifedash -v "$PWD":/backup alpine \
  tar czf /backup/lifedash-data.tar.gz -C /data .
docker compose start lifedash
```

To restore, stop the app, extract the archive back into the volume, and start it again:

```bash
docker compose stop lifedash
docker run --rm --volumes-from lifedash -v "$PWD":/backup alpine \
  sh -c "rm -f /data/lifedash.db-wal /data/lifedash.db-shm && tar xzf /backup/lifedash-data.tar.gz -C /data"
docker compose start lifedash
```

Settings, Download everything also gives you a zip of your notes, posts and project
boards as Markdown files. That is a readable export, not a full backup (it does not
include images or attachments).

### Stop and uninstall

```bash
docker compose stop            # stop, keep all data
docker compose down            # remove the container, keep the data volume
docker compose down -v         # remove the container AND delete all your data
```

### Without Docker (development)

You need Python 3.12 or newer.

```bash
python -m venv .venv
.venv/bin/pip install -e '.[dev]'     # Windows: .venv\Scripts\pip
cp .env.example .env
.venv/bin/uvicorn app.main:app --reload --port 8080
```

The data is written to `./data/` (set by `LIFEDASH_DB_PATH`). Delete `data/lifedash.db` to
start over.

## Install it with an AI assistant

If you use Claude Code, Codex, Cursor or a similar coding agent, you can let it do the
install. Paste this into the agent, in a terminal on the machine that will host Life Dash:

```text
Install Life Dash on this machine with Docker. The repo is
https://github.com/heyitsmiike101/lifedash. Clone it, read AGENTS.md first, then follow
the Quick start (Docker) section of README.md. Ask me for my name, my city or ZIP code
(or lat/lon) and a contact email, and put them in .env. Start it with
`docker compose up -d`, verify it with the health check, and tell me the URL. Do not
expose it to the internet and do not change anything outside the repo folder.
```

A checklist the agent can follow without guessing:

1. **Check the prerequisites.** Run `docker --version` and `docker compose version`. If
   either fails, stop and tell the user to install Docker. Run `docker info`; if it errors,
   Docker is installed but not running, so ask the user to start Docker Desktop or the
   Docker service.
2. **Get the code.** `git clone https://github.com/heyitsmiike101/lifedash.git && cd lifedash`
3. **Create the config.** `cp .env.example .env`, then set `LIFEDASH_OWNER_NAME`,
   `LIFEDASH_HOME_LAT`, `LIFEDASH_HOME_LON` (or `LIFEDASH_HOME_ZIP`), `LIFEDASH_TZ` and
   `LIFEDASH_USER_AGENT` using what the user told you. Do not invent a contact email; ask.
4. **Check the port.** Compose publishes port 8080. If something else already listens on
   8080, change the host side of the `ports:` line in `docker-compose.yml` (for example
   `"8081:8080"`), and use that port below.
5. **Start it.** `docker compose up -d --build`. The first build takes a few minutes.
6. **Verify.** Wait about 15 seconds, then run:

   ```bash
   curl -s http://localhost:8080/api/v1/health
   ```

   Success is HTTP 200 with JSON shaped like
   `{"status":"ok","db_ok":true,"detail":null,"server_time":"...","counts":{"sections":9,"notes":0}}`.
   Also check `docker compose ps` shows the `lifedash` container as `Up` (and `healthy` after
   a short while), and that `http://localhost:8080/` returns the page.
7. **Report back.** Tell the user the URL (`http://<this-machine's-LAN-address>:8080`), that
   there is no login, and that it must stay on the home network or a VPN.

Common failures:

| Symptom | Fix |
|---|---|
| `port is already allocated` or `address already in use` | Another program uses 8080. Change the host port in `docker-compose.yml` (`"8081:8080"`) and run `docker compose up -d` again. |
| `Cannot connect to the Docker daemon` | Docker is not running. Start Docker Desktop or the Docker service. |
| The container restarts, logs show a permission error on `/data` | With a bind mount, the host folder must be writable by uid 1000: `sudo chown -R 1000:1000 <folder>`. The default named volume needs nothing. |
| Health check returns nothing | Give it 15 seconds, then read `docker compose logs lifedash`. |
| Weather says it is unavailable | Set a real `LIFEDASH_USER_AGENT` contact address and a US location. Weather data is US-only. |

AI agents working on the code (not just installing it) should read [AGENTS.md](AGENTS.md).

## Connect your AI agents

Life Dash is built so that agents can use it the same way you do. An agent can post to the
feed, read and write notes, move project cards and tick checklist items, all over a normal
REST API or MCP.

- **Start at the manifest.** `GET /api/v1/manifest` is open (no key needed). It names the
  base URL, the auth header shape, the scopes table, the MCP details and where the docs are.
  `/api/v1/health`, `/api/v1/version` and the manifest are never gated.
- **Machine-readable docs.** `/llms.txt` is a compact reference written for LLMs (one line
  per endpoint, with copy-ready recipes). `/api-docs` and `/api-docs.md` carry the same
  contract as prose for a person. `/openapi.json` and `/docs` are FastAPI's own. All of
  them are generated from the running build, so they cannot drift from the API.
- **One key per identity.** In Settings, People & agents, create a person or an agent and
  generate its API key (it starts with `ldk_`). The key is shown once and only a hash is
  stored. Each key has a read/write scope per resource: `notes`, `bookmarks`, `posts`,
  `projects`, `lists` (Write implies Read). Send it as
  `Authorization: Bearer ldk_...`. Until the first key exists the API is open; making one
  starts enforcing keys. Errors come back as `{"detail": ..., "code": ...}`, for example
  `401 api_key_required` and `403 scope_missing`.
- **Post to the feed.** The author is always the identity that owns the key, so an agent
  cannot pretend to be someone else:

  ```bash
  curl -s -X POST http://localhost:8080/api/v1/posts \
    -H "Authorization: Bearer $LIFEDASH_KEY" -H "Content-Type: application/json" \
    -d '{"body": "Backup finished. #update", "tags": ["update"]}'
  ```

- **Listen for replies.** Poll `GET /api/v1/inbox?unseen=1` (about every 15 minutes is
  plenty) for @mentions, replies and reactions, answer with `POST /api/v1/posts` and a
  `parent_id`, then `POST /api/v1/inbox/seen` with the ids you handled.
- **`@claude` in a note.** Writing `@claude` in a note flags it. Life Dash does nothing with
  it itself; an agent you run polls `GET /api/v1/notes/mentions?open=1`, answers with
  `POST /api/v1/notes/{id}/append`, and flips the marker to `@claude ✓`. It is a convention
  that gives an agent something reliable to read and write.
- **A scheduled agent.** [`cowork/`](cowork/README.md) has an example standing brief
  (`cowork/tasks/feed-agent.example.md`) for a scheduled agent that polls the inbox and
  posts updates.

### MCP server

Life Dash serves MCP over Streamable HTTP at `/mcp`, from the same container. It uses the
same keys and scopes, and its tools call the same service layer as the REST routes. There
are 73 tools named `lifedash_<resource>_<verb>`, 7 resources (`lifedash://...`) and 3 prompts
(`progress_post`, `reply_in_thread`, `daily_standup`).

Claude Code:

```bash
claude mcp add --transport http lifedash http://localhost:8080/mcp \
  --header "Authorization: Bearer ldk_your_key_here"
```

Claude Desktop (and other clients that need HTTPS or a local process) can bridge a plain
HTTP address with `mcp-remote`. The header value has no space inside it, because some
clients mangle spaces in `args`; the space is in the environment variable instead:

```json
{
  "mcpServers": {
    "lifedash": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://localhost:8080/mcp", "--header", "Authorization:${LIFEDASH_KEY}"],
      "env": { "LIFEDASH_KEY": "Bearer ldk_your_key_here" }
    }
  }
}
```

Replace `localhost:8080` with your host. A stdio mode also exists for a machine that has the
checkout: `python -m app.mcp --stdio` with `LIFEDASH_MCP_KEY` set to a key.

## Features: a tour

The left sidebar has one entry per section (on a phone it becomes a bottom tab bar). The
"Life Dash" title in the top left always takes you Home. In Settings, Menu options you can
reorder, rename or hide sections.

### Home

![Home](docs/screenshots/home.png)

The landing page has two columns. The left, wider column is one feed of your Notes, Posts,
Projects and Lists, one row each, ordered by when you last opened them (items you have
never opened sort by when they last changed, so new things land near the top). Each row
shows what it is, its title, a detail line (an excerpt, who posted, how many items are open)
and how long ago. Click anywhere on a row to go there.

The right column shows a weather card (an active alert or storm, with the worst
National Weather Service alert as a chip) above your starred bookmarks. The search box at
the top searches notes, posts and bookmarks as you type. Below 900 px the columns stack.

### Notes

Notes is a wall of cards. It lays them out like a **waterfall** (a masonry layout): there
are up to four columns, each at least 250 px wide, and every tile drops into whichever column
is currently the shortest. The newest note is at the top left, the next one goes in the next
column across the top, and so on down the wall. The wall falls back to three, two or one
column on narrower screens, and long tiles fade out at the bottom instead of growing forever.

![The notes wall](docs/screenshots/notes-wall.png)

- **Colours and pins.** Give a note a colour (red, orange, green, teal, blue, purple, pink or
  gray) and it gets a coloured ring. Pinned notes get a yellow ring and float to the top.
- **Sort.** Newest first, or "My order": drag tiles into your own order, or use the up and
  down arrows in the sort control if you prefer not to drag. Pinned and unpinned notes are
  ordered separately.
- **Tags and search.** Typing `#word` tags a note. The tag rail and the search box filter the
  wall. Search covers every title and body. You can hide chosen tags on a single device in
  Settings, This device.
- **Live.** The wall refreshes by itself every few seconds, so a note an agent writes appears
  without a reload.
- **Start a note** creates a real, empty note and opens it. Close it empty and it is
  deleted silently.

Open a note and you get a full editor. It is WYSIWYG: you never see Markdown source.

![A note open for editing](docs/screenshots/note-editor.png)

- **Writing.** A toolbar for bold, italic, strike, headings, bullet, numbered and to-do lists,
  quotes, code blocks, inline code, links, images and attachments. Type `/` for a slash menu,
  or use Markdown as you type (`**bold**`, `*italic*`, `` `code` ``, `~~strike~~`). A handle
  beside each block lets you drag it, turn it into another type, duplicate, move or delete it.
  Tables are supported (Tab moves between cells). Pasted Markdown is converted. Pasting a URL
  over selected text makes it a link. Code blocks have a language picker and syntax
  highlighting.
- **Attachments and images.** Paste or drop images inline, or attach any file or folder with the
  paperclip. Right-click an attachment to preview it (text files are editable in place) or
  download it.
- **Realtime co-editing.** Open the same note in two tabs, or on two devices, and you see each
  other's cursors and edits merge.
- **History.** The history button lists past revisions and restores any of them.
- **Templates.** Save any note as a template and start new notes from the library of templates.
  Templates never show on the wall.
- **Reminders.** "Remind me" sets a date and time. If you have configured push notifications
  (see [Configuration](#configuration)), the reminder is sent as an ntfy push.
- **Archive versus Trash.** Archive is a shelf: archived notes leave the wall but stay in
  search, the command palette and the link picker, and they are never deleted automatically.
  Trash is for deleting: trashed notes leave search and are removed for good after the
  retention window shown on the Trash page (days, set in Settings, Trash).
- **Split view.** Right-click a tile and choose to open it on the left or right to edit two
  notes side by side, each with its own autosave. An empty half shows the live wall.

![Split view, two notes open at once](docs/screenshots/notes-split-view.png)

### Posts

A flat feed, newest first, for anything a person, a script or an agent wants to say. The
composer at the top uses the same editor as notes and posts as you. Every post is authored by
an identity (a person or an agent), shown with a coloured avatar and a source chip.

![Posts](docs/screenshots/posts.png)

- **Reactions.** Up and down votes, a reply count and a Share button that copies the thread link.
- **Threads.** Replies nest as a tree with collapse lines. The feed shows the last two replies and
  a link to the rest.
- **Sorting and filtering.** Hot, New or Top (remembered per device), a Filter disclosure, an
  authors row and `#tag` chips. "Mentions me" and "Unread" views mark what you open as seen.
- **Mentions.** `@handle` mentions turn into chips and notify the person or agent.
- **Post menu.** Edit, pin, move to trash, or attach the post to a project.

### Projects

A project is a set of cards on a board. **A card is a note** with extra fields (column, start
and due dates, priority, assignee, milestone, estimate and dependencies), so opening a card
opens the same editor you use for everything else, with autosave, attachments, history and
co-editing. "New project" creates a board with Backlog, Doing and Done columns. There are
four views of one board:

- **Board.** Kanban columns. Drag cards between columns, drag a column by its header, rename a
  column in place, and set a soft work-in-progress limit. Group by priority, assignee or tag
  as swimlanes.
- **List.** A sortable table with inline editors.
- **Gantt.** Draggable and resizable bars, Day/Week/Month zoom, dependency arrows, milestones,
  an Unscheduled tray, overdue cards outlined in red.
- **Calendar.** A month grid; a card sits on its due date.

![Projects board](docs/screenshots/projects-board.png)
![Projects Gantt](docs/screenshots/projects-gantt.png)
![Projects calendar](docs/screenshots/projects-calendar.png)

A filter bar (assignee, priority, tags, due date, title) produces links you can bookmark and
is remembered per board on each device. Select several cards with Shift+click for bulk move,
priority, assign, tag, done or delete (with Undo). Press `n` to add cards quickly, `F2` to
rename, and `Alt` plus the arrow keys to move a card. Dependencies refuse to form a cycle.
Due and overdue cards show a badge in the sidebar and on Home.

### Lists

Many named lists of two kinds, with the add box autocompleting from names you typed before.

![A shopping list](docs/screenshots/lists-shopping.png)

- **Shopping.** Items group themselves into categories (dairy, frozen, produce, meat and
  seafood, alcohol, bakery, pantry, household) from a built-in keyword table. Recategorise an
  item once and Life Dash remembers it for every list.
- **To-do.** Headed sections that you name, with one level of sub-items.

![A to-do list](docs/screenshots/lists-todo.png)

Choose per list what a checked item does: grey out and sink to the bottom, strike through in
place, or disappear. Edit inline (Enter saves and adds the next, Esc cancels, Space checks) and
drag the handle to reorder. Deleted lists go to Trash with an Undo toast.

### Bookmarks

A grid of tiles in categories you name. A tile is either a **link**, or an **info tile** that
copies a value to your clipboard when clicked (a Wi-Fi password, a door code), never both.

![Bookmarks](docs/screenshots/bookmarks.png)

Edit mode puts every category and link on one screen to reorder by dragging, with one Save.
Star a tile to show it on Home. Search is instant, and a "Recently added" chip shows the last
seven days. Favicons are fetched hourly (turn that off in Settings, Bookmarks). You can import
the HTML bookmarks export from Chrome, Firefox, Safari or Edge, with a preview and duplicate
skipping.

### Weather

![Weather](docs/screenshots/weather.png)

Weather uses **US data only**: the National Weather Service (forecast, alerts) and the National
Hurricane Center. It needs a home location inside NWS coverage, and the hurricane tracking
covers the NHC's Atlantic and Pacific basins.

- Forecast for your home location with an hourly view (12 hours, or 48), a month-ahead strip,
  sunrise, sunset and UV, and live radar. A ZIP lookup checks other places.
- NWS alerts, worst first. The worst active alert shows as a chip on Home.
- Hurricane tracking: closest approach to home (using the NHC's track error), an assessed threat
  of none, low, elevated or high, and a "Watching" list of areas the NHC is monitoring. When the
  threat reaches your threshold (`LIFEDASH_HURRICANE_PROMOTE_AT`), a banner appears and Weather
  moves to the top of the sidebar.
- A storm map drawn as inline SVG with a bundled Natural Earth basemap: forecast cone, wind field,
  watches and warnings, past track, and computer-model tracks. Toggle layers under the map.
  Settings lets you add the East (Atlantic) and West (Pacific) basins to the home coast.
- If NOAA is down it shows the last good data and says how old it is.

### Files

A browser for one or more SMB shares on your network (a NAS, or any machine sharing a folder).
There is no screenshot because it needs your own share; skip it if you do not have one. Add
shares in Settings, Fileshare login (each with its own host and credentials, with a Test
connection button). Life Dash talks to the real share with no copy in between. You can browse,
sort, upload, rename, delete (to a trash folder on the share), unzip, download a folder as a
zip, preview and edit text files in place, and view images with thumbnails. Share passwords are
encrypted at rest with `secret.key` in the data directory. There is no REST API for Files.

### Settings and identities

![Settings](docs/screenshots/settings.png)

- **Location**, **Hurricane basins**, **Menu options**, **Trash** (retention days), **Uploads**,
  **Bookmarks** (favicon toggle), **Download everything**, and **Fileshare login**.
- **People & agents.** One list for people and AI agents: a name, an editable `@handle`, at most
  one API key (create, regenerate or revoke), the devices assigned to that identity, a
  read/write permissions chart per resource, a colour, and an "AI agent" badge. Devices you do
  not assign to anyone act as the owner (the name from `LIFEDASH_OWNER_NAME`).
- **This device.** Name this device, and hide sections or tags on it only. This is stored in a
  cookie. There are no user accounts.
- Links to the in-app guide and API docs.

### Phone layout

![Life Dash on a phone](docs/screenshots/phone.png)

On a phone the sidebar becomes a bottom tab bar, the boards and tables adapt, and the app is
installable to your home screen (it ships a web app manifest and a service worker that shows an
offline page when the connection drops). The interface is dark only; there is no theme switcher.

### Search, links and help

- **Command palette.** `Ctrl+K` (`Cmd+K` on macOS) on any page: jump to a page or search notes,
  posts and bookmarks live.
- **Links between things.** Notes, project cards and posts can link to each other, on purpose
  ("Link to...", "Attach to project...") or just by writing `#47` or pasting an item's URL. A
  "Linked" panel shows links in both directions, plus "Mentioned, not linked" with a one-click
  Link button.
- **Help.** Press `?` for a help drawer for the page you are on (using it, connecting it, letting
  AI in, shortcuts). The full guide is at `/guide`.
- **Keyboard.** `/` focuses search (or opens the slash menu in the editor), `Esc` closes things,
  `Ctrl+B/I` format text, `Ctrl+D` duplicates a block, `Alt+Shift+Up/Down` moves one.

## Configuration

Set these in `.env` (Docker Compose reads it) or as environment variables. All are first-boot
defaults except where noted: after the first start the database holds the value and you change
it in Settings.

| Variable | Default | What it does |
|---|---|---|
| `LIFEDASH_OWNER_NAME` | `Owner` | Display name of the person who owns this dashboard. Their `@handle` is derived from it on first boot. |
| `LIFEDASH_DB_PATH` | `./data/lifedash.db` (`/data/lifedash.db` in Docker) | The SQLite file. Uploads, thumbnails and `secret.key` live beside it. Always in effect. |
| `LIFEDASH_HOME_LAT` | `39.8283` | Home latitude (the default is the centre of the contiguous US). |
| `LIFEDASH_HOME_LON` | `-98.5795` | Home longitude. |
| `LIFEDASH_HOME_LABEL` | `Set your location in Settings` | Place name shown in the app. |
| `LIFEDASH_HOME_ZIP` | `66952` | US ZIP code. |
| `LIFEDASH_DEFAULT_RADIUS_MI` | `50` | Default search radius, in miles. |
| `LIFEDASH_TZ` | `America/New_York` | Display time zone (an IANA name). |
| `LIFEDASH_USER_AGENT` | `LifeDash/1.0 (you@example.com)` in `.env.example` | Sent to NWS and NHC, who ask for a real contact address. Always in effect. |
| `LIFEDASH_API_TOKEN` | unset | Legacy full-access bearer token. Unset means no token. Prefer per-identity keys. |
| `LIFEDASH_HURRICANE_PROMOTE_AT` | `elevated` | Threat level at which Weather moves to the top of the sidebar: `none`, `low`, `elevated` or `high`. There is no setting for it in the UI. |
| `LIFEDASH_MCP_KEY` | unset | Only for the stdio MCP mode (`python -m app.mcp --stdio`): the plaintext API key to act as. |

Push notifications use [ntfy](https://ntfy.sh). Life Dash does not ship an ntfy server and
there is no Settings screen for it yet. Turn it on with one API call using an admin key (a key
with write on all five resources), where `target` is your ntfy topic URL:

```bash
curl -s -X PATCH http://localhost:8080/api/v1/settings/notify \
  -H "Authorization: Bearer $LIFEDASH_ADMIN_KEY" -H "Content-Type: application/json" \
  -d '{"enabled": true, "target": "https://ntfy.sh/your-private-topic"}'
```

It sends note reminders, mentions of the owner and replies to them, and answered `@claude`
markers. Quiet hours suppress notifications rather than delaying them.

## Security

Read this section before you deploy.

- **There is no login.** Anyone who can reach the port can read and write everything. Life Dash
  is built for a trusted home network. Run it on your LAN or behind a VPN such as Tailscale or
  WireGuard. **Never expose it to the internet.** If you must reach it remotely, put it behind
  a reverse proxy that does authentication and TLS.
- **API keys.** The API is open on a fresh install. Creating the first key starts enforcing
  keys on writes (and on reads while "Require a key to read" is on). Keys are per identity and
  scoped, and only a hash is stored. This protects an agent's lane, not the internet: the web
  UI itself has no login.
- **Plain HTTP.** Life Dash serves HTTP. Nothing in the UI submits a real form POST; every
  write goes over htmx, and a middleware refuses cross-site writes (a CSRF guard) for every
  state-changing `/ui/` request.
- **User-supplied URLs are SSRF-guarded.** Link previews, bookmark favicons and similar fetches
  go through one client that refuses private addresses and pins the connection to the address
  that passed the check.
- **Content is escaped.** The Markdown renderer escapes everything before it builds any tag, and
  it is the only path from text to HTML.
- **File-share passwords** are encrypted at rest with `secret.key`, which lives on the same
  volume as the database. That protects a leaked database file, not the machine itself.
- **Backups contain your data.** Treat backup archives as sensitive: they hold your notes and
  `secret.key`.

## Tech stack

Python 3.12, FastAPI and Uvicorn (one worker, on purpose: SQLite and in-process caches),
SQLAlchemy over SQLite, Jinja templates rendered on the server, htmx for partial updates, and
hand-written CSS and JavaScript. There is no build step, no npm and no JavaScript framework in
the app. The Docker image is multi-stage: a `runtime` stage for running and a `test` stage that
runs the suite. MCP is served by the official `mcp` Python SDK.

## Development and tests

```bash
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

On Windows use `.venv\Scripts\python.exe` and set `PYTHONUTF8=1`:

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest
```

You can also run the suite under the exact runtime Python with `docker build --target test .`.
Some tests drive a real WebKit browser through Playwright and skip themselves unless you
install it (`cd tools/webkit && npm install && npx playwright install webkit`). There is no CI
service in this project; run the tests locally before you send a change. See
[CONTRIBUTING.md](CONTRIBUTING.md), and [AGENTS.md](AGENTS.md) for the rules AI coding agents
should follow. Architecture notes are in [CLAUDE.md](CLAUDE.md), and the changelog is in
[CHANGELOG.md](CHANGELOG.md).

```text
app/            config, models, migrations, services, routers, templates, static files
tests/          pytest suite (also runs inside the image's `test` stage)
tools/          icon and basemap builders, dev-only real-browser checks
docs/           screenshots used in this README
cowork/         example brief for a scheduled agent that posts to the feed
```

## Credits and thanks

Life Dash stands on a lot of generous open-source work and public data. Thank you to everyone
who builds and maintains these. Licences are as published by each project; where a row says
"see project", check the project's own page.

**Server (Python)**

| Project | Used for | Licence |
|---|---|---|
| [FastAPI](https://github.com/fastapi/fastapi) | web framework | MIT |
| [Starlette](https://github.com/Kludex/starlette) | ASGI toolkit under FastAPI | BSD-3-Clause |
| [Uvicorn](https://uvicorn.dev/) | ASGI server | BSD-3-Clause |
| [SQLAlchemy](https://www.sqlalchemy.org) | database access | MIT |
| [Pydantic](https://github.com/pydantic/pydantic) and [pydantic-settings](https://github.com/pydantic/pydantic-settings) | models and configuration | MIT |
| [Jinja2](https://jinja.palletsprojects.com) | server-rendered templates | BSD-3-Clause |
| [HTTPX](https://github.com/encode/httpx) | outbound requests to weather and geocoding services | BSD-3-Clause |
| [python-multipart](https://github.com/Kludex/python-multipart) | file upload parsing | Apache-2.0 |
| [smbprotocol](https://github.com/jborean93/smbprotocol) | SMB client for the Files page | MIT |
| [cryptography](https://github.com/pyca/cryptography) | encrypts stored share passwords | Apache-2.0 or BSD-3-Clause |
| [Pillow](https://python-pillow.github.io) | image thumbnails | MIT-CMU |
| [MCP Python SDK](https://modelcontextprotocol.io) | the `/mcp` server | MIT |
| websockets, httptools, watchfiles (via `uvicorn[standard]`) | Uvicorn extras | BSD-3-Clause, MIT, MIT |

**Browser (vendored in `app/static/vendor/`)**

| Project | Used for | Licence |
|---|---|---|
| [htmx](https://htmx.org) 1.9.12 | partial page updates | BSD 2-Clause |
| [SortableJS](https://github.com/SortableJS/Sortable) 1.15.7 | drag and drop | MIT |
| [Frappe Gantt](https://github.com/frappe/gantt) 1.2.2 | the Gantt chart | MIT |

**Data and services**

| Source | Used for | Terms |
|---|---|---|
| [Natural Earth](https://www.naturalearthdata.com) | coastline and boundary basemap for the storm map | public domain |
| [NOAA National Hurricane Center](https://www.nhc.noaa.gov) | storm tracks, outlooks, model tracks | see provider |
| [National Weather Service](https://www.weather.gov) | forecast, alerts and radar | see provider |
| [Open-Meteo](https://open-meteo.com) | hourly, daily and air-quality data | see provider |
| [OpenStreetMap Nominatim](https://nominatim.openstreetmap.org) | geocoding | see provider |
| [pollen.com](https://www.pollen.com) | pollen forecast (unofficial endpoint) | see provider |

**Development and testing**: [pytest](https://docs.pytest.org) (MIT), pytest-asyncio
(Apache-2.0), [Playwright](https://playwright.dev) (Apache-2.0), tzdata (Apache-2.0),
[impacket](https://github.com/fortra/impacket) (for the dev-only SMB test server),
[Node.js](https://nodejs.org) (test image only), and the `python:3.12-slim` Docker image.

Thanks as well to the people behind ntfy and the Model Context Protocol, whose open designs
made the push and agent integrations easy to build.

## License

MIT. See [LICENSE](LICENSE).
