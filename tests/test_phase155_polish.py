"""Slice 12G: polish from Fable's real-browser review of slices 12A/12B/12F.

Four unrelated-looking findings, each small on its own:

1. The bookmarks editor read as up to THREE stacked lines per bookmark
   (handle+arrows on their own line above the name field) instead of one --
   traced to a single typo in app.css: the "Move up/down arrows" comment
   right before `.bm-move-group`/`.bm-move-btn` was closed with Jinja's
   `#}` instead of CSS's `*/`. app/main.py strips `/* ... */` comments from
   every served .css/.js file at serve time (`_strip_comments`, BRIEF_10I
   item 3) with a lazy, non-nesting regex -- an unclosed `/*` does not stay
   a broken comment, it keeps consuming forward to the very next real `*/`
   it can find, which turned out to be deep inside the NEXT rule's own
   comment ("Two lines per row on a phone..."). Everything between the two
   -- `.bm-move-group`, all of `.bm-move-btn` (so the 44px touch targets
   and the border/radius were ALSO silently missing), one whole `@media
   (max-width: 640px) { .bm-move-group { order: -1 } }` block, and the
   OPENING of the very media query meant to gate `.bm-row { flex-wrap:
   wrap }` to a phone -- got eaten as "comment" and stripped, leaving that
   `flex-wrap: wrap` (and `.bm-row-name, .bm-row-value { flex: 1 1 100% }`)
   applying at every width, not just a phone's. One character fixes it;
   the general regression this guards is "app.css's own `/*`/`*/` count
   balances", since the same class of typo would break something different
   next time. The drag handle (still present, still functional) is also
   quieted to opacity 0 until hovered/focused on a pointer-fine device now
   that the arrows make it redundant for the case the owner actually complained
   about (note #47: reordering was "finicky").
2. The People & agents table said `agent` in the Kind column AND wore the
   AGENT badge right beside it -- the same fact twice. The badge (which
   already matches the feed's own post-agent-badge) is the one that stays;
   a human row just says "human". Bio -- near empty on almost every real
   row -- is folded under the display name instead of eating its own
   column.
3. The Linked panel's `archived` flag (services/links.py) only ever
   reflected Trash (`Note.archived`), never note #47's separate Archive
   (`Note.shelved`) -- a note the owner put away showed in the panel with
   nothing saying why it left the wall. Marked in the title text itself,
   the exact way `GET /ui/search` already marks one (`ui.py::_note_label`):
   `"{title} (Archived)"`, not a second badge with different wording for
   the same fact.
4. Slice 12A made the note modal's top scroll away with the rest of a long
   note on a desktop (the owner: "the entire top [should] scroll as one") --
   which took the header's own Close with it. A second Close now lives on
   the BACKDROP (a sibling of `.note-modal-panel`, never a child of it --
   see note_editor_modal.html's own comment on why that also keeps it out
   of split view), `position: fixed` so it survives any amount of scroll,
   hidden at phone widths where the toolbar's own pinned Close already
   covers this.

Real-browser assertions (does a bookmark row actually measure as one line,
does the backdrop Close actually survive a real scroll and a real click)
live in tools/webkit/check_polish_12g.mjs and are skipped wherever that
harness isn't installed -- same convention as every other *_webkit_* module
in this suite (the Docker image included).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from sqlalchemy import delete

from app.models import ApiKey, Bookmark, BookmarkCategory, Note
from app.services import api_keys as api_keys_svc
from app.services import links as links_svc
from app.services import notes as notes_svc

_ROOT = Path(__file__).resolve().parent.parent
CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
IDENTITY_PANEL = (_ROOT / "app" / "templates" / "partials" / "identity_panel.html").read_text(encoding="utf-8")
LINKED_PANEL = (_ROOT / "app" / "templates" / "partials" / "linked_panel.html").read_text(encoding="utf-8")
NOTE_MODAL = (_ROOT / "app" / "templates" / "partials" / "note_editor_modal.html").read_text(encoding="utf-8")

# `client`/`session` are session-scoped over one shared database (see
# HOUSE_RULES.md and every other *_polish*/*_phase15* module's own comment on
# this) -- every row this module writes is tagged so cleanup only ever
# touches what THIS module created, never another module's fixtures.
MARK = "phase155zz"


@pytest.fixture(autouse=True)
def _cleanup(client, session):
    yield
    session.execute(delete(Note).where(Note.title.like(f"%{MARK}%")))
    # Bookmarks have no marking convention of their own (test_phase151's own
    # bookmark-order tests wipe the whole table the same way) -- this
    # module's own bookmark rows are transient scratch, never anything a
    # later module depends on finding.
    session.execute(delete(Bookmark))
    session.execute(delete(BookmarkCategory))
    session.execute(delete(ApiKey))
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()


def _save_bookmarks(client, categories):
    r = client.post("/ui/bookmarks/save", json=categories, headers={"HX-Request": "true"})
    assert r.status_code == 200, r.text
    return r.text


# ============================================== 1a. the runaway CSS comment


def test_every_css_comment_in_app_css_actually_closes():
    """The general regression, not just this one typo: a `/*` with no
    matching `*/` does not fail loudly -- it silently eats every rule up to
    the next comment's own close, anywhere later in the file. Walked
    sequentially (never nested -- CSS comments don't nest, so the first
    literal `*/` after a `/*` is always the one that ends it), the same way
    a real browser's own tokenizer would."""
    pos = 0
    while True:
        start = CSS.find("/*", pos)
        if start == -1:
            return
        end = CSS.find("*/", start + 2)
        line = CSS.count("\n", 0, start) + 1
        assert end != -1, f"unterminated CSS comment starting at app.css line {line}"
        pos = end + 2


