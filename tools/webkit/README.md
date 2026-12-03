# Real-browser (WebKit) editor checks

This directory holds the `check_*.mjs` scripts and the Playwright WebKit
install they run against. Each script drives the app in a REAL browser --
real key events, real contenteditable, real layout -- and answers questions a
`TestClient`-backed pytest module structurally cannot: does the editor's own
markdown shortcuts, autoformat, and caret-repair code survive an actual
WebKit engine, on an actual phone-sized viewport, being typed into by
something that presses real keys. Every script prints one JSON report on
stdout; the matching `tests/test_phaseNN_*.py` module owns the assertions.
Nothing here ships -- it never touches `app/`, and the Docker image (and CI)
never installs a browser for it.

## Running on Windows

This is developed against the **host venv**, not Docker and not system
Python -- Docker's image is Python 3.12 and has no browser installed at all,
so every test in this directory (and the pytest modules that shell out to
them) is `skipif`'d out of that image entirely; you will never see one of
these run inside `docker build --target test`. Run them from the repo root:

```
cd tools/webkit && npm install && npx playwright install webkit
cd ../..
PYTHONUTF8=1 "C:\path\to\.venv\Scripts\python.exe" -m pytest -q tests/test_phase105_editor_round9.py
```

Two things Windows doesn't default to that these checks (and the rest of the
suite) need, same as `CONTRIBUTING.md`'s own "Windows dev host" section
already says:

- **`PYTHONUTF8=1`** -- Windows' own default codepage cannot round-trip some
  of the punctuation this codebase's comments and fixtures use (curly quotes,
  em dashes) without it. A check that reads as garbled Unicode in its own
  report, or a pytest collection error mentioning `UnicodeDecodeError`, means
  this was left unset.
- **`tzdata`** (installed as a `[dev]` extra alongside pytest) -- Windows has
  no system IANA timezone database the way Linux does, and anything reading a
  `ZoneInfo` (weather, the display timezone the editor's own "today" checks
  care about) throws on import without it.

A module skips itself, rather than failing, when the harness isn't installed
(`node` missing, or `tools/webkit/node_modules/playwright` absent) -- that is
what a fresh checkout or the Docker image looks like, and is expected there.

## The `data-save-state` contract

A check that types into a note and then reads its SAVED content back over the
API (`GET /api/v1/notes/{id}`, or a reload) cannot know from the DOM alone
whether that write has actually landed on the server -- autosave debounces
`AUTOSAVE_DELAY` (800ms, `notes.js`) after the last keystroke, THEN makes its
own network round trip, and once collab has joined a note (every note open
does, within its own first sync tick -- `collab.js`) that write goes through
a further debounce and round trip of its own. A fixed `page.waitForTimeout`
guessing at all of that together is exactly what a slow save (a loaded host,
a busy CI runner, another agent's own test run sharing the same machine)
blows through -- this is what made
`test_phase105_editor_round9.py::test_deleting_a_bullet_below_a_subbullet_then_enter_tab_does_not_flatten_it`
flaky: `storedFinal` would read back whatever the LAST *completed* write had
produced, not the one the check just typed.

`.note-modal-panel` now carries a `data-save-state` attribute, `"pending"` or
`"saved"`, kept honest from both sides:

- **notes.js** (`wirePanel`'s `schedule`/`flush`) sets `"pending"` the instant
  any keystroke schedules a write, and `"saved"` once its own plain (non-collab)
  save has actually landed.
- **collab.js** mirrors the same promise once a note has joined: a shared
  `syncSaveState()` helper compares the LIVE body against `sess.lastCanonical`
  and is called after every place that can change -- both the push and the
  pull channel can be the one that actually lands a given write (they run
  concurrently on purpose; see `pull()`'s own comment), so the signal has to
  agree no matter which one won that race. It is deliberately narrower than
  the plain path's promise: a title- or tag-only edit does not move
  `sess.lastCanonical`, so it is not reflected here.

A check that just typed something should wait for this instead of a clock:

```js
await page.waitForFunction(
  () => document.querySelector(".note-modal-panel")?.dataset.saveState === "saved",
  null,               // no arg to the page function -- see below
  { timeout: 8000 },
);
```

The `null` matters: `page.waitForFunction(pageFunction, arg, options)` always
treats its second positional parameter as `arg`, serialized and passed INTO
the browser function -- passing `{ timeout: ... }` there instead of as the
third parameter silently drops the timeout back to Playwright's own default
(30s) rather than erroring, which reads as "flaky" when it is actually "this
check's own wait was never doing what it looked like it was doing."

**A same-tab "conflict" is not a real one.** A dense burst of local edits
(several keystrokes and structural edits within a couple hundred milliseconds
of each other -- faster than any real typist, exactly what a check driving
the keyboard programmatically produces) can run collab.js's own
base-version tracking ahead of a prior push's own answer landing, which the
server reports as `lost_base` -- indistinguishable, from this file's own
code, from a genuine second device having changed the note. notes.js opens
the same conflict bar either way (`showConflict()`) and stops autosaving
until it is told what to do. Nothing another device actually touched, so the
honest resolution a check should perform is the one a person would click
without thinking twice: **Keep mine** (`[data-conflict-mine]`). Both
`check_subbullet_flatten.mjs` and `check_split.mjs` wait for `saveState` in a
short poll loop that clicks that button if it appears, rather than a bare
`waitForFunction` that would otherwise hang out its own timeout waiting for a
"saved" that a stuck conflict bar can never produce on its own.

## Known platform skip

**Native HTML5 drag-and-drop does not fire under Windows WebKit.** A
synthetic mouse-driven gesture (mousedown, several stepped moves, mouseup --
the shape `check_reorder.mjs` and `check_files_ui.mjs` both use for a
`draggable="true"` tile) never produces a `dragstart` event from Windows'
build of WebKit, even though the identical gesture reorders tiles correctly
in the Linux/Docker image this suite otherwise runs in and gates on. This is
a real engine limitation (WebKit's own drag-initiation gesture detection on
Windows), not an app bug and not a one-line fix -- `test_phase80_files_fixes.py`
and `test_phase88_reorder.py` each skip their own real-drag assertion
narrowly, `win32 + webkit only`, with the reasoning in their own docstrings,
so the same check keeps running (and catching regressions) everywhere else:
real Windows testing against Chromium, and the Linux/Docker CI image that
this project's automated gate actually runs. Leave this skip as-is; it is
tracked, not silently ignored.
