# AGENTS.md: guide for AI agents

Life Dash is a self-hosted dashboard (notes, posts feed, projects, lists, bookmarks, weather,
SMB file browser) on Python 3.12, FastAPI, SQLite, Jinja and htmx, with no build step. It has
no login and must only run on a trusted LAN or VPN.

## If you are installing it

Follow **Quick start (Docker)** and **Install it with an AI assistant** in [README.md](README.md).
In short: `cp .env.example .env`, edit it with the user's values (ask; never invent a contact
address), `docker compose up -d --build`, then verify with
`curl -s http://localhost:8080/api/v1/health` (expect HTTP 200 and `"status":"ok"`).
Do not expose the port to the internet.

## If you are using the API

Start at `GET /api/v1/manifest` on the running instance (open, no key needed). It names the base
URL, the auth header (`Authorization: Bearer ldk_...`), the scopes and the docs. `/llms.txt` is the
compact reference; `/api-docs` is the same as prose. MCP is at `/mcp`. Do not read the source to
learn the API.

## If you are changing the code

Run the tests before you finish (no CI exists):

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest -q -p no:cacheprovider   # Windows
.venv/bin/python -m pytest -q                                            # Linux / macOS
```

Test files are `tests/test_phaseNN_topic.py`; pick the next unused number. Real-browser (WebKit)
checks in `tools/webkit/` skip unless installed; see [CONTRIBUTING.md](CONTRIBUTING.md).

### Architecture rules that matter most

- **No real HTML form submits.** The app is served over plain HTTP, and browsers warn on a real
  form POST. Every write goes over htmx/XHR. `method="get"` forms are fine. A test sweeps every
  page for violations.
- **The markdown renderer is the only HTML gate.** Note and post bodies are stored as Markdown
  source and rendered on read by `app/services/markdown.py`, which escapes before it builds any
  tag and scheme-checks URLs. Never add a renderer that passes raw HTML through: agents can write
  bodies over the API.
- **The editor's DOM is a closed vocabulary.** `markdown.render()` builds it, `static/notes.js`
  edits it and `static/notes_serialize.js` turns it back into Markdown. A new block type must be
  added to all three in the same change, with a round-trip test.
- **`/static` is served immutable (one-year max-age).** Every reference must carry
  `?v={{ static_version }}`, which changes each deploy; a static URL without it is frozen in
  browsers.
- **Migrations snapshot first and are forward-only.** `app/migrations/versions.py` is an ordered
  list; add to the end, bump `SCHEMA_VERSION`, make it safe to run twice. `run_migrations` writes
  a `pre-migration-*.db` copy to `<data dir>/backups/` before applying anything. New tables need
  no migration (`create_all`).
- **Routing order.** Page URLs are `/{slug}`; `section_page` is registered last in `ui.py`
  because it matches any bare slug. New top-level paths must be added to `RESERVED_SLUGS`.
  `GET /api/v1/notes/{note_id}` is registered after `/notes/tags` for the same reason.
- **Every `/api/v1` route declares a scope** with `app/auth.py::require_scope`. A new resource
  must be added to `RESOURCES` in `app/services/api_keys.py`.
- **MCP tools call services, not routes.** A tool in `app/mcp/` calls the same `app/services/*`
  function as its REST route. `app/mcp/registry.py::TOOL_TABLE` is the anti-drift table; a new
  REST write route needs a row (or a listed exception).
- **State-changing UI routes live under `/ui/`**, where `app/csrf.py::CrossSiteGuard` refuses
  cross-site writes in one place.
- **Anything that fetches a user-supplied URL** builds its client with
  `link_preview.make_client` (SSRF check plus pinned connect). Never a plain `httpx.Client`.
- **Sections are database rows**, seeded idempotently by `app/bootstrap.py`; a new page is a seed
  entry plus a branch in `section_page`, not a new router.
- **Home location is read from the database** (`app/services/geo.py::home_coords`), never cached
  from `app/config.py` after first boot. Env vars are first-boot defaults only.
- **Owner identity.** The owner is the human every unassigned device acts as. Their name comes
  from `LIFEDASH_OWNER_NAME` on first boot; do not hard-code a person's name anywhere.
- **Use `[hidden]` with care.** `app/static/app.css` has an `!important` rule at the top so
  `hidden` wins over any author `display`; keep it.
- **Keep it small and dependency-light.** No npm or JS framework in the app; hand-written CSS/JS;
  one Uvicorn worker on purpose (SQLite plus in-process caches).
- **Do not add GitHub Actions** or other CI unless the maintainer asks.

Full architecture notes: [CLAUDE.md](CLAUDE.md).