def test_the_move_arrows_comment_is_not_closed_with_a_jinja_marker():
    """The exact typo this slice fixed: `#}` (Jinja's comment close) instead
    of `*/` (CSS's) right after the move-arrows comment, one screen above
    `.bm-move-group`. Regression-pinned by name so a future edit that
    reintroduces it fails here first, not as "the bookmarks editor looks
    weird again" three slices from now."""
    assert "#}" not in CSS


def test_the_phone_only_bookmark_row_wrap_rule_is_still_gated_by_media():
    """`.bm-row { flex-wrap: wrap }` must sit strictly between the phone
    media query's own `{` and its matching `}` -- not, as the bug had it,
    a bare top-level rule the runaway comment left it as."""
    at = CSS.index('.bm-row { flex-wrap: wrap; }')
    media_open = CSS.rindex("@media (max-width: 640px) {", 0, at)
    block_close = CSS.index("\n}\n", media_open)
    assert media_open < at < block_close


def test_the_move_button_touch_target_rule_survived_too():
    """The same runaway comment ate `.bm-move-btn`'s own rule (the 44px
    touch target note #47's arrows promised) -- checked directly rather
    than only through its downstream symptom."""
    assert "min-width: 44px; min-height: 44px;" in CSS
    at = CSS.index(".bm-move-btn {")
    assert "min-width: 44px" in CSS[at : CSS.index("}", at)]


# ==================================================== 1b. the quiet handle


def test_the_drag_handle_is_quieted_on_a_pointer_fine_device():
    """Arrows now do the job the owner found "finicky" about drag -- the handle
    stays in the DOM and stays draggable (bookmarks.js is unchanged), just
    dimmed to invisible until the row is hovered or focused, and only where
    hover actually exists (a touch device never gets this rule, so the
    handle is never hidden with no way to reveal it there)."""
    assert "(hover: hover) and (pointer: fine)" in CSS
    at = CSS.index("(hover: hover) and (pointer: fine)")
    block = CSS[at : CSS.index("\n}\n", at)]
    assert ".bm-handle { opacity: 0" in block
    assert ".bm-row:hover .bm-handle" in block


