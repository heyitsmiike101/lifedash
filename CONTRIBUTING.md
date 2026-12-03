# Working on Life Dash

## Getting it running

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
cp .env.example .env
.venv/bin/uvicorn app.main:app --reload --port 8080
```

First boot creates `data/lifedash.db`, runs the migrations and seeds the
sections. Delete that file to start over; nothing else is stateful.

## Branches and line endings

Work on a branch and send a pull request. If you run several agents at once, give
each its own `git worktree` so they do not edit the same checkout. `.gitattributes`
pins `* text=auto eol=lf`: every text file is LF on checkout regardless of the host,
which matters because Windows and Linux machines touch the same files. Don't fight
it with a per-file override or a local `core.autocrlf` setting; a file that
round-trips through CRLF on one machine and LF on another turns every line of it
into a diff.

There is no GitHub Actions or other CI in this project, by decision. Tests run
locally, and the Docker `test` stage runs them under the exact runtime Python:
`docker build --target test .`. Please run them before you open a pull request.

## Windows dev host

The project is developed on Windows with a newer Python than the Docker image
(3.12). Run the suite against the **host venv**, not system Python, and set two things Windows doesn't default
to that Linux does:

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest
```

`PYTHONUTF8=1` matters because Windows' own default codepage cannot round-trip
some of the punctuation this codebase's comments use (curly quotes, em dashes)
without it. `tzdata` is a `[dev]` extra installed alongside pytest -- Windows
has no system IANA timezone database the way Linux does, and anything reading
a `ZoneInfo` (weather, the display timezone) throws on import without it.
Docker needs neither: the base image already carries both.

## Test numbering

Test files are `tests/test_phaseNN_topic.py`, numbered in the order they were
added -- NN is a running count, not a version or a release number, and it
only ever goes up. Adding a test module picks the next number that isn't
already taken (check with `ls tests | grep -oE 'test_phase[0-9]+'`), never a
gap or a reused one, even if an earlier phase was later renamed or merged.
Names inside a file read as sentences (`test_a_revoked_key_is_refused`), and
the module docstring says *why* the test exists, not just what it checks.

## Tests

```bash
.venv/bin/python -m pytest
```

Some of them drive **real WebKit** through Playwright, and skip if it is not
installed:

```bash
cd tools/webkit && npm install && npx playwright install webkit
```

Those exist because the app is used on iPhones and WebKit decides what the
Enter key does by consulting layout — behaviour that is correct in Chrome
simply is not there. Every editor bug that shipped twice, shipped because it
was only ever checked in Chrome. If you touch the note editor, install the
harness.

The app itself has **no npm dependency anywhere**. `tools/webkit/` is a
development aid and nothing in it ships.

## Things worth knowing before you change something

**Migrations are hand-written and forward-only.** `app/migrations/versions.py`
holds a list of `(version, description, function)`. Add to the end, bump
`SCHEMA_VERSION`, and write the migration so running it twice is harmless. New
*tables* need no migration — `Base.metadata.create_all` handles those.

**The note editor is three things that have to agree.** `markdown.render()`
builds the DOM, `notes.js` edits it, `notes_serialize.js` walks it back into
markdown on every pause in typing. A shape one of them does not recognise is
content that disappears on the next autosave. If you add a block type, add it
to all three in the same commit, and add a round-trip test.

**`app/static/notes.js` contains a byte that makes grep treat it as binary.**
Use `grep -a`.

**Route order matters twice.** `section_page` is registered last in `ui.py`
because it matches a bare `/{slug}`; `GET /api/v1/notes/{note_id}` is
registered after `/notes/tags` because an int path param declared first
swallows it. Starlette matches in registration order.

**`[hidden]` needs the `!important` at the top of `app.css`.** The browser's
own `[hidden] { display: none }` loses to any author rule that sets a display,
which has produced four separate bugs in this codebase — including a delete
button that was live on every row of the settings page.

## Style

Match what is there. The comments in this codebase explain *why* rather than
*what*, usually because something went wrong once and the reason is not
recoverable from the code. If you remove a guard, find out what it was for
first — most of them have a story attached, and the story is in the comment
right above them.

## Before you open a pull request

- Run the tests (see above). If you touched the editor, run the WebKit checks too.
- Don't commit personal data: real names, hostnames, addresses, API keys or notes. Use
  invented names in docs, tests and examples.
- Add a line to [CHANGELOG.md](CHANGELOG.md) for anything a user would notice.
- AI agents: read [AGENTS.md](AGENTS.md) first.
