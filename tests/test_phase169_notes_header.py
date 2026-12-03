"""Slice 16B: three of the owner's own complaints about the notes page HEADER.

1. "Archive count doesn't increase when a note is added to the archive.
   Refresh is needed." The header (section_notes.html) sits OUTSIDE
   #notes-wall on purpose (an open note mid-autosave has to survive a wall
   re-render -- see that template's own comment), so a write that only
   swaps #notes-wall's outerHTML never touched the header's Archive/Trash
   counts before this slice. Fixed the house way: _notes_response's own
   response now carries both counts as an `hx-swap-oob` tail
   (notes_badges_oob.html), the same shape posts_badge_oob.html/
   projects_badge_oob.html already use (slice 14B/162) -- on a real htmx
   write AND on the GET pulse.js-style poll notes_sync.js's own apply()
   makes. That poller doesn't go through htmx at all (it does its own
   `wall.outerHTML = html` surgery in notes.js's swapWall()), so the OOB
   application there had to be taught the same trick pulse.js's own apply()
   already knows -- walk whatever's left in the parsed response for
   `hx-swap-oob` and route each one to its real target by id.

2. "Make the question mark at the top of the notes page be a menu button.
   Help should be the last item in the dropdown. Trash should be above
   help. Column options should be in this menu." A hand-rolled menu (real
   role="menu"/menuitem, aria-haspopup, aria-expanded, arrow keys, Escape,
   click-outside) -- see notes.js's own comment on why this isn't a widened
   copy of the help drawer's focus trap or files.js's <details>-based "more"
   button. Only the Notes page changes; every other section keeps its plain
   "?" (test_phase138_a11y_audit.py and the help-drawer tests cover those).

3. "Hovering over buttons should say what they are a bit faster." Every
   icon-only button already carried `title` (browsers won't show it for
   ~1s, a delay nothing in CSS/JS can shorten) -- the fix is a small,
   app-wide CSS tooltip built straight off `title` (`content: attr(title)`)
   with a 250ms show delay and an instant hide, gated to real hover devices
   (`@media (hover: hover)`) so a touch tap never gets stuck "hovering"
   forever. `title`/`aria-label` are untouched, so the accessible-name
   computation test_phase138_a11y_audit.py checks doesn't change at all.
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

from app.services import notes as notes_svc

_ROOT = Path(__file__).resolve().parent.parent
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8", errors="replace")
_SECTION_NOTES = (_ROOT / "app" / "templates" / "section_notes.html").read_text(encoding="utf-8")
_NOTE_TILE = (_ROOT / "app" / "templates" / "partials" / "note_tile.html").read_text(encoding="utf-8")


def _oob_span(html: str, span_id: str):
    match = re.search(
        r'<span id="%s" hx-swap-oob="true"[^>]*>([^<]*)</span>' % re.escape(span_id), html,
    )
    assert match is not None, f"no {span_id!r} OOB span in {html!r}"
    return match.group(0), match.group(1).strip()


# ================================================================ item 1


def test_archiving_a_note_carries_the_shelved_count_oob_with_the_new_number(client):
    note = client.post("/api/v1/notes", json={"body": "phase169 shelve me"}).json()
    try:
        r = client.post(
            f"/ui/notes/{note['id']}/archive", data={"on": "1"},
            headers={"HX-Request": "true"},
        )
        assert r.status_code == 200
        _, count = _oob_span(r.text, "notes-shelved-count")
        assert count and count.strip("()").isdigit()
    finally:
        client.delete(f"/api/v1/notes/{note['id']}")


def test_trashing_a_note_carries_the_archived_count_oob_with_the_new_number(client):
    note = client.post("/api/v1/notes", json={"body": "phase169 trash me"}).json()
    r = client.post(f"/ui/notes/{note['id']}/delete", headers={"HX-Request": "true"})
    assert r.status_code == 200
    _, count = _oob_span(r.text, "notes-archived-count")
    assert count and count.strip("()").isdigit()
    # No further cleanup needed: archive_note() already moved it to Trash,
    # which purge_expired_archives() (not run by this test) will eventually
    # clear -- same as every other test in this suite that trashes a note
    # rather than hard-deleting it via the API.


def test_the_oob_count_actually_moved_by_exactly_one(client, session):
    before = notes_svc.count_shelved(session)
    note = client.post("/api/v1/notes", json={"body": "phase169 delta shelve"}).json()
    try:
        r = client.post(
            f"/ui/notes/{note['id']}/archive", data={"on": "1"},
            headers={"HX-Request": "true"},
        )
        _, count = _oob_span(r.text, "notes-shelved-count")
        after = int(count.strip("() ") or "0")
        assert after == before + 1
    finally:
        client.delete(f"/api/v1/notes/{note['id']}")


def test_the_pulse_style_get_wall_route_carries_the_oob_too(client):
    """ui_notes_wall (GET /ui/notes/wall) is the exact route notes_sync.js's
    own refreshWall() polls -- see that route's own docstring. It goes
    through the same _notes_response as every write, so it has to carry the
    same OOB tail or a note archived in ANOTHER tab would never move this
    tab's header."""
    r = client.get("/ui/notes/wall", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert 'id="notes-shelved-count" hx-swap-oob="true"' in r.text
    assert 'id="notes-archived-count" hx-swap-oob="true"' in r.text


def test_the_archive_and_trash_views_also_get_the_oob_tail(client):
    """Restoring from Trash or un-archiving from the Archive re-renders
    THAT view, not the live wall -- but the header spans this rides into
    only exist in the live wall's own DOM (section_notes.html renders them
    `{% if not archived_view and not shelf_view %}`). The OOB tail still
    has to be present and correct on these responses too: htmx quietly does
    nothing when an hx-swap-oob id isn't on the current page, and the next
    time this device DOES look at the live wall it gets a fresh render
    anyway -- but the write's own response is what pulse-refreshes any
    OTHER open tab that happens to be sitting on the live wall right now."""
    r = client.get("/notes?archived=1", headers={"HX-Request": "false"})
    assert r.status_code == 200
    r = client.get("/ui/notes/wall?archived=1", headers={"HX-Request": "true"})
    assert 'id="notes-archived-count" hx-swap-oob="true"' in r.text
    assert 'id="notes-shelved-count" hx-swap-oob="true"' in r.text


def test_swap_wall_in_notes_js_routes_the_oob_tail_to_its_real_target():
    """The regression this slice actually fixes for the poller (and, it turns
    out, three OTHER plain-fetch callers found along the way -- the drag
    reorder poster, the checkbox-task toggle and the tile file-drop handler,
    every one of which posts to a route that also goes through
    _notes_response): the OLD shape was `wall.outerHTML = html`, which --
    once _notes_response started appending a second fragment -- would have
    inserted the OOB spans as loose duplicate-id siblings instead of
    updating the header. Asserted at the source level (not worth a real
    browser): applyWallHtml (the one shared implementation swapWall and all
    three other callers now use, exposed as window.lifedashNotes.applyWallHtml)
    must parse into a scratch container and walk `hx-swap-oob` siblings by
    id, the same shape pulse.js's own apply() already uses for
    Posts/Projects."""
    idx = _NOTES_JS.index("function applyWallHtml(")
    snippet = _NOTES_JS[idx: idx + 1800]
    assert "hx-swap-oob" in snippet
    assert "getElementById(node.id)" in snippet
    assert "wall.outerHTML = html" not in snippet
    # Every plain-fetch wall-swap site in the file now goes through the one
    # shared implementation rather than repeating the (buggy) inline shape --
    # zero remaining occurrences of the old pattern as actual CODE anywhere
    # in the file (checked as a real statement, semicolon and all, so this
    # doesn't trip over this test's own docstring or this file's own
    # comments describing the old shape in prose -- .note-link-preview's
    # unrelated single-element `target.outerHTML = html;`, setStyle() further
    # down the file, is a different swap entirely and stays untouched).
    assert _NOTES_JS.count("wall.outerHTML = html;") == 0
    assert _NOTES_JS.count("lifedashNotes.applyWallHtml(") >= 3


def test_notes_badges_oob_partial_is_empty_at_zero_never_a_literal_zero():
    """Same rule the sidebar's own badges use (posts_badge_oob.html/
    projects_badge_oob.html), applied here at the template level so it
    doesn't depend on the shared test database actually holding zero of
    either right now."""
    from app.templating import templates

    tpl = templates.get_template("partials/notes_badges_oob.html")
    empty = tpl.render({"archived_count": 0, "shelved_count": 0})
    assert '<span id="notes-shelved-count" hx-swap-oob="true"></span>' in empty
    assert '<span id="notes-archived-count" hx-swap-oob="true"></span>' in empty

    full = tpl.render({"archived_count": 3, "shelved_count": 7})
    assert 'id="notes-shelved-count" hx-swap-oob="true"> (7)</span>' in full
    assert 'id="notes-archived-count" hx-swap-oob="true"> (3)</span>' in full


# ================================================================ item 2


def test_the_notes_header_has_no_bare_question_mark(client):
    html = client.get("/notes").text
    assert 'class="help-btn"' not in html
    assert ">?</button>" not in html


def test_the_notes_menu_has_the_three_items_in_order(client):
    html = client.get("/notes").text
    cols_at = html.index("Column options")
    trash_at = html.index("Trash<span")
    help_at = html.index(">Help<")
    assert cols_at < trash_at < help_at, "menu order must be Column options, Trash, Help"


def test_the_notes_menu_has_real_menu_semantics(client):
    html = client.get("/notes").text
    assert 'aria-haspopup="menu"' in html
    assert 'aria-expanded="false"' in html
    assert 'role="menu"' in html
    assert html.count('role="menuitem"') >= 3   # 1/2/4 chips + Trash + Help


def test_the_help_item_keeps_the_bare_help_open_attributes(client):
    """Shift+/ (app.js) is `document.querySelector("[data-help-open]").click()`
    -- unmodified by this slice -- and test_phase137_phone_headers.py's own
    per-page assertions check for exactly these three things. Keeping them
    on the menu's Help item (rather than inventing a new attribute) means
    neither has to change."""
    html = client.get("/notes").text
    assert "data-help-open" in html
    assert 'hx-get="/ui/help/notes"' in html
    assert 'aria-label="Help for this page"' in html


def test_the_column_chips_moved_into_the_menu_not_duplicated(client):
    html = client.get("/notes").text
    assert html.count('data-note-cols="1"') == 1
    assert html.count('data-note-cols="2"') == 1
    assert html.count('data-note-cols="4"') == 1
    menu_at = html.index('data-notes-menu-list')
    cols_at = html.index('data-note-cols="1"')
    assert menu_at < cols_at, "the column picker must live inside the menu list"


def test_every_other_page_still_has_its_bare_question_mark(client):
    for path in ("/", "/posts", "/projects", "/bookmarks", "/files", "/weather", "/settings"):
        html = client.get(path).text
        assert 'class="help-btn"' in html, f"{path} lost its plain '?' help button"
        assert ">?</button>" in html, f"{path} lost its plain '?' help button"


def test_notes_menu_js_implements_escape_arrows_and_click_outside():
    idx = _NOTES_JS.index("Slice 16B: the header's")
    snippet = _NOTES_JS[idx: idx + 6000]
    assert '"Escape"' in snippet
    assert '"ArrowDown"' in snippet
    assert '"ArrowUp"' in snippet
    assert "root.contains(e.target)" in snippet
    assert 'setAttribute("aria-expanded"' in snippet


def test_notes_menu_is_not_a_details_disclosure():
    """The brief specifically wants real ARIA menu semantics (aria-haspopup,
    aria-expanded, role=menu/menuitem) -- files.js's own <details>-based
    "more" menu (files_pane.html) doesn't expose any of those for free, so
    this is a hand-rolled component rather than a third copy of that
    pattern."""
    assert '<div class="notes-menu"' in _SECTION_NOTES
    assert "<details" not in _SECTION_NOTES


# ================================================================ item 3


def test_the_tooltip_css_rule_exists_and_reads_the_lifted_title():
    """`[data-tip]`, not `[title]`: app.js moves the title into data-tip only
    while the element is hovered/focused and back afterwards, so the
    browser's own ~1s native tooltip cannot stack under ours and the rest of
    the app's titled elements keep their layout at rest (see app.css)."""
    assert re.search(r'\[data-tip\]::after\s*\{[^}]*content:\s*attr\(data-tip\)', _CSS)
    assert "[title]:not" not in _CSS


def test_the_tooltip_shows_after_roughly_250ms_not_the_browsers_1s():
    m = re.search(
        r'\[data-tip\]:hover::after\s*\{[^}]*transition-delay:\s*250ms', _CSS,
    )
    assert m, "hover tooltip must show after ~250ms, not the native ~1s"
    m2 = re.search(
        r'\[data-tip\]:focus-visible::after\s*\{[^}]*transition-delay:\s*250ms', _CSS,
    )
    assert m2, "keyboard focus must show the same fast tooltip"


def test_the_tooltip_hover_is_gated_to_real_hover_devices():
    """A touch tap has no pointer that can 'leave', so a bare :hover rule
    with no (hover: hover) guard would show the tooltip on the first tap and
    then never hide it -- see this rule's own comment in app.css."""
    assert re.search(r"@media \(hover: hover\)\s*\{[^}]*:hover::after", _CSS, re.S)


def test_tooltip_source_text_still_comes_from_title_at_rest():
    """The templates still carry `title`/`aria-label` unmodified: data-tip
    is never written in a template, only lifted from `title` by app.js for
    the duration of a hover, so at rest -- which is when the a11y audit
    reads the page -- the accessible name is exactly where it was."""
    for needle in ('title="Restore" aria-label="Restore"', 'title="Edit" aria-label="Edit"'):
        assert needle in _NOTE_TILE, f"{needle!r} missing from note_tile.html"


def test_icon_only_menu_button_has_both_a_tooltip_hook_and_an_accessible_name():
    """The new "..." menu button itself is exactly the icon-only control
    item 3 is about: it needs the same title (the fast tooltip's source)
    and an aria-label (its accessible name, since its only visible content
    is an ellipsis glyph, not real text)."""
    assert 'title="Notes menu" aria-label="Notes menu"' in _SECTION_NOTES


@pytest.mark.parametrize(
    "template_text,label",
    [(_NOTE_TILE, "note_tile.html")],
)
def test_every_title_carrying_control_in_the_sample_also_has_an_accessible_name(template_text, label):
    """Every icon-only control this slice's tooltip rule applies to needs a
    REAL accessible name of its own already (aria-label, or visible text) --
    the tooltip is a purely visual affordance layered on top, never the only
    way a screen reader could find out what a button does. Sampled against
    note_tile.html (this slice's own page) rather than re-running the whole
    app -- test_phase138_a11y_audit.py already owns "every control everywhere
    has a computed accessible name" and stays the source of truth for that."""
    for m in re.finditer(r"<button\b[^>]*title=\"[^\"]+\"[^>]*>", template_text):
        tag = m.group(0)
        assert "aria-label=" in tag or ">" not in tag[-1], f"no aria-label alongside title: {tag}"


# ============================================================ real webkit

_CHECK = _ROOT / "tools" / "webkit" / "check_notes_header.mjs"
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
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit-notes-header") / "check.db")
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


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed (cd tools/webkit && npm install)")
def test_the_menu_and_tooltip_behave_correctly_in_a_real_browser(live_app):
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["menuOpensOnClick"] is True
    assert report["ariaExpandedTracksOpen"] is True
    assert report["arrowDownMovesFocus"] is True
    assert report["escapeClosesAndReturnsFocus"] is True
    assert report["clickOutsideCloses"] is True
    assert report["tooltipVisibleWithin400ms"] is True
    assert report["tooltipHiddenBeforeHover"] is True