def test_a_bookmark_rows_controls_are_still_wired_after_the_fix(client, session):
    """The arrows are not a replacement for drag -- both still render, same
    invariant test_phase151's own 'dragging still works alongside the new
    arrows' pins for the arrows' own introduction."""
    html = _save_bookmarks(client, [
        {"id": None, "name": "Cat", "bookmarks": [
            {"id": None, "name": "One", "url": "https://one.example"},
        ]},
    ])
    assert "data-bm-cat-handle" in html
    assert "data-bm-row-handle" in html
    assert "data-bm-cat-move" in html
    assert "data-bm-row-move" in html


# ==================================================== 2. agents table kind/bio


def test_the_row_says_agent_exactly_once_as_the_badge():
    """Was `{{ a.kind }}` (literally the word "agent") immediately followed
    by the AGENT badge -- the same fact twice. Now the badge alone for an
    agent row, nothing for a person (slice 15B's list keeps that: the badge
    is the one thing "agent" means, see actors_svc.is_agent)."""
    assert "{{ a.kind }}" not in IDENTITY_PANEL
    assert IDENTITY_PANEL.count("post-agent-badge") == 1


def test_the_row_renders_the_badge_once_for_an_agent_and_nothing_for_a_human(client, session):
    r = client.post(
        "/ui/settings/actors",
        data={"handle": "kindcheck", "display_name": "Kind Check", "kind": "agent"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200, r.text
    html = client.get("/settings").text
    row = re.search(r'<div class="identity-row"(?:(?!identity-row").)*@kindcheck<(?:(?!identity-row").)*', html, re.DOTALL)
    assert row, html
    assert row.group(0).count('<span class="post-agent-badge">agent</span>') == 1, row.group(0)
    assert ">human<" not in row.group(0)

    human_row = re.search(r'<div class="identity-row"(?:(?!identity-row").)*@owner<(?:(?!identity-row").)*', html, re.DOTALL)
    assert human_row, html
    assert "post-agent-badge" not in human_row.group(0)
    assert ">human<" not in human_row.group(0)


def test_bio_has_no_column_and_no_line():
    assert "Bio" not in IDENTITY_PANEL
    assert "agent-row-bio" not in IDENTITY_PANEL


def test_a_bio_posted_by_an_old_form_is_ignored(client, session):
    """`bio` is a retained-but-unused column as of 15A: the create route no
    longer reads it, so a stale form posting one gets an actor with no bio
    line rather than a 422."""
    r = client.post(
        "/ui/settings/actors",
        data={"handle": "biocheck", "display_name": "Bio Check", "kind": "human", "bio": "A short bio."},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200, r.text
    html = client.get("/settings").text
    assert "A short bio." not in html
    assert "<th>Bio</th>" not in html


# ==================================================== 3. linked panel shelved


def test_linked_panel_marks_a_shelved_note_the_same_way_search_does(client, session):
    a = notes_svc.create_note(session, body="Note A", title=f"Note A {MARK}")
    b = notes_svc.create_note(session, body="Note B", title=f"Note B {MARK}")
    session.commit()
    links_svc.link(session, ("note", a.id), ("note", b.id))
    session.commit()
    assert notes_svc.shelve_note(session, b.id) is True
    session.commit()

    grouped = links_svc.linked(session, "note", a.id)
    row = next(r for r in grouped["notes"] if r["id"] == b.id)
    assert row["title"] == f"Note B {MARK} (Archived)"

    html = client.get(f"/ui/links/note/{a.id}").text
    assert f"Note B {MARK} (Archived)" in html


def test_a_live_notes_title_carries_no_archived_suffix(client, session):
    a = notes_svc.create_note(session, body="Note C", title=f"Note C {MARK}")
    b = notes_svc.create_note(session, body="Note D", title=f"Note D {MARK}")
    session.commit()
    links_svc.link(session, ("note", a.id), ("note", b.id))
    session.commit()

    grouped = links_svc.linked(session, "note", a.id)
    row = next(r for r in grouped["notes"] if r["id"] == b.id)
    assert row["title"] == f"Note D {MARK}"


def test_the_shelved_marker_wording_matches_search_exactly():
    """Both surfaces spell it the same way -- ` (Archived)`, one space, a
    capital A, in parentheses -- because links.py's own comment says this is
    the whole point: one wording for one fact, not two."""
    ui_py = (_ROOT / "app" / "routers" / "ui.py").read_text(encoding="utf-8")
    links_py = (_ROOT / "app" / "services" / "links.py").read_text(encoding="utf-8")
    assert '(Archived)"' in ui_py
    assert '(Archived)"' in links_py


def test_trash_still_uses_its_own_archived_flag_unchanged():
    """Note #47's Archive (`shelved`) and Trash (`archived`) are separate
    facts -- shelving a note must not touch what the Linked panel's
    long-standing `archived`/`is-archived` flag (Trash) reports."""
    assert 'row.archived' in LINKED_PANEL
    assert 'is-archived' in LINKED_PANEL


# ==================================================== 4. backdrop close
#
# Slice 16A (BRIEF item 3): the owner asked for this button gone -- "There is a
# close button and clicking outside the note closes it. That is enough ways
# to close." The four assertions that used to live here (the button exists
# and is named, sits as a sibling of the panel, its CSS, and app.js's
# delegated click) are deleted along with the feature; the toolbar Close,
# Escape and a backdrop click cover every remaining way out, and each of
# those is exercised elsewhere (test_phase149, test_phase18, etc.). The CSS
# and app.js side of "really gone" (comment-stripped, since both files still
# NAME the removed attribute in their own "here's what used to be here"
# notes) lives in tests/test_phase168_note_window.py instead of being
# duplicated here.


def test_the_backdrop_close_button_is_really_gone(client, session):
    note = notes_svc.create_note(session, body="x", title=f"Backdrop close check {MARK}")
    session.commit()
    html = client.post(f"/ui/notes/{note.id}/editing", headers={"HX-Request": "true"}).text
    assert "data-note-modal-backdrop-close" not in html


# ================================================================= real webkit
#
# Same shape as every other *_webkit_* module in this repo: a real server on
# a scratch DB, a real WebKit, and this module owning the assertions over the
# JSON the check prints.

_CHECK = _ROOT / "tools" / "webkit" / "check_polish_12g.mjs"

_webkit_available = (
    shutil.which("node") is not None
    and (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()
)


@pytest.fixture(scope="module")
def live_app(tmp_path_factory):
    if not _webkit_available:
        pytest.skip("webkit harness not installed (cd tools/webkit && npm install)")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit-polish-12g") / "check.db")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/v1/notes", timeout=2)
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("uvicorn died before serving")
                time.sleep(0.1)
        else:
            raise RuntimeError("uvicorn never came up")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="module")
def report(live_app, tmp_path_factory):
    out = tmp_path_factory.mktemp("polish-12g-shots")
    result = subprocess.run(
        ["node", str(_CHECK), live_app, str(out)],
        capture_output=True, text=True, timeout=300,
        encoding="utf-8", errors="replace",
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_bookmark_row_measures_as_one_line_at_1280(report):
    d = report["desktop"]
    # The tallest control in a row is the 44px move arrow -- a real single
    # line is exactly that tall; the bug's three stacked lines ran well past
    # 100px.
    assert d["rowHeight"] <= 50, d
    assert d["catHeadHeight"] <= 50, d


def test_the_bookmarks_editor_does_not_overflow_horizontally_at_375(report):
    m = report["mobile"]
    assert m["bodyScrollWidth"] <= m["innerWidth"], m


# The backdrop-close real-browser leg (scroll the header off, click it,
# confirm it closed) went with the button itself in slice 16A -- see the
# "4. backdrop close" section above. check_polish_12g.mjs no longer produces
# a `backdropClose`/`backdropCloseVisibleBeforeScroll`/`closedAfterClick`
# report at all.


def test_the_screenshots_were_written(report):
    for key in ("screenshot1280", "screenshot375"):
        assert Path(report[key]).is_file(), key
