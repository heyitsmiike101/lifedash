"""Slice 17A (BRIEF_17A_note_menu.md): the note window loses its top bar, and
a "..." menu on the title line takes its place.

the owner's own words: "Make the version button a menu button -- this should have
the revisions, note color and help section in it. Put the note number and
the last edited in there as well. If you put this menu button on the title
line, the top bar doesn't need to exist anymore." Asked what stays visible
outside the menu: "close only. everything should autosave."

`.note-modal-head` (the old top bar) is gone from note_editor_modal.html
entirely. Its title row (`.note-modal-titlebar`) now carries three things and
nothing else: the title input, the "..." menu button, and Close. Everything
the header used to hold -- the note's own number/copy-link, the colour
swatches, History, the files zip -- moved inside the menu, generalised off
the notes wall's own "..." menu (notes.js's wireMenu-shaped IIFE, shared
rather than forked a second time) so the keyboard/ARIA behaviour (role="menu"
/menuitem, arrow keys, Escape, click-outside) is identical to the wall's.

Source assertions here prove the template shape and menu wiring; three
things only a real browser can answer -- does the menu open/close and take
arrow-key focus for real, does Escape close only the menu, and does picking a
colour repaint the note without closing the menu -- live in
check_note_menu.mjs, driven by the `report` fixture below (same shape as
test_phase168_note_window.py's own).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_MODAL = (_ROOT / "app" / "templates" / "partials" / "note_editor_modal.html").read_text(encoding="utf-8")
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8", errors="replace")
_CSS_NO_COMMENTS = re.sub(r"/\*.*?\*/", "", _CSS, flags=re.S)


def _note(client, **kw):
    body = {"title": "menu test", "body": "some words"}
    body.update(kw)
    return client.post("/api/v1/notes", json=body).json()


# ==================================================== the top bar is gone


def test_the_old_head_is_gone_from_the_template():
    assert "note-modal-head" not in _MODAL


def test_the_old_head_is_gone_from_the_css():
    assert "note-modal-head" not in _CSS_NO_COMMENTS


def test_the_title_row_holds_only_title_menu_and_close():
    row = _MODAL[_MODAL.index('class="note-modal-titlebar"') : _MODAL.index("data-note-modal-body")]
    assert "note-modal-title" in row
    assert "data-note-modal-menu-btn" in row
    assert "data-note-modal-close" in row
    # Nothing that used to live in the header is on this row directly -- it
    # is all one level down, inside the menu list.
    assert "note-modal-history" not in row.split("data-note-modal-menu-list")[0]


# ========================================================== the menu itself


def test_the_menu_button_and_list_carry_real_aria_semantics(client):
    note = _note(client)
    html = client.post(f"/ui/notes/{note['id']}/editing", headers={"HX-Request": "true"}).text
    assert 'aria-haspopup="menu"' in html
    assert 'aria-expanded="false"' in html
    assert 'role="menu"' in html
    assert html.count('role="menuitem"') >= 4   # copy link, revisions, download files, help
    client.delete(f"/api/v1/notes/{note['id']}")


def test_every_item_the_brief_asked_for_is_present(client):
    note = _note(client)
    html = client.post(f"/ui/notes/{note['id']}/editing", headers={"HX-Request": "true"}).text
    menu = html[html.index("data-note-modal-menu-list") :]
    assert "data-note-modal-status" in menu   # "#N · edited ..." header line
    assert "data-note-link" in menu           # Copy link
    assert "data-note-color-pick" in menu     # Colour
    assert "data-note-modal-history" in menu  # Revisions
    assert "data-note-files-zip" in menu      # Download files
    assert "data-help-open" in menu           # Help
    assert 'hx-get="/ui/help/notes"' in menu
    client.delete(f"/api/v1/notes/{note['id']}")


def test_the_header_line_is_not_a_menuitem_but_everything_else_is():
    header = _MODAL[_MODAL.index("note-modal-menu-header") : _MODAL.index("note-modal-id")]
    assert 'role="presentation"' in header
    assert 'role="menuitem"' not in header


def test_the_header_line_shows_the_number_and_when_it_was_edited(client):
    note = _note(client)
    html = client.post(f"/ui/notes/{note['id']}/editing", headers={"HX-Request": "true"}).text
    menu = html[html.index("data-note-modal-menu-list") :]
    assert f'#{note["id"]}' in menu
    assert "edited" in menu
    client.delete(f"/api/v1/notes/{note['id']}")


def test_download_files_server_renders_hidden_by_default():
    """Same rule as today's zip button (unchanged by this slice): the server
    always renders `hidden`, and notes.js's own updateFilesZipVisibility()
    is what un-hides it client-side once the body actually holds an
    a.note-attachment -- there is no server-side attachment check to test
    here (see check_note_menu.mjs's own real-browser proof of the toggle)."""
    zip_tag = _MODAL[_MODAL.index("data-note-files-zip") - 100 : _MODAL.index("data-note-files-zip") + 40]
    assert "hidden" in zip_tag
    assert 'role="menuitem"' in _MODAL[_MODAL.index("data-note-files-zip") - 200 : _MODAL.index("data-note-files-zip")]


def test_colour_swatches_carry_no_menuitem_role():
    """So picking one does not hit the generic close-on-menuitem-click
    branch -- see notes.js's own comment on why (the owner: picking a colour
    should not close the menu)."""
    colour = _MODAL[_MODAL.index("data-note-color-pick") : _MODAL.index("note-modal-history")]
    assert 'role="menuitem"' not in colour


def test_a_project_items_editor_shows_the_same_menu():
    """Project items share note_editor_modal.html wholesale (ui.py's item
    editor route includes the same partial) -- nothing about this slice's
    markup is note-only, so there is no separate template to keep in sync."""
    assert "{% if note.kind == 'item' and item %}" in _MODAL
    # The menu markup sits above that branch, unconditional -- so an item's
    # editor renders every line asserted above exactly like a plain note's.
    assert _MODAL.index("data-note-modal-menu-btn") < _MODAL.index("kind == 'item'")


# ===================================================== escaping in the HTML


def test_the_note_number_is_escaped_in_the_menu_header_and_the_link_button(client):
    note = _note(client)
    html = client.post(f"/ui/notes/{note['id']}/editing", headers={"HX-Request": "true"}).text
    # An id is always numeric, so this is a smoke test that the surrounding
    # markup renders through Jinja's autoescaping rather than a raw f-string
    # -- the title field is the one under attacker control, checked next.
    assert f'aria-label="Copy a link to note {note["id"]}"' in html


def test_the_title_is_escaped_wherever_it_can_reach_the_menu(client):
    """The title never actually renders INSIDE the menu (only the id and the
    relative-time status do, both server-controlled), but it sits right next
    to the menu button on the same row -- this pins that a hostile title
    still can't break out of its own attribute/value."""
    note = _note(client, title="<script>evil</script>")
    html = client.post(f"/ui/notes/{note['id']}/editing", headers={"HX-Request": "true"}).text
    assert "<script>evil</script>" not in html
    assert "&lt;script&gt;evil&lt;/script&gt;" in html
    client.delete(f"/api/v1/notes/{note['id']}")


# ================================================== the wall's own menu IIFE
# generalised, not forked


def test_one_shared_wireMenu_not_a_second_copy():
    """The generic implementation keys off aria-haspopup="menu"/role="menu"
    rather than the wall's own [data-notes-menu-btn]/[data-notes-menu-list]
    attribute names, specifically so the note modal's differently-named
    attributes need no renaming and no second IIFE."""
    idx = _NOTES_JS.index("Slice 16B: the header's")
    snippet = _NOTES_JS[idx : idx + 6000]
    assert "generalised" in snippet
    assert '[data-notes-menu], [data-note-modal-menu]' in snippet
    assert '"Escape"' in snippet
    assert '"ArrowDown"' in snippet
    assert '"ArrowUp"' in snippet
    assert "root.contains(e.target)" in snippet
    assert 'setAttribute("aria-expanded"' in snippet


def test_escape_closing_the_menu_is_a_second_line_of_defense_in_subOverlayOpen():
    region = _NOTES_JS[_NOTES_JS.index("function subOverlayOpen") : _NOTES_JS.index("function subOverlayOpen") + 800]
    assert "data-note-modal-menu-btn" in region


# ============================================================ real browser

_CHECK = _ROOT / "tools" / "webkit" / "check_note_menu.mjs"

_webkit_available = (
    shutil.which("node") is not None
    and (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()
)


@pytest.fixture(scope="module")
def report(live_app: str):  # noqa: F811
    if not _webkit_available:
        pytest.skip("webkit harness not installed (cd tools/webkit && npm install)")
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_the_menu_opens_and_closes_on_click(report):
    assert report["menuOpensOnClick"] is True, report
    assert report["menuListVisibleWhenOpen"] is True, report
    assert report["menuClosesOnSecondClick"] is True, report


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_arrow_keys_move_focus_among_menuitems(report):
    assert report["arrowDownMovedFocus"] is True, report
    assert report["focusedElementIsAMenuitem"] is True, report


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_escape_closes_the_menu_and_the_note_is_still_open(report):
    assert report["escapeClosedTheMenu"] is True, report
    assert report["noteStillOpenAfterMenuEscape"] is True, report


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_picking_a_colour_repaints_the_tile_and_leaves_the_menu_open(report):
    assert report["menuStaysOpenAfterColourPick"] is True, report
    assert report["panelPaintedTheColour"] is True, report


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_revisions_opens_history_and_closes_the_menu_first(report):
    assert report["revisionsOpenedHistory"] is True, report
    assert report["menuClosedWhenHistoryOpened"] is True, report
    assert report["historyGoneAfterEscape"] is True, report
    assert report["noteStillOpenAfterHistoryEscape"] is True, report


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_help_opens_the_drawer_and_escape_closes_only_the_drawer(report):
    assert report["helpOpenedTheDrawer"] is True, report
    assert report["drawerGoneAfterEscape"] is True, report
    assert report["noteStillOpenAfterDrawerEscape"] is True, report


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_download_files_presence_tracks_the_attachment_in_a_real_browser(report):
    assert report["downloadFilesAbsentWithoutAttachment"] is True, report
    assert report["downloadFilesPresentWithAttachment"] is True, report


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_a_project_items_editor_shows_the_same_menu_in_a_real_browser(report):
    if report.get("projectItemHasTheSameMenu") is None:
        pytest.skip("projects API not reachable in this environment: "
                     + str(report.get("projectCheckSkippedReason")))
    assert report["projectItemHasTheSameMenu"] is True, report
